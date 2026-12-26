"""No-op fallback telemetry collector."""

from __future__ import annotations

from typing import Any, Callable


class NoopTelemetryCollector:
    """Always-available no-op collector used when no platform telemetry backend is active."""

    name = "noop"

    def is_available(self) -> bool:
        return True

    def start(
        self,
        target_process: str | None,
        on_sample: Callable[[dict[str, Any]], None],
    ) -> None:
        _ = (target_process, on_sample)

    def stop(self) -> None:
        return None
