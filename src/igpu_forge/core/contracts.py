"""Contratos (Protocols) de los adaptadores de igpu-forge."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from igpu_forge.core.models import ConfigBackupRecord, HardwareProfile, PowerState, ResolvedProfile


@runtime_checkable
class PlatformAdapter(Protocol):
    name: str

    def is_supported(self) -> bool: ...

    def probe_hardware(self) -> HardwareProfile: ...

    def get_power_state(self) -> PowerState: ...

    def apply_power_tuning(
        self,
        cpu_boost_cap_pct: int,
        perf_boost_mode: int | None = None,
        cpu_freq_max_mhz: int | None = None,
        intel_gfx_power: int | None = None,
        cpu_boost_cap1_pct: int | None = None,
        cpu_freq_max1_mhz: int | None = None,
        perf_epp: int | None = None,
        perf_epp1: int | None = None,
        power_overlay: str | None = None,
    ) -> dict[str, Any]: ...

    def restore_power_state(self, state: PowerState) -> dict[str, Any]: ...

    def launch_watchdog(self, orchestrator_pid: int, snapshot_path: Path) -> int | None: ...

    def bootstrap_tools(self, force: bool = False) -> dict[str, Any]: ...

    def query_window(self, process_name: str | None = None) -> dict[str, Any]: ...

    def resize_window(self, process_name: str | None, width: int, height: int) -> dict[str, Any]: ...

    def get_top_ram_consumers(self, limit: int = 5) -> list[dict[str, Any]]: ...


@runtime_checkable
class UpscalerAdapter(Protocol):
    name: str

    def is_available(self) -> bool: ...

    def apply_and_start(
        self,
        profile: ResolvedProfile,
        backup_dir: Path,
    ) -> dict[str, Any]: ...

    def stop(self) -> dict[str, Any]: ...

    def restore(self, backups: list[ConfigBackupRecord] | None = None) -> dict[str, Any]: ...


@runtime_checkable
class TelemetryCollector(Protocol):
    name: str

    def is_available(self) -> bool: ...

    def start(
        self,
        target_process: str | None,
        on_sample: Callable[[dict[str, Any]], None],
    ) -> None: ...

    def stop(self) -> None: ...
