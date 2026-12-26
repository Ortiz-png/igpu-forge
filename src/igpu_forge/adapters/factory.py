"""Fabrica de adaptadores de plataforma, upscaler y telemetria."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from igpu_forge.adapters.platform.linux import LinuxPlatformAdapter
from igpu_forge.adapters.platform.win32 import Win32PlatformAdapter
from igpu_forge.adapters.upscaler.gamescope import GamescopeUpscalerAdapter
from igpu_forge.adapters.upscaler.magpie import MagpieUpscalerAdapter
from igpu_forge.adapters.upscaler.noop import NoopUpscalerAdapter
from igpu_forge.core.contracts import PlatformAdapter, UpscalerAdapter


def get_presentmon_path(repo_root: Path) -> Path:
    return repo_root / "vendor" / "presentmon" / "PresentMon-2.6.1-x64.exe"


def get_magpie_dir(repo_root: Path) -> Path:
    return repo_root / "vendor" / "magpie"


def create_platform_adapter(repo_root: Path) -> PlatformAdapter:
    if sys.platform == "win32":
        return Win32PlatformAdapter(repo_root)
    return LinuxPlatformAdapter(repo_root)


def create_upscaler_adapter(
    repo_root: Path,
    safe_mode: bool = False,
    prefer_magpie: bool = True,
) -> UpscalerAdapter:
    if safe_mode:
        return NoopUpscalerAdapter()

    if sys.platform == "win32" and prefer_magpie:
        magpie = MagpieUpscalerAdapter(get_magpie_dir(repo_root))
        if magpie.is_available():
            return magpie
        return NoopUpscalerAdapter()

    if sys.platform.startswith("linux"):
        gs = GamescopeUpscalerAdapter()
        if gs.is_available():
            return gs

    return NoopUpscalerAdapter()


def create_restore_upscaler_adapter(repo_root: Path, backend_name: str | None = None) -> UpscalerAdapter:
    """Devuelve el adaptador apropiado para operaciones de restore (incluso si el ejecutable se movio)."""
    if backend_name == "magpie" or (backend_name is None and sys.platform == "win32"):
        return MagpieUpscalerAdapter(get_magpie_dir(repo_root))
    if backend_name == "gamescope":
        return GamescopeUpscalerAdapter()
    return NoopUpscalerAdapter()


def create_telemetry_collectors(
    repo_root: Path,
    dual_channel_ceiling_mb: float | None = None,
) -> list[Any]:
    """Instancia colectores de telemetria disponibles (PresentMon + WinPerf, con fallback Noop)."""
    from igpu_forge.adapters.telemetry.noop import NoopTelemetryCollector
    from igpu_forge.adapters.telemetry.presentmon import PresentMonCollector
    from igpu_forge.adapters.telemetry.win_perf import WinPerfCollector

    collectors: list[Any] = []

    pm = PresentMonCollector(
        binary_path=get_presentmon_path(repo_root),
        dual_channel_ceiling_mb=dual_channel_ceiling_mb,
    )
    if pm.is_available():
        collectors.append(pm)

    wp = WinPerfCollector(dual_channel_ceiling_mb=dual_channel_ceiling_mb)
    if wp.is_available():
        collectors.append(wp)

    if not collectors:
        collectors.append(NoopTelemetryCollector())

    return collectors


def get_backend_availability(
    repo_root: Path,
    dual_channel_ceiling_mb: float | None = None,
) -> dict[str, Any]:
    """Reporta la disponibilidad real de cada backend para el comando `status`."""
    platform_adapter = create_platform_adapter(repo_root)
    magpie = MagpieUpscalerAdapter(get_magpie_dir(repo_root))

    presentmon_available = False
    win_perf_available = False
    telemetry_error: str | None = None
    pm_path = get_presentmon_path(repo_root)

    try:
        from igpu_forge.adapters.telemetry.presentmon import PresentMonCollector
        from igpu_forge.adapters.telemetry.win_perf import WinPerfCollector

        presentmon_available = PresentMonCollector(
            binary_path=pm_path,
            dual_channel_ceiling_mb=dual_channel_ceiling_mb,
        ).is_available()
        win_perf_available = WinPerfCollector(
            dual_channel_ceiling_mb=dual_channel_ceiling_mb,
        ).is_available()
    except Exception as exc:
        telemetry_error = str(exc)

    return {
        "platform": {
            "name": platform_adapter.name,
            "supported": platform_adapter.is_supported(),
        },
        "upscaler": {
            "magpie_available": magpie.is_available(),
            "magpie_exe": str(magpie.find_executable()) if magpie.find_executable() else None,
            "fallback": "noop",
        },
        "telemetry": {
            "presentmon_available": presentmon_available,
            "presentmon_exe": str(pm_path) if pm_path.exists() else None,
            "win_perf_available": win_perf_available,
            "error": telemetry_error,
        },
    }
