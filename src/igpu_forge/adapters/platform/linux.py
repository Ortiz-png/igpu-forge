"""Stub limpio de plataforma Linux para futura extension (gamescope/sysfs)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from igpu_forge.core.models import HardwareProfile, PowerState
from igpu_forge.core.probe import fallback_hardware_profile


class LinuxPlatformAdapter:
    name = "linux-stub"

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root

    def is_supported(self) -> bool:
        return sys.platform.startswith("linux")

    def probe_hardware(self) -> HardwareProfile:
        return fallback_hardware_profile(reason="LinuxPlatformAdapter es un stub en el MVP Windows.")

    def get_power_state(self) -> PowerState:
        return PowerState()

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
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "stub": True,
            "requested_pct": cpu_boost_cap_pct,
            "cpu_boost_cap1_pct": cpu_boost_cap1_pct,
            "perf_boost_mode": perf_boost_mode,
            "cpu_freq_max_mhz": cpu_freq_max_mhz,
            "cpu_freq_max1_mhz": cpu_freq_max1_mhz,
            "perf_epp": perf_epp,
            "perf_epp1": perf_epp1,
            "intel_gfx_power": intel_gfx_power,
            "power_overlay": power_overlay,
        }

    def restore_power_state(self, state: PowerState) -> dict[str, Any]:
        return {"ok": True, "stub": True, "state": state.to_dict()}

    def get_top_ram_consumers(self, limit: int = 5) -> list[dict[str, Any]]:
        return []

    def launch_watchdog(self, orchestrator_pid: int, snapshot_path: Path) -> int | None:
        return None

    def bootstrap_tools(self, force: bool = False) -> dict[str, Any]:
        return {"ok": False, "stub": True, "error": "Bootstrap de herramientas Windows no aplica en Linux."}

    def query_window(self, process_name: str | None = None) -> dict[str, Any]:
        return {"ok": False, "stub": True, "error": "query_window no implementado en Linux stub."}

    def resize_window(self, process_name: str | None, width: int, height: int) -> dict[str, Any]:
        return {"ok": False, "stub": True, "error": "resize_window no implementado en Linux stub."}
