"""Thread-safe telemetry bus with JSONL persistence and frame-pacing analytics."""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any


FLEX_MODE_SAFETY_MARGIN_MB = 1536.0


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


class TelemetryBus:
    """Collects, normalizes, persists, and summarizes non-invasive telemetry samples."""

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
        self._sample_count = 0
        self._frametimes_ms: list[float] = []
        self._fps_values: list[float] = []
        self._display_latencies_ms: list[float] = []
        self._cpu_busy_ms: list[float] = []
        self._gpu_busy_ms: list[float] = []
        self._gpu_utils_pct: list[float] = []
        self._ram_used_mb: list[float] = []
        self._temps_c: list[float] = []
        self._flex_mode_breaches = 0
        self._sources: set[str] = set()

    def _normalize_sample(self, sample: dict[str, Any]) -> dict[str, Any]:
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
            "ram_used_mb": _round_opt(ram_used_mb, 2),
            "ram_dual_channel_ceiling_mb": _round_opt(ceiling_mb, 2),
            "in_dual_channel_zone": in_dual_channel_zone,
            "temp_c": _round_opt(temp_c, 2),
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

    def publish(self, sample: dict[str, Any]) -> None:
        """Validate, normalize, append to JSONL, and accumulate telemetry metrics."""
        normalized = self._normalize_sample(sample)
        serialized = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))

        with self._lock:
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(serialized + "\n")

            self._sample_count += 1
            self._sources.add(normalized["source"])

            if normalized["frametime_ms"] is not None:
                self._frametimes_ms.append(normalized["frametime_ms"])
            if normalized["fps"] is not None:
                self._fps_values.append(normalized["fps"])
            if normalized["display_latency_ms"] is not None:
                self._display_latencies_ms.append(normalized["display_latency_ms"])
            if normalized["cpu_busy_ms"] is not None:
                self._cpu_busy_ms.append(normalized["cpu_busy_ms"])
            if normalized["gpu_busy_ms"] is not None:
                self._gpu_busy_ms.append(normalized["gpu_busy_ms"])
            if normalized["gpu_util_pct"] is not None:
                self._gpu_utils_pct.append(normalized["gpu_util_pct"])
            if normalized["ram_used_mb"] is not None:
                self._ram_used_mb.append(normalized["ram_used_mb"])
            if normalized["temp_c"] is not None:
                self._temps_c.append(normalized["temp_c"])
            if self._is_flex_mode_breach(normalized):
                self._flex_mode_breaches += 1

    def summarize(self) -> dict[str, Any]:
        """Compute aggregate performance, pacing, memory, and thermal statistics."""
        with self._lock:
            sample_count = self._sample_count
            frametimes = list(self._frametimes_ms)
            fps_values = list(self._fps_values)
            display_latencies = list(self._display_latencies_ms)
            cpu_busy = list(self._cpu_busy_ms)
            gpu_busy = list(self._gpu_busy_ms)
            gpu_utils = list(self._gpu_utils_pct)
            ram_used = list(self._ram_used_mb)
            temps = list(self._temps_c)
            flex_breaches = self._flex_mode_breaches
            sources = sorted(self._sources)
            ceiling_mb = self.dual_channel_ceiling_mb

        frame_sample_count = len(frametimes)
        frametime_avg: float | None = None
        frametime_p95: float | None = None
        frametime_p99: float | None = None
        fps_avg: float | None = None
        fps_1pct_low: float | None = None
        fps_0_1pct_low: float | None = None
        stutter_frames = 0

        if frametimes:
            sorted_ft = sorted(frametimes)
            frametime_avg = sum(sorted_ft) / len(sorted_ft)
            frametime_p95 = _percentile(sorted_ft, 95.0)
            frametime_p99 = _percentile(sorted_ft, 99.0)
            frametime_p999 = _percentile(sorted_ft, 99.9)

            if frametime_avg > 0.0:
                fps_avg = 1000.0 / frametime_avg
            if frametime_p99 is not None and frametime_p99 > 0.0:
                fps_1pct_low = 1000.0 / frametime_p99
            if frametime_p999 is not None and frametime_p999 > 0.0:
                fps_0_1pct_low = 1000.0 / frametime_p999

            stutter_threshold = max(25.0, 2.0 * frametime_avg)
            stutter_frames = sum(1 for ft in sorted_ft if ft > stutter_threshold)
        elif fps_values:
            fps_avg = sum(fps_values) / len(fps_values)

        def _avg(values: list[float]) -> float | None:
            return (sum(values) / len(values)) if values else None

        return {
            "session_id": self.session_id,
            "sample_count": sample_count,
            "frame_sample_count": frame_sample_count,
            "fps_avg": _round_opt(fps_avg, 2),
            "fps_1pct_low": _round_opt(fps_1pct_low, 2),
            "fps_0_1pct_low": _round_opt(fps_0_1pct_low, 2),
            "frametime_avg_ms": _round_opt(frametime_avg, 3),
            "frametime_p95_ms": _round_opt(frametime_p95, 3),
            "frametime_p99_ms": _round_opt(frametime_p99, 3),
            "stutter_frames": stutter_frames,
            "display_latency_avg_ms": _round_opt(_avg(display_latencies), 3),
            "cpu_busy_avg_ms": _round_opt(_avg(cpu_busy), 3),
            "gpu_busy_avg_ms": _round_opt(_avg(gpu_busy), 3),
            "gpu_util_avg_pct": _round_opt(_avg(gpu_utils), 2),
            "ram_avg_mb": _round_opt(_avg(ram_used), 2),
            "ram_peak_mb": _round_opt(max(ram_used) if ram_used else None, 2),
            "dual_channel_ceiling_mb": _round_opt(ceiling_mb, 2),
            "flex_mode_breaches": flex_breaches,
            "temp_avg_c": _round_opt(_avg(temps), 2),
            "temp_peak_c": _round_opt(max(temps) if temps else None, 2),
            "sources": sources,
        }

    def save_summary(self) -> Path:
        """Persist the computed session summary JSON and return its path."""
        summary = self.summarize()
        self.telemetry_dir.mkdir(parents=True, exist_ok=True)
        self.summary_path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return self.summary_path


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
