"""Modelos de datos tipados y serializables para igpu-forge."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class DimmInfo:
    device_locator: str = ""
    capacity_mb: int = 0
    speed_mhz: int | None = None
    manufacturer: str = ""
    part_number: str = ""


@dataclass(slots=True)
class GpuInfo:
    name: str = "Unknown GPU"
    vendor: str = "Unknown"
    driver_version: str = ""
    vram_mb: int = 0
    pnp_device_id: str = ""
    width: int = 1920
    height: int = 1080
    refresh_hz: int = 60


@dataclass(slots=True)
class MonitorInfo:
    width: int = 1920
    height: int = 1080
    refresh_rate_hz: int = 60
    vrr_supported: bool = False


@dataclass(slots=True)
class PowerState:
    scheme_guid: str | None = None
    scheme_name: str | None = None
    procthrottlemax_ac: int | None = None
    procthrottlemax_dc: int | None = None
    procthrottlemax1_ac: int | None = None
    procthrottlemax1_dc: int | None = None
    perf_boost_mode_ac: int | None = None
    perf_boost_mode_dc: int | None = None
    proc_freq_max_ac: int | None = None
    proc_freq_max_dc: int | None = None
    proc_freq_max1_ac: int | None = None
    proc_freq_max1_dc: int | None = None
    perf_epp_ac: int | None = None
    perf_epp_dc: int | None = None
    perf_epp1_ac: int | None = None
    perf_epp1_dc: int | None = None
    intel_gfx_power_ac: int | None = None
    intel_gfx_power_dc: int | None = None
    power_overlay_guid: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PowerState":
        if not data:
            return cls()
        return cls(
            scheme_guid=data.get("scheme_guid"),
            scheme_name=data.get("scheme_name"),
            procthrottlemax_ac=data.get("procthrottlemax_ac"),
            procthrottlemax_dc=data.get("procthrottlemax_dc"),
            procthrottlemax1_ac=data.get("procthrottlemax1_ac"),
            procthrottlemax1_dc=data.get("procthrottlemax1_dc"),
            perf_boost_mode_ac=data.get("perf_boost_mode_ac"),
            perf_boost_mode_dc=data.get("perf_boost_mode_dc"),
            proc_freq_max_ac=data.get("proc_freq_max_ac"),
            proc_freq_max_dc=data.get("proc_freq_max_dc"),
            proc_freq_max1_ac=data.get("proc_freq_max1_ac"),
            proc_freq_max1_dc=data.get("proc_freq_max1_dc"),
            perf_epp_ac=data.get("perf_epp_ac"),
            perf_epp_dc=data.get("perf_epp_dc"),
            perf_epp1_ac=data.get("perf_epp1_ac"),
            perf_epp1_dc=data.get("perf_epp1_dc"),
            intel_gfx_power_ac=data.get("intel_gfx_power_ac"),
            intel_gfx_power_dc=data.get("intel_gfx_power_dc"),
            power_overlay_guid=data.get("power_overlay_guid"),
        )


@dataclass(slots=True)
class HardwareProfile:
    os_name: str = ""
    os_version: str = ""
    cpu_name: str = ""
    cpu_cores: int = 0
    cpu_logical_processors: int = 0
    igpu: GpuInfo = field(default_factory=GpuInfo)
    total_ram_mb: int = 0
    dimms: list[DimmInfo] = field(default_factory=list)
    flex_mode: bool = False
    memory_topology: str = "unknown"
    dual_channel_ceiling_mb: float | None = None
    monitor: MonitorInfo = field(default_factory=MonitorInfo)
    power: PowerState = field(default_factory=PowerState)
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("raw", None)
        return data


@dataclass(slots=True)
class ConfigBackupRecord:
    target_path: str
    backup_path: str | None
    existed_before: bool
    original_sha256: str | None
    patched_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConfigBackupRecord":
        return cls(
            target_path=str(data["target_path"]),
            backup_path=data.get("backup_path"),
            existed_before=bool(data.get("existed_before", False)),
            original_sha256=data.get("original_sha256"),
            patched_sha256=data.get("patched_sha256"),
        )


@dataclass(slots=True)
class ResolvedProfile:
    id: str
    name: str
    scale_mode: str
    sharpness: float
    hotkey: str
    vsync: bool
    render_width: int
    render_height: int
    target_width: int
    target_height: int
    fps_cap: int
    cpu_boost_cap_pct: int
    working_set_budget_mb: int
    flex_mode_aware: bool
    dual_channel_ceiling_mb: float | None
    thermal_mode: str = "cool"
    perf_boost_mode: int = 0
    cpu_freq_max_mhz: int = 2300
    cpu_freq_max1_mhz: int = 0
    cpu_boost_cap1_pct: int | None = None
    perf_epp: int | None = None
    perf_epp1: int | None = None
    intel_gfx_power: int = 1
    power_overlay: str | None = None
    target_pkg_watts: float | None = None
    frame_rate_limiter_enabled: bool = True
    raw_profile: dict[str, Any] = field(default_factory=dict)
    game_profile_id: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "game_profile_id": self.game_profile_id,
            "thermal_mode": self.thermal_mode,
            "upscaler": {
                "scale_mode": self.scale_mode,
                "sharpness": self.sharpness,
                "hotkey": self.hotkey,
                "vsync": self.vsync,
            },
            "render": {
                "width": self.render_width,
                "height": self.render_height,
            },
            "target_display": {
                "width": self.target_width,
                "height": self.target_height,
            },
            "frame_pacing": {
                "fps_cap": self.fps_cap,
                "frame_rate_limiter_enabled": self.frame_rate_limiter_enabled,
            },
            "system_tuning": {
                "thermal_mode": self.thermal_mode,
                "cpu_boost_cap_pct": self.cpu_boost_cap_pct,
                "cpu_boost_cap1_pct": self.cpu_boost_cap1_pct,
                "perf_boost_mode": self.perf_boost_mode,
                "cpu_freq_max_mhz": self.cpu_freq_max_mhz,
                "cpu_freq_max1_mhz": self.cpu_freq_max1_mhz,
                "perf_epp": self.perf_epp,
                "perf_epp1": self.perf_epp1,
                "intel_gfx_power": self.intel_gfx_power,
                "power_overlay": self.power_overlay,
                "target_pkg_watts": self.target_pkg_watts,
                "working_set_budget_mb": self.working_set_budget_mb,
                "flex_mode_aware": self.flex_mode_aware,
                "dual_channel_ceiling_mb": self.dual_channel_ceiling_mb,
            },
            "notes": list(self.notes),
        }
