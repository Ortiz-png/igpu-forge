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
    raw_profile: dict[str, Any] = field(default_factory=dict)
    game_profile_id: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "game_profile_id": self.game_profile_id,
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
            },
            "system_tuning": {
                "cpu_boost_cap_pct": self.cpu_boost_cap_pct,
                "working_set_budget_mb": self.working_set_budget_mb,
                "flex_mode_aware": self.flex_mode_aware,
                "dual_channel_ceiling_mb": self.dual_channel_ceiling_mb,
            },
            "notes": list(self.notes),
        }
