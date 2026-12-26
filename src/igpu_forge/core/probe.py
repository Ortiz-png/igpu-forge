"""Deteccion y normalizacion del perfil de hardware del equipo."""

from __future__ import annotations

import os
import platform
from typing import Any

from igpu_forge.core.contracts import PlatformAdapter
from igpu_forge.core.models import (
    DimmInfo,
    GpuInfo,
    HardwareProfile,
    MonitorInfo,
    PowerState,
)


def compute_memory_topology(dimms: list[DimmInfo], total_ram_mb: int) -> tuple[bool, str, float | None]:
    """Calcula Flex Mode y techo Dual-Channel a partir de los DIMMs detectados."""
    if not dimms:
        return False, "unknown", None
    if len(dimms) == 1:
        return False, "single-channel", 0.0

    caps = [d.capacity_mb for d in dimms if d.capacity_mb > 0]
    if len(caps) < 2:
        return False, "single-channel", 0.0

    unique_caps = set(caps)
    if len(unique_caps) > 1:
        ceiling = float(min(caps) * 2)
        return True, "flex-mode-asymmetric", ceiling

    ceiling = float(total_ram_mb if total_ram_mb > 0 else sum(caps))
    return False, "dual-channel-symmetric", ceiling


def parse_hardware_probe_dict(payload: dict[str, Any]) -> HardwareProfile:
    """Convierte la salida JSON de probe_hw.ps1 en un HardwareProfile tipado."""
    os_data = payload.get("os") or {}
    cpu_data = payload.get("cpu") or {}
    igpu_data = payload.get("igpu") or {}
    mem_data = payload.get("memory") or {}
    mon_data = payload.get("monitor") or {}
    pwr_data = payload.get("power") or {}

    dimms = [
        DimmInfo(
            device_locator=str(d.get("device_locator") or ""),
            capacity_mb=int(d.get("capacity_mb") or 0),
            speed_mhz=int(d["speed_mhz"]) if d.get("speed_mhz") is not None else None,
            manufacturer=str(d.get("manufacturer") or ""),
            part_number=str(d.get("part_number") or ""),
        )
        for d in (mem_data.get("dimms") or [])
    ]

    total_ram_mb = int(mem_data.get("total_mb") or sum(d.capacity_mb for d in dimms))
    calc_flex, calc_topo, calc_ceiling = compute_memory_topology(dimms, total_ram_mb)

    flex_mode = bool(mem_data.get("flex_mode")) if "flex_mode" in mem_data else calc_flex
    memory_topology = str(mem_data.get("memory_topology") or calc_topo)
    raw_ceiling = mem_data.get("dual_channel_ceiling_mb")
    dual_ceiling = float(raw_ceiling) if raw_ceiling is not None else calc_ceiling

    igpu = GpuInfo(
        name=str(igpu_data.get("name") or "Unknown GPU"),
        vendor=str(igpu_data.get("vendor") or "Unknown"),
        driver_version=str(igpu_data.get("driver_version") or ""),
        vram_mb=int(igpu_data.get("vram_mb") or 0),
        pnp_device_id=str(igpu_data.get("pnp_device_id") or ""),
        width=int(igpu_data.get("width") or mon_data.get("width") or 1920),
        height=int(igpu_data.get("height") or mon_data.get("height") or 1080),
        refresh_hz=int(igpu_data.get("refresh_hz") or mon_data.get("refresh_rate_hz") or 60),
    )

    monitor = MonitorInfo(
        width=int(mon_data.get("width") or igpu.width or 1920),
        height=int(mon_data.get("height") or igpu.height or 1080),
        refresh_rate_hz=int(mon_data.get("refresh_rate_hz") or igpu.refresh_hz or 60),
        vrr_supported=bool(mon_data.get("vrr_supported", False)),
    )

    return HardwareProfile(
        os_name=str(os_data.get("caption") or platform.platform()),
        os_version=str(os_data.get("version") or platform.version()),
        cpu_name=str(cpu_data.get("name") or platform.processor() or "Unknown CPU"),
        cpu_cores=int(cpu_data.get("cores") or os.cpu_count() or 1),
        cpu_logical_processors=int(cpu_data.get("logical_processors") or os.cpu_count() or 1),
        igpu=igpu,
        total_ram_mb=total_ram_mb,
        dimms=dimms,
        flex_mode=flex_mode,
        memory_topology=memory_topology,
        dual_channel_ceiling_mb=dual_ceiling,
        monitor=monitor,
        power=PowerState.from_dict(pwr_data),
        raw=payload,
    )


def fallback_hardware_profile(reason: str = "") -> HardwareProfile:
    """Perfil de respaldo conservador cuando no se puede consultar el hardware nativo."""
    return HardwareProfile(
        os_name=platform.platform(),
        os_version=platform.version(),
        cpu_name=platform.processor() or "Unknown CPU",
        cpu_cores=os.cpu_count() or 2,
        cpu_logical_processors=os.cpu_count() or 2,
        igpu=GpuInfo(name="Unknown Integrated GPU", vendor="Unknown"),
        total_ram_mb=8192,
        dimms=[],
        flex_mode=False,
        memory_topology="unknown",
        dual_channel_ceiling_mb=None,
        monitor=MonitorInfo(width=1920, height=1080, refresh_rate_hz=60),
        power=PowerState(),
        raw={"ok": False, "fallback_reason": reason},
    )


def detect_hardware(platform_adapter: PlatformAdapter) -> HardwareProfile:
    """Ejecuta la deteccion via PlatformAdapter con fallback seguro."""
    try:
        return platform_adapter.probe_hardware()
    except Exception as exc:
        return fallback_hardware_profile(reason=str(exc))
