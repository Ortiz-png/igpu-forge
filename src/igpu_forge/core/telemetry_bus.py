"""Thread-safe telemetry bus with JSONL persistence, game isolation, live window, and frame-pacing analytics."""

from __future__ import annotations

from collections import deque
import json
import math
import threading
import time
from pathlib import Path
from typing import Any

from igpu_forge.core.thermal_governor import compute_thermal_load


FLEX_MODE_SAFETY_MARGIN_MB = 1536.0
DEFAULT_LIVE_WINDOW_SECONDS = 5.0

EXCLUDED_NON_GAME_PROCESSES: frozenset[str] = frozenset(
    {
        "dwm.exe",
        "magpie.exe",
        "taskmgr.exe",
        "explorer.exe",
        "steamwebhelper.exe",
        "steam.exe",
        "brave.exe",
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "antigravity ide.exe",
        "code.exe",
        "powershell.exe",
        "cmd.exe",
        "conhost.exe",
        "windowsterminal.exe",
        "python.exe",
        "presentmon-2.6.1-x64.exe",
        "discord.exe",
        "whatsapp.exe",
    }
)


def _to_float(value: Any) -> float | None:
    """Convert numeric values to finite floats, returning None otherwise."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _to_int(value: Any) -> int | None:
    """Convert numeric values to integers, returning None otherwise."""
    parsed = _to_float(value)
    if parsed is None:
        return None
    return int(round(parsed))


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    """Compute linear-interpolated percentile (R-7) on a pre-sorted list."""
    n = len(sorted_values)
    if n == 0:
        return None
    if n == 1:
        return sorted_values[0]
    clamped = max(0.0, min(100.0, pct))
    rank = (clamped / 100.0) * (n - 1)
    low_idx = int(math.floor(rank))
    high_idx = int(math.ceil(rank))
    if low_idx == high_idx:
        return sorted_values[low_idx]
    weight = rank - low_idx
    return sorted_values[low_idx] * (1.0 - weight) + sorted_values[high_idx] * weight


def _round_opt(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _avg(values: list[float]) -> float | None:
    return (sum(values) / len(values)) if values else None


def is_excluded_process(process_name: str | None) -> bool:
    """Return True if `process_name` belongs to desktop/system/overlay/browser/IDE noise."""
    if not process_name:
        return True
    normalized = Path(process_name.strip()).name.lower()
    if not normalized:
        return True
    if normalized in EXCLUDED_NON_GAME_PROCESSES:
        return True
    if normalized.startswith("presentmon") and normalized.endswith(".exe"):
        return True
    return False


def _compute_frame_stats(frametimes: list[float]) -> dict[str, Any]:
    if not frametimes:
        return {
            "frames": 0,
            "fps_avg": None,
            "fps_1pct_low": None,
            "fps_0_1pct_low": None,
            "frametime_avg_ms": None,
            "frametime_p95_ms": None,
            "frametime_p99_ms": None,
            "stutter_frames": 0,
        }
    sorted_ft = sorted(frametimes)
    ft_avg = sum(sorted_ft) / len(sorted_ft)
    ft_p95 = _percentile(sorted_ft, 95.0)
    ft_p99 = _percentile(sorted_ft, 99.0)
    ft_p999 = _percentile(sorted_ft, 99.9)

    fps_avg = (1000.0 / ft_avg) if ft_avg > 0.0 else None
    fps_1pct = (1000.0 / ft_p99) if (ft_p99 is not None and ft_p99 > 0.0) else None
    fps_0_1pct = (1000.0 / ft_p999) if (ft_p999 is not None and ft_p999 > 0.0) else None
    stutter_threshold = max(25.0, 2.0 * ft_avg)
    stutter_frames = sum(1 for ft in sorted_ft if ft > stutter_threshold)

    return {
        "frames": len(sorted_ft),
        "fps_avg": fps_avg,
        "fps_1pct_low": fps_1pct,
        "fps_0_1pct_low": fps_0_1pct,
        "frametime_avg_ms": ft_avg,
        "frametime_p95_ms": ft_p95,
        "frametime_p99_ms": ft_p99,
        "stutter_frames": stutter_frames,
    }


def _infer_static_thermal(
    temps: list[float],
    gpu_utils: list[float],
    cpu_utils: list[float],
    explicit_flags: list[bool],
) -> bool:
    if any(explicit_flags):
        if temps and (max(temps) - min(temps)) >= 0.5:
            return False
        return True
    if not temps:
        return False
    spread = max(temps) - min(temps)
    if spread >= 0.5:
        return False
    peak_gpu = max(gpu_utils) if gpu_utils else 0.0
    peak_cpu = max(cpu_utils) if cpu_utils else 0.0
    latest = temps[-1]
    if 27.80 <= latest <= 27.90 and (len(temps) >= 2 or peak_gpu >= 15.0 or peak_cpu >= 20.0):
        return True
    if len(temps) >= 3 and spread < 0.05 and (peak_gpu >= 25.0 or peak_cpu >= 35.0):
        return True
    if len(temps) >= 5 and spread < 0.05 and latest <= 32.0:
        return True
    return False


class _ProcessFrameBucket:
    __slots__ = (
        "display_name",
        "frametimes_ms",
        "gpu_busy_ms",
        "cpu_busy_ms",
        "display_latencies_ms",
        "presentmon_frames",
    )

    def __init__(self, display_name: str) -> None:
        self.display_name = display_name
        self.frametimes_ms: list[float] = []
        self.gpu_busy_ms: list[float] = []
        self.cpu_busy_ms: list[float] = []
        self.display_latencies_ms: list[float] = []
        self.presentmon_frames = 0


class _TelemetryAccumulator:
    """In-memory telemetry aggregator shared by `TelemetryBus` and `analyze_jsonl_file`."""

    def __init__(self, session_id: str, dual_channel_ceiling_mb: float | None = None) -> None:
        self.session_id = session_id
        self.dual_channel_ceiling_mb = _to_float(dual_channel_ceiling_mb)

        self.sample_count = 0
        self.frametimes_ms: list[float] = []
        self.fps_values: list[float] = []
        self.display_latencies_ms: list[float] = []
        self.cpu_busy_ms: list[float] = []
        self.gpu_busy_ms: list[float] = []
        self.gpu_utils_pct: list[float] = []
        self.cpu_utils_pct: list[float] = []
        self.cpu_freqs_pct: list[float] = []
        self.ram_used_mb: list[float] = []
        self.temps_c: list[float] = []
        self.thermal_static_flags: list[bool] = []
        self.pkg_watts: list[float] = []
        self.cpu_watts: list[float] = []
        self.igpu_watts: list[float] = []
        self.shared_vram_mb: list[float] = []
        self.magpie_scaling_flags: list[bool] = []
        self.gpu_clock_mhz: list[float] = []
        self.tool_ram_mb: list[float] = []
        self.tool_cpu_pct: list[float] = []
        self.flex_mode_breaches = 0
        self.sources: set[str] = set()
        self.per_process: dict[str, _ProcessFrameBucket] = {}

        # Rolling window + last-known values for fast `snapshot_live()`
        self.recent_samples: deque[dict[str, Any]] = deque()
        self.latest_ts_ms: int = 0
        self.last_known: dict[str, Any] = {
            "gpu_util_pct": None,
            "cpu_util_pct": None,
            "cpu_freq_pct": None,
            "ram_used_mb": None,
            "in_dual_channel_zone": None,
            "temp_c": None,
            "thermal_sensor_static": False,
            "pkg_watts": None,
            "cpu_watts": None,
            "igpu_watts": None,
            "shared_vram_mb": None,
            "magpie_scaling": None,
            "gpu_clock_mhz": None,
            "tool_ram_mb": None,
            "tool_cpu_pct": None,
        }

    def normalize_sample(self, sample: dict[str, Any]) -> dict[str, Any]:
        ts_ms = _to_int(sample.get("ts_ms"))
        if ts_ms is None or ts_ms <= 0:
            ts_ms = int(time.time() * 1000)

        source_raw = sample.get("source")
        source = str(source_raw).strip() if source_raw else "unknown"

        process_raw = sample.get("process_name")
        process_name = str(process_raw).strip() if process_raw else None

        frametime_ms = _to_float(sample.get("frametime_ms"))
        if frametime_ms is not None and frametime_ms <= 0.0:
            frametime_ms = None

        fps = _to_float(sample.get("fps"))
        if fps is not None and fps <= 0.0:
            fps = None

        if frametime_ms is not None and fps is None:
            fps = 1000.0 / frametime_ms
        elif fps is not None and frametime_ms is None:
            frametime_ms = 1000.0 / fps

        display_latency_ms = _to_float(sample.get("display_latency_ms"))
        if display_latency_ms is not None and display_latency_ms < 0.0:
            display_latency_ms = None

        cpu_busy_ms = _to_float(sample.get("cpu_busy_ms"))
        if cpu_busy_ms is not None and cpu_busy_ms < 0.0:
            cpu_busy_ms = None

        gpu_busy_ms = _to_float(sample.get("gpu_busy_ms"))
        if gpu_busy_ms is not None and gpu_busy_ms < 0.0:
            gpu_busy_ms = None

        gpu_util_pct = _to_float(sample.get("gpu_util_pct"))
        if gpu_util_pct is not None:
            gpu_util_pct = max(0.0, min(100.0, gpu_util_pct))

        cpu_util_pct = _to_float(sample.get("cpu_util_pct"))
        if cpu_util_pct is not None:
            cpu_util_pct = max(0.0, min(100.0, cpu_util_pct))

        cpu_freq_pct = _to_float(sample.get("cpu_freq_pct"))
        if cpu_freq_pct is not None:
            cpu_freq_pct = max(0.0, min(300.0, cpu_freq_pct))

        ram_used_mb = _to_float(sample.get("ram_used_mb"))
        if ram_used_mb is not None and ram_used_mb < 0.0:
            ram_used_mb = None

        ceiling_mb = _to_float(sample.get("ram_dual_channel_ceiling_mb"))
        if ceiling_mb is None:
            ceiling_mb = self.dual_channel_ceiling_mb

        raw_in_zone = sample.get("in_dual_channel_zone")
        if isinstance(raw_in_zone, bool):
            in_dual_channel_zone: bool | None = raw_in_zone
        elif ram_used_mb is not None and ceiling_mb is not None and ceiling_mb > 0.0:
            in_dual_channel_zone = ram_used_mb <= ceiling_mb
        else:
            in_dual_channel_zone = None

        temp_c = _to_float(sample.get("temp_c"))
        if temp_c is not None and not (-20.0 <= temp_c <= 150.0):
            temp_c = None

        raw_static = sample.get("thermal_sensor_static")
        thermal_sensor_static = raw_static if isinstance(raw_static, bool) else None

        pkg_watts = _to_float(sample.get("pkg_watts"))
        if pkg_watts is not None and pkg_watts < 0.0:
            pkg_watts = None

        cpu_watts = _to_float(sample.get("cpu_watts"))
        if cpu_watts is not None and cpu_watts < 0.0:
            cpu_watts = None

        igpu_watts = _to_float(sample.get("igpu_watts"))
        if igpu_watts is not None and igpu_watts < 0.0:
            igpu_watts = None

        shared_vram_mb = _to_float(sample.get("shared_vram_mb"))
        if shared_vram_mb is not None and shared_vram_mb < 0.0:
            shared_vram_mb = None

        raw_magpie = sample.get("magpie_scaling")
        magpie_scaling = raw_magpie if isinstance(raw_magpie, bool) else None

        gpu_clock_mhz = _to_float(sample.get("gpu_clock_mhz"))
        if gpu_clock_mhz is not None and gpu_clock_mhz <= 0.0:
            gpu_clock_mhz = None

        tool_ram_mb = _to_float(sample.get("tool_ram_mb"))
        if tool_ram_mb is not None and tool_ram_mb < 0.0:
            tool_ram_mb = None

        tool_cpu_pct = _to_float(sample.get("tool_cpu_pct"))
        if tool_cpu_pct is not None:
            tool_cpu_pct = max(0.0, min(100.0, tool_cpu_pct))

        return {
            "ts_ms": ts_ms,
            "source": source,
            "process_name": process_name,
            "fps": _round_opt(fps, 2),
            "frametime_ms": _round_opt(frametime_ms, 3),
            "display_latency_ms": _round_opt(display_latency_ms, 3),
            "cpu_busy_ms": _round_opt(cpu_busy_ms, 3),
            "gpu_busy_ms": _round_opt(gpu_busy_ms, 3),
            "gpu_util_pct": _round_opt(gpu_util_pct, 2),
            "cpu_util_pct": _round_opt(cpu_util_pct, 2),
            "cpu_freq_pct": _round_opt(cpu_freq_pct, 2),
            "ram_used_mb": _round_opt(ram_used_mb, 2),
            "ram_dual_channel_ceiling_mb": _round_opt(ceiling_mb, 2),
            "in_dual_channel_zone": in_dual_channel_zone,
            "temp_c": _round_opt(temp_c, 2),
            "thermal_sensor_static": thermal_sensor_static,
            "pkg_watts": _round_opt(pkg_watts, 2),
            "cpu_watts": _round_opt(cpu_watts, 2),
            "igpu_watts": _round_opt(igpu_watts, 2),
            "shared_vram_mb": _round_opt(shared_vram_mb, 1),
            "magpie_scaling": magpie_scaling,
            "gpu_clock_mhz": _round_opt(gpu_clock_mhz, 1),
            "tool_ram_mb": _round_opt(tool_ram_mb, 2),
            "tool_cpu_pct": _round_opt(tool_cpu_pct, 3),
        }

    def _is_flex_mode_breach(self, normalized: dict[str, Any]) -> bool:
        ram_used = normalized["ram_used_mb"]
        ceiling = normalized["ram_dual_channel_ceiling_mb"]
        if ceiling is None:
            ceiling = self.dual_channel_ceiling_mb

        if ram_used is not None and ceiling is not None and ceiling > 0.0:
            warn_threshold = (
                ceiling - FLEX_MODE_SAFETY_MARGIN_MB
                if ceiling > FLEX_MODE_SAFETY_MARGIN_MB
                else ceiling
            )
            if ram_used > warn_threshold:
                return True

        return normalized["in_dual_channel_zone"] is False

    def add_normalized(self, normalized: dict[str, Any], *, track_live: bool = True) -> None:
        self.sample_count += 1
        self.sources.add(normalized["source"])

        if self.dual_channel_ceiling_mb is None and normalized["ram_dual_channel_ceiling_mb"] is not None:
            self.dual_channel_ceiling_mb = normalized["ram_dual_channel_ceiling_mb"]

        ft = normalized["frametime_ms"]
        if ft is not None:
            self.frametimes_ms.append(ft)
        if normalized["fps"] is not None:
            self.fps_values.append(normalized["fps"])
        if normalized["display_latency_ms"] is not None:
            self.display_latencies_ms.append(normalized["display_latency_ms"])
        if normalized["cpu_busy_ms"] is not None:
            self.cpu_busy_ms.append(normalized["cpu_busy_ms"])
        if normalized["gpu_busy_ms"] is not None:
            self.gpu_busy_ms.append(normalized["gpu_busy_ms"])
        if normalized["gpu_util_pct"] is not None:
            self.gpu_utils_pct.append(normalized["gpu_util_pct"])
            self.last_known["gpu_util_pct"] = normalized["gpu_util_pct"]
        if normalized["cpu_util_pct"] is not None:
            self.cpu_utils_pct.append(normalized["cpu_util_pct"])
            self.last_known["cpu_util_pct"] = normalized["cpu_util_pct"]
        if normalized["cpu_freq_pct"] is not None:
            self.cpu_freqs_pct.append(normalized["cpu_freq_pct"])
            self.last_known["cpu_freq_pct"] = normalized["cpu_freq_pct"]
        if normalized["ram_used_mb"] is not None:
            self.ram_used_mb.append(normalized["ram_used_mb"])
            self.last_known["ram_used_mb"] = normalized["ram_used_mb"]
        if normalized["in_dual_channel_zone"] is not None:
            self.last_known["in_dual_channel_zone"] = normalized["in_dual_channel_zone"]
        if normalized["temp_c"] is not None:
            self.temps_c.append(normalized["temp_c"])
            self.last_known["temp_c"] = normalized["temp_c"]
        if normalized["thermal_sensor_static"] is not None:
            self.thermal_static_flags.append(normalized["thermal_sensor_static"])
            self.last_known["thermal_sensor_static"] = normalized["thermal_sensor_static"]
        if normalized["pkg_watts"] is not None:
            self.pkg_watts.append(normalized["pkg_watts"])
            self.last_known["pkg_watts"] = normalized["pkg_watts"]
        if normalized["cpu_watts"] is not None:
            self.cpu_watts.append(normalized["cpu_watts"])
            self.last_known["cpu_watts"] = normalized["cpu_watts"]
        if normalized["igpu_watts"] is not None:
            self.igpu_watts.append(normalized["igpu_watts"])
            self.last_known["igpu_watts"] = normalized["igpu_watts"]
        if normalized["shared_vram_mb"] is not None:
            self.shared_vram_mb.append(normalized["shared_vram_mb"])
            self.last_known["shared_vram_mb"] = normalized["shared_vram_mb"]
        if normalized["magpie_scaling"] is not None:
            self.magpie_scaling_flags.append(normalized["magpie_scaling"])
            self.last_known["magpie_scaling"] = normalized["magpie_scaling"]
        if normalized["gpu_clock_mhz"] is not None:
            self.gpu_clock_mhz.append(normalized["gpu_clock_mhz"])
            self.last_known["gpu_clock_mhz"] = normalized["gpu_clock_mhz"]
        if normalized["tool_ram_mb"] is not None:
            self.tool_ram_mb.append(normalized["tool_ram_mb"])
            self.last_known["tool_ram_mb"] = normalized["tool_ram_mb"]
        if normalized["tool_cpu_pct"] is not None:
            self.tool_cpu_pct.append(normalized["tool_cpu_pct"])
            self.last_known["tool_cpu_pct"] = normalized["tool_cpu_pct"]
        if self._is_flex_mode_breach(normalized):
            self.flex_mode_breaches += 1

        # Group frame samples by process for game isolation.
        proc = normalized["process_name"]
        if proc and ft is not None:
            proc_key = Path(proc).name.lower()
            bucket = self.per_process.get(proc_key)
            if bucket is None:
                bucket = _ProcessFrameBucket(Path(proc).name)
                self.per_process[proc_key] = bucket
            bucket.frametimes_ms.append(ft)
            if normalized["source"].lower() == "presentmon":
                bucket.presentmon_frames += 1
            if normalized["gpu_busy_ms"] is not None:
                bucket.gpu_busy_ms.append(normalized["gpu_busy_ms"])
            if normalized["cpu_busy_ms"] is not None:
                bucket.cpu_busy_ms.append(normalized["cpu_busy_ms"])
            if normalized["display_latency_ms"] is not None:
                bucket.display_latencies_ms.append(normalized["display_latency_ms"])

        if track_live:
            ts = normalized["ts_ms"]
            if ts > self.latest_ts_ms:
                self.latest_ts_ms = ts
            self.recent_samples.append(normalized)
            prune_before = self.latest_ts_ms - int(DEFAULT_LIVE_WINDOW_SECONDS * 2000)
            while self.recent_samples and self.recent_samples[0]["ts_ms"] < prune_before:
                self.recent_samples.popleft()

    def _select_primary_game_key(self, buckets: dict[str, _ProcessFrameBucket]) -> str | None:
        eligible = [
            (key, bucket)
            for key, bucket in buckets.items()
            if bucket.frametimes_ms and not is_excluded_process(bucket.display_name)
        ]
        if not eligible:
            return None

        pm_eligible = [(k, b) for k, b in eligible if b.presentmon_frames > 0]
        if pm_eligible:
            best_key, _ = max(pm_eligible, key=lambda item: (item[1].presentmon_frames, len(item[1].frametimes_ms)))
            return best_key

        best_key, _ = max(eligible, key=lambda item: len(item[1].frametimes_ms))
        return best_key

    def build_summary(self) -> dict[str, Any]:
        global_stats = _compute_frame_stats(self.frametimes_ms)
        all_processes_fps_avg = global_stats["fps_avg"]
        if all_processes_fps_avg is None and self.fps_values:
            all_processes_fps_avg = _avg(self.fps_values)

        per_process_summary: dict[str, dict[str, Any]] = {}
        sorted_buckets = sorted(
            self.per_process.values(),
            key=lambda b: len(b.frametimes_ms),
            reverse=True,
        )
        for bucket in sorted_buckets:
            p_stats = _compute_frame_stats(bucket.frametimes_ms)
            per_process_summary[bucket.display_name] = {
                "frames": p_stats["frames"],
                "fps_avg": _round_opt(p_stats["fps_avg"], 2),
                "fps_1pct_low": _round_opt(p_stats["fps_1pct_low"], 2),
                "frametime_avg_ms": _round_opt(p_stats["frametime_avg_ms"], 3),
                "gpu_busy_avg_ms": _round_opt(_avg(bucket.gpu_busy_ms), 3),
                "display_latency_avg_ms": _round_opt(_avg(bucket.display_latencies_ms), 3),
            }

        primary_key = self._select_primary_game_key(self.per_process)
        primary_game: str | None = None
        game_stats: dict[str, Any] | None = None
        game_gpu_busy_avg: float | None = None
        game_display_latency_avg: float | None = None

        if primary_key is not None:
            primary_bucket = self.per_process[primary_key]
            primary_game = primary_bucket.display_name
            game_stats = _compute_frame_stats(primary_bucket.frametimes_ms)
            game_gpu_busy_avg = _avg(primary_bucket.gpu_busy_ms)
            game_display_latency_avg = _avg(primary_bucket.display_latencies_ms)

        # Prefer isolated primary game frame metrics when detected; fallback to global aggregate.
        active_stats = game_stats if game_stats is not None else global_stats
        fps_avg = active_stats["fps_avg"]
        if fps_avg is None and self.fps_values:
            fps_avg = _avg(self.fps_values)

        gpu_util_avg = _avg(self.gpu_utils_pct)
        gpu_util_p95 = _percentile(sorted(self.gpu_utils_pct), 95.0) if self.gpu_utils_pct else None
        cpu_util_avg = _avg(self.cpu_utils_pct)
        cpu_freq_avg = _avg(self.cpu_freqs_pct)
        cpu_freq_peak = max(self.cpu_freqs_pct) if self.cpu_freqs_pct else None
        gpu_busy_avg = _avg(self.gpu_busy_ms)
        temp_avg = _avg(self.temps_c)
        temp_peak = max(self.temps_c) if self.temps_c else None
        pkg_watts_avg = _avg(self.pkg_watts)
        pkg_watts_peak = max(self.pkg_watts) if self.pkg_watts else None
        cpu_watts_avg = _avg(self.cpu_watts)
        igpu_watts_avg = _avg(self.igpu_watts)
        shared_vram_peak_mb = max(self.shared_vram_mb) if self.shared_vram_mb else None
        magpie_scaling_pct = (
            (100.0 * sum(1 for flag in self.magpie_scaling_flags if flag) / len(self.magpie_scaling_flags))
            if self.magpie_scaling_flags
            else None
        )
        gpu_clock_avg_mhz = _avg(self.gpu_clock_mhz)

        thermal_sensor_static = _infer_static_thermal(
            self.temps_c,
            self.gpu_utils_pct,
            self.cpu_utils_pct,
            self.thermal_static_flags,
        )
        thermal_load_index, thermal_state = compute_thermal_load(
            gpu_util_pct=gpu_util_p95 if gpu_util_p95 is not None else gpu_util_avg,
            gpu_busy_ms=game_gpu_busy_avg if game_gpu_busy_avg is not None else gpu_busy_avg,
            cpu_util_pct=cpu_util_avg,
            cpu_freq_pct=cpu_freq_avg,
            temp_c=temp_peak,
            temp_static=thermal_sensor_static,
            pkg_watts=pkg_watts_avg,
        )

        return {
            "session_id": self.session_id,
            "sample_count": self.sample_count,
            "frame_sample_count": len(self.frametimes_ms),
            "primary_game": primary_game,
            "game_fps_avg": _round_opt(game_stats["fps_avg"], 2) if game_stats else None,
            "game_fps_1pct_low": _round_opt(game_stats["fps_1pct_low"], 2) if game_stats else None,
            "game_frametime_avg_ms": _round_opt(game_stats["frametime_avg_ms"], 3) if game_stats else None,
            "game_gpu_busy_avg_ms": _round_opt(game_gpu_busy_avg, 3),
            "game_display_latency_avg_ms": _round_opt(game_display_latency_avg, 3),
            "per_process": per_process_summary,
            "all_processes_fps_avg": _round_opt(all_processes_fps_avg, 2),
            "fps_avg": _round_opt(fps_avg, 2),
            "fps_1pct_low": _round_opt(active_stats["fps_1pct_low"], 2),
            "fps_0_1pct_low": _round_opt(active_stats["fps_0_1pct_low"], 2),
            "frametime_avg_ms": _round_opt(active_stats["frametime_avg_ms"], 3),
            "frametime_p95_ms": _round_opt(active_stats["frametime_p95_ms"], 3),
            "frametime_p99_ms": _round_opt(active_stats["frametime_p99_ms"], 3),
            "stutter_frames": active_stats["stutter_frames"],
            "display_latency_avg_ms": _round_opt(_avg(self.display_latencies_ms), 3),
            "cpu_busy_avg_ms": _round_opt(_avg(self.cpu_busy_ms), 3),
            "gpu_busy_avg_ms": _round_opt(gpu_busy_avg, 3),
            "gpu_util_avg_pct": _round_opt(gpu_util_avg, 2),
            "gpu_util_p95_pct": _round_opt(gpu_util_p95, 2),
            "cpu_util_avg_pct": _round_opt(cpu_util_avg, 2),
            "cpu_freq_avg_pct": _round_opt(cpu_freq_avg, 2),
            "cpu_freq_peak_pct": _round_opt(cpu_freq_peak, 2),
            "ram_avg_mb": _round_opt(_avg(self.ram_used_mb), 2),
            "ram_peak_mb": _round_opt(max(self.ram_used_mb) if self.ram_used_mb else None, 2),
            "dual_channel_ceiling_mb": _round_opt(self.dual_channel_ceiling_mb, 2),
            "flex_mode_breaches": self.flex_mode_breaches,
            "temp_avg_c": _round_opt(temp_avg, 2),
            "temp_peak_c": _round_opt(temp_peak, 2),
            "thermal_sensor_static": thermal_sensor_static,
            "thermal_load_index": thermal_load_index,
            "thermal_state": thermal_state,
            "pkg_watts_avg": _round_opt(pkg_watts_avg, 2),
            "pkg_watts_peak": _round_opt(pkg_watts_peak, 2),
            "cpu_watts_avg": _round_opt(cpu_watts_avg, 2),
            "igpu_watts_avg": _round_opt(igpu_watts_avg, 2),
            "shared_vram_peak_mb": _round_opt(shared_vram_peak_mb, 1),
            "magpie_scaling_pct": _round_opt(magpie_scaling_pct, 1),
            "gpu_clock_avg_mhz": _round_opt(gpu_clock_avg_mhz, 1),
            "tool_ram_avg_mb": _round_opt(_avg(self.tool_ram_mb), 2),
            "tool_cpu_avg_pct": _round_opt(_avg(self.tool_cpu_pct), 3),
            "sources": sorted(self.sources),
        }

    def build_live_snapshot(self, window_seconds: float = DEFAULT_LIVE_WINDOW_SECONDS) -> dict[str, Any]:
        window_ms = int(max(0.5, window_seconds) * 1000)
        cutoff = self.latest_ts_ms - window_ms
        window_samples = [s for s in self.recent_samples if s["ts_ms"] >= cutoff]

        win_buckets: dict[str, _ProcessFrameBucket] = {}
        win_gpu_utils: list[float] = []
        win_cpu_utils: list[float] = []
        win_cpu_freqs: list[float] = []
        win_temps: list[float] = []
        win_static_flags: list[bool] = []
        win_ram: list[float] = []
        win_in_zone: list[bool] = []
        win_pkg_watts: list[float] = []
        win_cpu_watts: list[float] = []
        win_igpu_watts: list[float] = []
        win_shared_vram: list[float] = []
        win_magpie: list[bool] = []
        win_gpu_clock: list[float] = []
        win_tool_ram: list[float] = []
        win_tool_cpu: list[float] = []

        for s in window_samples:
            proc = s["process_name"]
            ft = s["frametime_ms"]
            if proc and ft is not None:
                key = Path(proc).name.lower()
                bucket = win_buckets.get(key)
                if bucket is None:
                    bucket = _ProcessFrameBucket(Path(proc).name)
                    win_buckets[key] = bucket
                bucket.frametimes_ms.append(ft)
                if s["source"].lower() == "presentmon":
                    bucket.presentmon_frames += 1
                if s["gpu_busy_ms"] is not None:
                    bucket.gpu_busy_ms.append(s["gpu_busy_ms"])
                if s["display_latency_ms"] is not None:
                    bucket.display_latencies_ms.append(s["display_latency_ms"])

            if s["gpu_util_pct"] is not None:
                win_gpu_utils.append(s["gpu_util_pct"])
            if s["cpu_util_pct"] is not None:
                win_cpu_utils.append(s["cpu_util_pct"])
            if s["cpu_freq_pct"] is not None:
                win_cpu_freqs.append(s["cpu_freq_pct"])
            if s["temp_c"] is not None:
                win_temps.append(s["temp_c"])
            if s["thermal_sensor_static"] is not None:
                win_static_flags.append(s["thermal_sensor_static"])
            if s["ram_used_mb"] is not None:
                win_ram.append(s["ram_used_mb"])
            if s["in_dual_channel_zone"] is not None:
                win_in_zone.append(s["in_dual_channel_zone"])
            if s["pkg_watts"] is not None:
                win_pkg_watts.append(s["pkg_watts"])
            if s["cpu_watts"] is not None:
                win_cpu_watts.append(s["cpu_watts"])
            if s["igpu_watts"] is not None:
                win_igpu_watts.append(s["igpu_watts"])
            if s["shared_vram_mb"] is not None:
                win_shared_vram.append(s["shared_vram_mb"])
            if s["magpie_scaling"] is not None:
                win_magpie.append(s["magpie_scaling"])
            if s["gpu_clock_mhz"] is not None:
                win_gpu_clock.append(s["gpu_clock_mhz"])
            if s["tool_ram_mb"] is not None:
                win_tool_ram.append(s["tool_ram_mb"])
            if s["tool_cpu_pct"] is not None:
                win_tool_cpu.append(s["tool_cpu_pct"])

        primary_key = self._select_primary_game_key(win_buckets)
        primary_game: str | None = None
        game_fps_live: float | None = None
        game_fps_1pct: float | None = None
        game_gpu_busy: float | None = None

        if primary_key is not None:
            bucket = win_buckets[primary_key]
            primary_game = bucket.display_name
            stats = _compute_frame_stats(bucket.frametimes_ms)
            game_fps_live = stats["fps_avg"]
            game_fps_1pct = stats["fps_1pct_low"]
            game_gpu_busy = _avg(bucket.gpu_busy_ms)
        else:
            session_primary = self._select_primary_game_key(self.per_process)
            if session_primary is not None:
                primary_game = self.per_process[session_primary].display_name

        gpu_util_live = _avg(win_gpu_utils) if win_gpu_utils else self.last_known["gpu_util_pct"]
        cpu_util_live = _avg(win_cpu_utils) if win_cpu_utils else self.last_known["cpu_util_pct"]
        cpu_freq_live = _avg(win_cpu_freqs) if win_cpu_freqs else self.last_known["cpu_freq_pct"]
        ram_used_live = win_ram[-1] if win_ram else self.last_known["ram_used_mb"]
        temp_live = win_temps[-1] if win_temps else self.last_known["temp_c"]
        pkg_watts_live = _avg(win_pkg_watts) if win_pkg_watts else self.last_known["pkg_watts"]
        cpu_watts_live = _avg(win_cpu_watts) if win_cpu_watts else self.last_known["cpu_watts"]
        igpu_watts_live = _avg(win_igpu_watts) if win_igpu_watts else self.last_known["igpu_watts"]
        shared_vram_live = win_shared_vram[-1] if win_shared_vram else self.last_known["shared_vram_mb"]
        magpie_scaling_live = win_magpie[-1] if win_magpie else self.last_known["magpie_scaling"]
        gpu_clock_live = _avg(win_gpu_clock) if win_gpu_clock else self.last_known["gpu_clock_mhz"]
        tool_ram_live = win_tool_ram[-1] if win_tool_ram else self.last_known["tool_ram_mb"]
        tool_cpu_live = win_tool_cpu[-1] if win_tool_cpu else self.last_known["tool_cpu_pct"]

        if win_in_zone:
            in_dual_channel_zone: bool | None = win_in_zone[-1]
        elif (
            ram_used_live is not None
            and self.dual_channel_ceiling_mb is not None
            and self.dual_channel_ceiling_mb > 0.0
        ):
            in_dual_channel_zone = ram_used_live <= self.dual_channel_ceiling_mb
        else:
            in_dual_channel_zone = self.last_known["in_dual_channel_zone"]

        thermal_static = _infer_static_thermal(
            self.temps_c or win_temps,
            self.gpu_utils_pct or win_gpu_utils,
            self.cpu_utils_pct or win_cpu_utils,
            self.thermal_static_flags or win_static_flags,
        )
        thermal_idx, thermal_state = compute_thermal_load(
            gpu_util_pct=gpu_util_live,
            gpu_busy_ms=game_gpu_busy,
            cpu_util_pct=cpu_util_live,
            cpu_freq_pct=cpu_freq_live,
            temp_c=temp_live,
            temp_static=thermal_static,
            pkg_watts=pkg_watts_live,
        )

        return {
            "primary_game": primary_game,
            "game_fps_live": _round_opt(game_fps_live, 2),
            "game_fps_1pct_low": _round_opt(game_fps_1pct, 2),
            "game_gpu_busy_ms": _round_opt(game_gpu_busy, 3),
            "gpu_util_pct": _round_opt(gpu_util_live, 2),
            "cpu_util_pct": _round_opt(cpu_util_live, 2),
            "cpu_freq_pct": _round_opt(cpu_freq_live, 2),
            "ram_used_mb": _round_opt(ram_used_live, 2),
            "dual_channel_ceiling_mb": _round_opt(self.dual_channel_ceiling_mb, 2),
            "in_dual_channel_zone": in_dual_channel_zone,
            "temp_c": _round_opt(temp_live, 2),
            "thermal_sensor_static": thermal_static,
            "thermal_load_index": thermal_idx,
            "thermal_state": thermal_state,
            "pkg_watts": _round_opt(pkg_watts_live, 2),
            "cpu_watts": _round_opt(cpu_watts_live, 2),
            "igpu_watts": _round_opt(igpu_watts_live, 2),
            "shared_vram_mb": _round_opt(shared_vram_live, 1),
            "magpie_scaling": magpie_scaling_live,
            "gpu_clock_mhz": _round_opt(gpu_clock_live, 1),
            "tool_ram_mb": _round_opt(tool_ram_live, 2),
            "tool_cpu_pct": _round_opt(tool_cpu_live, 3),
            "sample_count": self.sample_count,
        }


class TelemetryBus:
    """Collects, normalizes, persists, isolates game frames, and summarizes non-invasive telemetry."""

    def __init__(
        self,
        session_id: str,
        telemetry_dir: Path,
        dual_channel_ceiling_mb: float | None = None,
    ) -> None:
        self.session_id = session_id
        self.telemetry_dir = Path(telemetry_dir)
        self.telemetry_dir.mkdir(parents=True, exist_ok=True)
        self.dual_channel_ceiling_mb = _to_float(dual_channel_ceiling_mb)
        self.jsonl_path = self.telemetry_dir / f"{session_id}.jsonl"
        self.summary_path = self.telemetry_dir / f"{session_id}_summary.json"

        self._lock = threading.Lock()
        self._acc = _TelemetryAccumulator(
            session_id=session_id,
            dual_channel_ceiling_mb=self.dual_channel_ceiling_mb,
        )

    def publish(self, sample: dict[str, Any]) -> None:
        """Validate, normalize, append to JSONL, and accumulate telemetry metrics."""
        normalized = self._acc.normalize_sample(sample)
        serialized = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))

        with self._lock:
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(serialized + "\n")
            self._acc.add_normalized(normalized, track_live=True)

    def snapshot_live(self, window_seconds: float = DEFAULT_LIVE_WINDOW_SECONDS) -> dict[str, Any]:
        """Return a thread-safe live rolling-window telemetry snapshot (~5 s)."""
        with self._lock:
            return self._acc.build_live_snapshot(window_seconds=window_seconds)

    def summarize(self) -> dict[str, Any]:
        """Compute aggregate performance, isolated game pacing, memory, thermal, and overhead stats."""
        with self._lock:
            return self._acc.build_summary()

    def save_summary(self) -> Path:
        """Persist the computed session summary JSON and return its path."""
        summary = self.summarize()
        self.telemetry_dir.mkdir(parents=True, exist_ok=True)
        self.summary_path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return self.summary_path


def analyze_jsonl_file(
    jsonl_path: Path,
    dual_channel_ceiling_mb: float | None = 16384.0,
) -> dict[str, Any]:
    """Pure analyzer that reads a recorded `.jsonl` telemetry file and returns an enriched summary."""
    path = Path(jsonl_path)
    acc = _TelemetryAccumulator(
        session_id=path.stem,
        dual_channel_ceiling_mb=dual_channel_ceiling_mb,
    )
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            try:
                sample = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(sample, dict):
                continue
            normalized = acc.normalize_sample(sample)
            acc.add_normalized(normalized, track_live=False)
    return acc.build_summary()


def load_latest_summary(telemetry_dir: Path) -> dict[str, Any] | None:
    """Load the most recently modified `*_summary.json` file in `telemetry_dir`."""
    directory = Path(telemetry_dir)
    if not directory.is_dir():
        return None

    candidates = list(directory.glob("*_summary.json"))
    if not candidates:
        return None

    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            return data
    return None
