"""Adaptador portable y reversible para Magpie v0.13.0 (compositor externo sin inyeccion)."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from igpu_forge.core.config_patcher import ConfigPatcher
from igpu_forge.core.models import ConfigBackupRecord, ResolvedProfile


def build_magpie_effects(scale_mode: str, sharpness: float) -> list[dict[str, Any]]:
    """Construye la cadena de efectos HLSL verificada para Magpie v0.13.0 (esquema v5)."""
    sharp = round(max(0.0, min(1.0, float(sharpness))), 2)
    mode = scale_mode.strip().lower()
    fit_scale = {"x": 1.0, "y": 1.0}

    if mode == "sgsr":
        edge_sharp = round(max(0.5, min(6.0, sharp * 6.0)), 1)
        return [
            {
                "name": "SGSR",
                "scalingType": 1,
                "scale": fit_scale,
                "parameters": {"EdgeSharpness": edge_sharp, "EdgeThreshold": 8.0},
            },
        ]
    if mode == "fsr1":
        return [
            {"name": "FSR\\FSR_EASU", "scalingType": 1, "scale": fit_scale},
            {"name": "FSR\\FSR_RCAS", "parameters": {"sharpness": sharp}},
        ]
    if mode == "nis":
        return [
            {"name": "NIS\\NIS", "scalingType": 1, "scale": fit_scale, "parameters": {"sharpness": sharp}},
        ]
    if mode == "cas":
        return [
            {"name": "CAS\\CAS_Scaling", "scalingType": 1, "scale": fit_scale, "parameters": {"sharpness": sharp}},
        ]
    if mode == "lanczos":
        return [
            {"name": "Lanczos", "scalingType": 1, "scale": fit_scale},
        ]
    raise ValueError(f"Modo Magpie no soportado: {scale_mode}")


def build_magpie_portable_config(profile: ResolvedProfile) -> dict[str, Any]:
    """Genera configuracion portable aislada en formato v5 para Magpie v0.13.0 (Alt+Shift+A = 3137)."""
    effects = build_magpie_effects(profile.scale_mode, profile.sharpness)
    mode_label = f"igpu-forge ({profile.scale_mode.upper()} sharp={profile.sharpness:.2f})"

    return {
        "language": "",
        "theme": 2,
        "shortcuts": {
            "scale": 3137,  # Alt (0x0400) | Shift (0x0800) | 'A' (0x41) = Alt+Shift+A
            "windowedModeScale": 3153,
            "toolbar": 3140,
            "takeScreenshot": 3155,
        },
        "countdownSeconds": 3,
        "developerMode": False,
        "debugMode": False,
        "benchmarkMode": False,
        "allowScalingMaximized": False,
        "simulateExclusiveFullscreen": False,
        "alwaysRunAsAdmin": False,
        "showNotifyIcon": True,
        "autoCheckForUpdates": False,
        "checkForPreviewUpdates": False,
        "duplicateFrameDetectionMode": 1,
        "disableFP16": False,
        "scalingModes": [
            {
                "name": mode_label,
                "effects": effects,
            },
            {
                "name": "igpu-forge SGSR (Ultra-Frio 1-Pase)",
                "effects": build_magpie_effects("sgsr", profile.sharpness),
            },
            {
                "name": "igpu-forge NIS (Baja Latencia)",
                "effects": build_magpie_effects("nis", profile.sharpness),
            },
            {
                "name": "igpu-forge CAS (900p/Nativo)",
                "effects": build_magpie_effects("cas", profile.sharpness),
            },
        ],
        "profiles": [
            {
                "scalingMode": 0,
                "captureMethod": 0,
                "multiMonitorUsage": 0,
                "fullscreenInitialToolbarState": 2,
                "windowedInitialToolbarState": 2,
                "graphicsCardId": {"idx": -1, "vendorId": 0, "deviceId": 0},
                "frameRateLimiterEnabled": bool(profile.frame_rate_limiter_enabled),
                "maxFrameRate": float(profile.fps_cap),
                "3DGameMode": True,
                "captureTitleBar": False,
                "adjustCursorSpeed": True,
                "disableDirectFlip": False,
                "cursorScaling": 2,
                "customCursorScaling": 1.0,
                "cursorInterpolationMode": 0,
                "autoHideCursorEnabled": False,
                "autoHideCursorDelay": 3.0,
                "croppingEnabled": False,
                "cropping": {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0},
                "outputAlignment": 4,
            }
        ],
        "overlay": {"windows": {}},
    }


class MagpieUpscalerAdapter:
    """Gestiona Magpie portable en vendor/magpie/ con ciclo seguro stop->write->start y rollback."""

    name = "magpie"

    def __init__(self, vendor_magpie_dir: Path) -> None:
        self.vendor_dir = vendor_magpie_dir.resolve()
        self._proc: subprocess.Popen[Any] | None = None

    def find_executable(self) -> Path | None:
        if not self.vendor_dir.exists():
            return None
        direct = self.vendor_dir / "Magpie.exe"
        if direct.exists():
            return direct
        matches = list(self.vendor_dir.rglob("Magpie.exe"))
        return matches[0] if matches else None

    def get_config_path(self) -> Path:
        exe = self.find_executable()
        home = exe.parent if exe else self.vendor_dir
        return home / "config" / "v5" / "config.json"

    def is_available(self) -> bool:
        return sys.platform == "win32" and self.find_executable() is not None

    def _terminate_vendor_magpie_processes(self) -> bool:
        stopped_any = False
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2.0)
                stopped_any = True
            except Exception:
                try:
                    self._proc.kill()
                    stopped_any = True
                except Exception:
                    pass
            finally:
                self._proc = None

        if sys.platform == "win32":
            # Detener unicamente instancias de Magpie.exe ubicadas dentro de vendor/magpie
            vendor_prefix = str(self.vendor_dir).replace("'", "''")
            ps_cmd = (
                "$procs = Get-CimInstance Win32_Process -Filter \"Name='Magpie.exe'\" "
                "-ErrorAction SilentlyContinue; "
                "foreach ($p in $procs) { "
                f"if ($p.ExecutablePath -and $p.ExecutablePath.StartsWith('{vendor_prefix}', [System.StringComparison]::OrdinalIgnoreCase)) {{ "
                "Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue; "
                "Write-Output $p.ProcessId "
                "} }"
            )
            try:
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    timeout=6,
                )
                if (res.stdout or "").strip():
                    stopped_any = True
            except Exception:
                pass
        return stopped_any

    def apply_and_start(self, profile: ResolvedProfile, backup_dir: Path) -> dict[str, Any]:
        exe = self.find_executable()
        if exe is None:
            return {
                "ok": False,
                "backend": self.name,
                "started": False,
                "backups": [],
                "message": "Magpie.exe no encontrado en vendor/magpie/. Ejecuta `igpu-forge.cmd bootstrap`.",
            }

        # 1. Stop previo para evitar que Magpie sobreescriba config.json al cerrar
        self._terminate_vendor_magpie_processes()
        time.sleep(0.15)

        # 2. En Magpie v0.13.0 el modo portable se activa cuando existe config\config.json
        #    junto al ejecutable, y la configuracion v5 se carga desde config\v5\config.json.
        config_path = self.get_config_path()
        portable_trigger_path = exe.parent / "config" / "config.json"
        config_payload = build_magpie_portable_config(profile)
        trigger_backup = ConfigPatcher.patch_json(portable_trigger_path, config_payload, backup_dir, merge=False)
        v5_backup = ConfigPatcher.patch_json(config_path, config_payload, backup_dir, merge=False)

        # 3. Arrancar Magpie portable en segundo plano
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        self._proc = subprocess.Popen(
            [str(exe)],
            cwd=str(exe.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )

        return {
            "ok": True,
            "backend": self.name,
            "started": True,
            "pid": self._proc.pid,
            "executable": str(exe),
            "config_path": str(config_path),
            "scale_mode": profile.scale_mode,
            "sharpness": profile.sharpness,
            "hotkey": profile.hotkey,
            "backups": [trigger_backup, v5_backup],
        }

    def stop(self) -> dict[str, Any]:
        stopped = self._terminate_vendor_magpie_processes()
        return {"ok": True, "backend": self.name, "stopped": stopped}

    def restore(self, backups: list[ConfigBackupRecord] | None = None) -> dict[str, Any]:
        stopped = self._terminate_vendor_magpie_processes()
        time.sleep(0.1)
        restored_files: list[dict[str, Any]] = []
        if backups:
            restored_files = ConfigPatcher.restore_all(backups)
        return {
            "ok": all(item.get("ok", True) for item in restored_files),
            "backend": self.name,
            "stopped": stopped,
            "restored_files": restored_files,
        }
