"""Telemetry adapter implementations for Windows, Linux (stub), and fallback."""

from .mangohud import MangoHudCollector
from .noop import NoopTelemetryCollector
from .presentmon import PresentMonCollector, parse_presentmon_row
from .win_perf import WinPerfCollector

__all__ = [
    "MangoHudCollector",
    "NoopTelemetryCollector",
    "PresentMonCollector",
    "WinPerfCollector",
    "parse_presentmon_row",
]
