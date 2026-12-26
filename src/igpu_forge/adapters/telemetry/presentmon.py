"""Non-invasive PresentMon CLI telemetry collector (Windows ETW, v1.x and v2.x)."""

from __future__ import annotations

import csv
import math
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator


_INVALID_TOKENS = {"", "na", "n/a", "nan", "null", "none", "-"}


def _parse_metric(row_lower: dict[str, str], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        raw = row_lower.get(key)
        if raw is None:
            continue
        cleaned = str(raw).strip()
        if cleaned.lower() in _INVALID_TOKENS:
            continue
        try:
            value = float(cleaned)
        except ValueError:
            continue
        if math.isfinite(value):
            return value
    return None


def _parse_text(row_lower: dict[str, str], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        raw = row_lower.get(key)
        if raw is None:
            continue
        cleaned = str(raw).strip()
        if cleaned and cleaned.lower() not in _INVALID_TOKENS:
            return cleaned
    return None


def parse_presentmon_row(
    row: dict[str, str],
    dual_channel_ceiling_mb: float | None = None,
) -> dict[str, Any] | None:
    """Parse a single PresentMon v1.x or v2.x CSV row into a normalized sample."""
    if not isinstance(row, dict) or not row:
        return None

    row_lower: dict[str, str] = {}
    for key, value in row.items():
        if key is None:
            continue
        norm_key = str(key).strip().lstrip("\ufeff").lower()
        if norm_key:
            row_lower[norm_key] = "" if value is None else str(value)

    frametime_ms = _parse_metric(
        row_lower,
        ("frametime", "msbetweenpresents", "msbetweendisplaychange"),
    )
    if frametime_ms is None or frametime_ms <= 0.0:
        return None

    display_latency_ms = _parse_metric(
        row_lower,
        ("displaylatency", "msuntildisplayed", "clicktophotonlatency"),
    )
    if display_latency_ms is not None and display_latency_ms < 0.0:
        display_latency_ms = None

    cpu_busy_ms = _parse_metric(row_lower, ("cpubusy", "mscpubusy"))
    if cpu_busy_ms is not None and cpu_busy_ms < 0.0:
        cpu_busy_ms = None

    gpu_busy_ms = _parse_metric(row_lower, ("gpubusy", "msgpubusy", "gpuduration"))
    if gpu_busy_ms is not None and gpu_busy_ms < 0.0:
        gpu_busy_ms = None

    process_name = _parse_text(row_lower, ("application", "processname"))
    fps = round(1000.0 / frametime_ms, 2)

    return {
        "ts_ms": int(time.time() * 1000),
        "source": "presentmon",
        "process_name": process_name,
        "fps": fps,
        "frametime_ms": round(frametime_ms, 3),
        "display_latency_ms": (
            round(display_latency_ms, 3) if display_latency_ms is not None else None
        ),
        "cpu_busy_ms": round(cpu_busy_ms, 3) if cpu_busy_ms is not None else None,
        "gpu_busy_ms": round(gpu_busy_ms, 3) if gpu_busy_ms is not None else None,
        "gpu_util_pct": None,
        "ram_used_mb": None,
        "ram_dual_channel_ceiling_mb": dual_channel_ceiling_mb,
        "in_dual_channel_zone": None,
        "temp_c": None,
    }


def _looks_like_presentmon_header(line: str) -> bool:
    lowered = line.lstrip("\ufeff").lower()
    if "," not in lowered:
        return False
    return any(
        token in lowered
        for token in ("application", "frametime", "msbetweenpresents")
    )


class PresentMonCollector:
    """Streams real-time frame telemetry from PresentMon CLI without process injection."""

    name = "presentmon"

    def __init__(
        self,
        binary_path: Path,
        dual_channel_ceiling_mb: float | None = None,
    ) -> None:
        self.binary_path = Path(binary_path)
        self.dual_channel_ceiling_mb = dual_channel_ceiling_mb
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self.last_error: str | None = None

    def is_available(self) -> bool:
        return sys.platform == "win32" and self.binary_path.is_file()

    def _build_commands(self, target_process: str | None) -> list[list[str]]:
        base = [str(self.binary_path), "--output_stdout"]
        target_args = ["--process_name", target_process] if target_process else []

        v2_cmd = [
            *base,
            "--stop_existing_session",
            "--no_console_stats",
            *target_args,
        ]
        minimal_cmd = [*base, *target_args]
        return [v2_cmd, minimal_cmd]

    def _spawn(self, cmd: list[str]) -> subprocess.Popen[str]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )

    def _iter_csv_lines(self, stream: Any) -> Iterator[str]:
        header_found = False
        while not self._stop_event.is_set():
            line = stream.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            if not header_found:
                if _looks_like_presentmon_header(stripped):
                    header_found = True
                    yield line
                continue
            yield line

    def _stream_process(
        self,
        proc: subprocess.Popen[str],
        on_sample: Callable[[dict[str, Any]], None],
    ) -> tuple[bool, str]:
        emitted_any = False
        assert proc.stdout is not None
        reader = csv.DictReader(self._iter_csv_lines(proc.stdout))
        for row in reader:
            if self._stop_event.is_set():
                break
            sample = parse_presentmon_row(row, self.dual_channel_ceiling_mb)
            if sample is None:
                continue
            emitted_any = True
            try:
                on_sample(sample)
            except Exception:
                # Never crash collector thread due to downstream callback failure.
                pass

        stderr_text = ""
        if proc.stderr is not None:
            try:
                stderr_text = proc.stderr.read().strip()
            except Exception:
                stderr_text = ""
        return emitted_any, stderr_text

    def _run(
        self,
        target_process: str | None,
        on_sample: Callable[[dict[str, Any]], None],
    ) -> None:
        commands = self._build_commands(target_process)
        for idx, cmd in enumerate(commands):
            if self._stop_event.is_set():
                return
            try:
                proc = self._spawn(cmd)
            except OSError as exc:
                self.last_error = str(exc)
                return

            with self._lock:
                self._proc = proc

            emitted_any, stderr_text = self._stream_process(proc, on_sample)
            returncode = proc.poll()
            if returncode is None and not self._stop_event.is_set():
                try:
                    returncode = proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    returncode = None

            if self._stop_event.is_set() or emitted_any:
                return

            lowered_err = stderr_text.lower()
            is_flag_error = any(
                hint in lowered_err
                for hint in (
                    "unrecognized",
                    "unknown option",
                    "unknown argument",
                    "invalid option",
                    "invalid argument",
                )
            )
            if is_flag_error and idx + 1 < len(commands):
                continue

            if stderr_text:
                self.last_error = stderr_text
            elif returncode not in (None, 0):
                self.last_error = f"PresentMon exited with code {returncode}"
            return

    def start(
        self,
        target_process: str | None,
        on_sample: Callable[[dict[str, Any]], None],
    ) -> None:
        """Start streaming PresentMon telemetry in a background daemon thread."""
        if not self.is_available():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self.last_error = None
            self._thread = threading.Thread(
                target=self._run,
                args=(target_process, on_sample),
                name="igpu-forge-presentmon",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """Terminate PresentMon subprocess cleanly and join the reader thread."""
        self._stop_event.set()
        with self._lock:
            proc = self._proc
            thread = self._thread
            self._proc = None

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except OSError:
                    pass
            except OSError:
                pass

        if thread is not None and thread.is_alive():
            thread.join(timeout=2.5)
        with self._lock:
            self._thread = None
