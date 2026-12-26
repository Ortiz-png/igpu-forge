"""Fakes reutilizables de adaptadores y perfiles de hardware para pruebas unitarias."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from igpu_forge.core.config_patcher import ConfigPatcher
from igpu_forge.core.models import (
    ConfigBackupRecord,
    DimmInfo,
    GpuInfo,
    HardwareProfile,
    MonitorInfo,
    PowerState,
    ResolvedProfile,
)


def make_mid_24gb_flex_hw(refresh_hz: int = 60, vrr: bool = False) -> HardwareProfile:
    return HardwareProfile(
        os_name="Microsoft Windows 11 Pro",
        os_version="10.0.26300",
        cpu_name="12th Gen Intel(R) Core(TM) i7-12650H",
        cpu_cores=10,
        cpu_logical_processors=16,
        igpu=GpuInfo(
            name="Intel(R) UHD Graphics",
            vendor="Intel",
            driver_version="32.0.101.7092",
            vram_mb=2048,
            width=1920,
            height=1080,
            refresh_hz=refresh_hz,
        ),
        total_ram_mb=24576,
        dimms=[
            DimmInfo(device_locator="DIMM0", capacity_mb=16384, speed_mhz=3200),
            DimmInfo(device_locator="DIMM1", capacity_mb=8192, speed_mhz=3200),
        ],
        flex_mode=True,
        memory_topology="flex-mode-asymmetric",
        dual_channel_ceiling_mb=16384.0,
        monitor=MonitorInfo(width=1920, height=1080, refresh_rate_hz=refresh_hz, vrr_supported=vrr),
        power=PowerState(
            scheme_guid="381b4222-f694-41f0-9685-ff5bb260df2e",
            scheme_name="Equilibrado",
            procthrottlemax_ac=99,
            procthrottlemax_dc=99,
            procthrottlemax1_ac=100,
            procthrottlemax1_dc=100,
            perf_boost_mode_ac=3,
            perf_boost_mode_dc=3,
            proc_freq_max_ac=0,
            proc_freq_max_dc=0,
            proc_freq_max1_ac=0,
            proc_freq_max1_dc=0,
            perf_epp_ac=45,
            perf_epp_dc=50,
            perf_epp1_ac=45,
            perf_epp1_dc=50,
            intel_gfx_power_ac=1,
            intel_gfx_power_dc=1,
        ),
    )


def make_entry_8gb_hw() -> HardwareProfile:
    return HardwareProfile(
        os_name="Microsoft Windows 11 Home",
        os_version="10.0.22631",
        cpu_name="Intel(R) Core(TM) i3-1215U",
        cpu_cores=6,
        cpu_logical_processors=8,
        igpu=GpuInfo(name="Intel(R) UHD Graphics", vendor="Intel", vram_mb=1024),
        total_ram_mb=8192,
        dimms=[DimmInfo(device_locator="DIMM0", capacity_mb=8192, speed_mhz=3200)],
        flex_mode=False,
        memory_topology="single-channel",
        dual_channel_ceiling_mb=0.0,
        monitor=MonitorInfo(width=1920, height=1080, refresh_rate_hz=60),
        power=PowerState(
            scheme_guid="381b4222-f694-41f0-9685-ff5bb260df2e",
            scheme_name="Balanced",
            procthrottlemax_ac=100,
            procthrottlemax_dc=100,
            procthrottlemax1_ac=100,
            procthrottlemax1_dc=100,
            perf_boost_mode_ac=3,
            perf_boost_mode_dc=3,
            proc_freq_max_ac=0,
            proc_freq_max_dc=0,
            proc_freq_max1_ac=0,
            proc_freq_max1_dc=0,
            perf_epp_ac=45,
            perf_epp_dc=50,
            perf_epp1_ac=45,
            perf_epp1_dc=50,
            intel_gfx_power_ac=1,
            intel_gfx_power_dc=1,
        ),
    )


def make_high_apu_32gb_hw() -> HardwareProfile:
    return HardwareProfile(
        os_name="Microsoft Windows 11 Pro",
        os_version="10.0.26100",
        cpu_name="AMD Ryzen 7 7840U",
        cpu_cores=8,
        cpu_logical_processors=16,
        igpu=GpuInfo(name="AMD Radeon 780M Graphics", vendor="AMD", vram_mb=4096),
        total_ram_mb=32768,
        dimms=[
            DimmInfo(device_locator="DIMM0", capacity_mb=16384, speed_mhz=5600),
            DimmInfo(device_locator="DIMM1", capacity_mb=16384, speed_mhz=5600),
        ],
        flex_mode=False,
        memory_topology="dual-channel-symmetric",
        dual_channel_ceiling_mb=32768.0,
        monitor=MonitorInfo(width=1920, height=1080, refresh_rate_hz=120, vrr_supported=True),
        power=PowerState(
            scheme_guid="381b4222-f694-41f0-9685-ff5bb260df2e",
            scheme_name="Balanced",
            procthrottlemax_ac=100,
            procthrottlemax_dc=100,
            perf_boost_mode_ac=3,
            perf_boost_mode_dc=3,
            proc_freq_max_ac=0,
            proc_freq_max_dc=0,
            intel_gfx_power_ac=None,
            intel_gfx_power_dc=None,
        ),
    )


class FakePlatformAdapter:
    name = "fake-win32"

    def __init__(self, hw: HardwareProfile | None = None) -> None:
        self.hw = hw or make_mid_24gb_flex_hw()
        self.current_power = PowerState.from_dict(self.hw.power.to_dict())
        self.applied_caps: list[int] = []
        self.applied_tunings: list[dict[str, Any]] = []
        self.restored_states: list[PowerState] = []
        self.watchdog_launches: list[tuple[int, Path]] = []
        self.top_ram_consumers: list[dict[str, Any]] = []

    def is_supported(self) -> bool:
        return True

    def probe_hardware(self) -> HardwareProfile:
        return self.hw

    def get_power_state(self) -> PowerState:
        return PowerState.from_dict(self.current_power.to_dict())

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
        prev = self.get_power_state()
        self.applied_caps.append(cpu_boost_cap_pct)
        self.applied_tunings.append({
            "cpu_boost_cap_pct": cpu_boost_cap_pct,
            "cpu_boost_cap1_pct": cpu_boost_cap1_pct,
            "perf_boost_mode": perf_boost_mode,
            "cpu_freq_max_mhz": cpu_freq_max_mhz,
            "cpu_freq_max1_mhz": cpu_freq_max1_mhz,
            "perf_epp": perf_epp,
            "perf_epp1": perf_epp1,
            "intel_gfx_power": intel_gfx_power,
            "power_overlay": power_overlay,
        })
        self.current_power.procthrottlemax_ac = cpu_boost_cap_pct
        self.current_power.procthrottlemax_dc = cpu_boost_cap_pct
        if cpu_boost_cap1_pct is not None and self.current_power.procthrottlemax1_ac is not None:
            self.current_power.procthrottlemax1_ac = cpu_boost_cap1_pct
            self.current_power.procthrottlemax1_dc = cpu_boost_cap1_pct
        if perf_boost_mode is not None:
            self.current_power.perf_boost_mode_ac = perf_boost_mode
            self.current_power.perf_boost_mode_dc = perf_boost_mode
        if cpu_freq_max_mhz is not None:
            self.current_power.proc_freq_max_ac = cpu_freq_max_mhz
            self.current_power.proc_freq_max_dc = cpu_freq_max_mhz
        if cpu_freq_max1_mhz is not None and self.current_power.proc_freq_max1_ac is not None:
            self.current_power.proc_freq_max1_ac = cpu_freq_max1_mhz
            self.current_power.proc_freq_max1_dc = cpu_freq_max1_mhz
        if perf_epp is not None and self.current_power.perf_epp_ac is not None:
            self.current_power.perf_epp_ac = perf_epp
            self.current_power.perf_epp_dc = perf_epp
        if perf_epp1 is not None and self.current_power.perf_epp1_ac is not None:
            self.current_power.perf_epp1_ac = perf_epp1
            self.current_power.perf_epp1_dc = perf_epp1
        if intel_gfx_power is not None and self.current_power.intel_gfx_power_ac is not None:
            self.current_power.intel_gfx_power_ac = intel_gfx_power
            self.current_power.intel_gfx_power_dc = intel_gfx_power
        if power_overlay is not None:
            self.current_power.power_overlay_guid = power_overlay
        return {"ok": True, "previous": prev.to_dict(), "current": self.current_power.to_dict()}

    def restore_power_state(self, state: PowerState) -> dict[str, Any]:
        self.restored_states.append(state)
        self.current_power = PowerState.from_dict(state.to_dict())
        return {"ok": True, "restored": self.current_power.to_dict()}

    def get_top_ram_consumers(self, limit: int = 5) -> list[dict[str, Any]]:
        return list(self.top_ram_consumers[:limit])

    def launch_watchdog(self, orchestrator_pid: int, snapshot_path: Path) -> int | None:
        self.watchdog_launches.append((orchestrator_pid, snapshot_path))
        return 42424

    def bootstrap_tools(self, force: bool = False) -> dict[str, Any]:
        return {"ok": True, "force": force}

    def query_window(self, process_name: str | None = None) -> dict[str, Any]:
        return {"ok": True, "window": {"process_name": process_name or "Game"}}

    def resize_window(self, process_name: str | None, width: int, height: int) -> dict[str, Any]:
        return {"ok": True, "width": width, "height": height}


class FakeUpscalerAdapter:
    name = "fake-magpie"

    def __init__(
        self,
        config_path: Path | None = None,
        available: bool = True,
        fail_on_start: bool = False,
    ) -> None:
        self.config_path = config_path
        self._available = available
        self.fail_on_start = fail_on_start
        self.started_count = 0
        self.stopped_count = 0
        self.restore_calls: list[list[ConfigBackupRecord] | None] = []

    def is_available(self) -> bool:
        return self._available

    def apply_and_start(self, profile: ResolvedProfile, backup_dir: Path) -> dict[str, Any]:
        if self.fail_on_start:
            raise RuntimeError("Fallo simulado al arrancar upscaler")
        self.started_count += 1
        backups: list[ConfigBackupRecord] = []
        if self.config_path is not None:
            rec = ConfigPatcher.patch_json(
                self.config_path,
                {"scale_mode": profile.scale_mode, "sharpness": profile.sharpness},
                backup_dir,
                merge=True,
            )
            backups.append(rec)
        return {"ok": True, "backend": self.name, "started": True, "backups": backups}

    def stop(self) -> dict[str, Any]:
        self.stopped_count += 1
        return {"ok": True, "backend": self.name, "stopped": True}

    def restore(self, backups: list[ConfigBackupRecord] | None = None) -> dict[str, Any]:
        self.stopped_count += 1
        self.restore_calls.append(backups)
        restored = ConfigPatcher.restore_all(backups) if backups else []
        return {"ok": True, "backend": self.name, "restored_files": restored}


class FakeTelemetryCollector:
    name = "fake-telemetry"

    def __init__(self, samples: list[dict[str, Any]] | None = None) -> None:
        self.samples = samples or []
        self.started = False
        self.stopped = False

    def is_available(self) -> bool:
        return True

    def start(self, target_process: str | None, on_sample: Callable[[dict[str, Any]], None]) -> None:
        self.started = True
        for s in self.samples:
            on_sample(s)

    def stop(self) -> None:
        self.stopped = True
