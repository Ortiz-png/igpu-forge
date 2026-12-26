"""Adaptador de plataforma Windows 10/11 via PowerShell 5.1 estandar (sin Ring-0)."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from igpu_forge.core.models import HardwareProfile, PowerState
from igpu_forge.core.probe import parse_hardware_probe_dict

POWER_OVERLAY_GUIDS: dict[str, str] = {
    "efficiency": "961cc777-2547-4f9d-8174-7d86181b8a7a",
    "balanced": "00000000-0000-0000-0000-000000000000",
    "performance": "ded574b5-45a0-4f42-8737-46345c09c238",
}


class _WIN_GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid_str(cls, guid_str: str) -> "_WIN_GUID":
        return cls.from_buffer_copy(uuid.UUID(guid_str).bytes_le)

    def to_uuid_str(self) -> str:
        return str(uuid.UUID(bytes_le=bytes(self)))


def get_windows_power_overlay_guid() -> str | None:
    """Lee el Power Mode Overlay de Windows 11 (Intel IPF/DTT) via powrprof.dll."""
    if sys.platform != "win32":
        return None
    try:
        powr = ctypes.windll.powrprof
        if not hasattr(powr, "PowerGetActualOverlayScheme"):
            return None
        g = _WIN_GUID()
        if powr.PowerGetActualOverlayScheme(ctypes.byref(g)) == 0:
            return g.to_uuid_str()
    except Exception:
        return None
    return None


def set_windows_power_overlay_guid(overlay: str) -> dict[str, Any]:
    """Aplica el Power Mode Overlay de Windows 11 (efficiency/balanced/performance o GUID)."""
    if sys.platform != "win32":
        return {"ok": False, "reason": "not_windows"}
    key = overlay.strip().lower()
    target_guid = POWER_OVERLAY_GUIDS.get(key, overlay.strip())
    try:
        powr = ctypes.windll.powrprof
        if not hasattr(powr, "PowerSetActiveOverlayScheme"):
            return {"ok": False, "reason": "api_unavailable"}
        g = _WIN_GUID.from_uuid_str(target_guid)
        rc = int(powr.PowerSetActiveOverlayScheme(ctypes.byref(g)))
        return {"ok": rc == 0, "rc": rc, "guid": target_guid}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "guid": target_guid}


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class Win32PlatformAdapter:
    name = "win32"

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root.resolve()
        self.scripts_dir = self.repo_root / "scripts" / "win"

    def is_supported(self) -> bool:
        return sys.platform == "win32"

    def _run_ps_json(self, script_name: str, args: list[str] | None = None, timeout: int = 30) -> dict[str, Any]:
        script_path = self.scripts_dir / script_name
        if not script_path.exists():
            raise FileNotFoundError(f"Script PowerShell no encontrado: {script_path}")

        cmd = [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ]
        if args:
            cmd.extend(args)

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=str(self.repo_root),
        )
        stdout = (proc.stdout or "").strip()
        if not stdout:
            return {
                "ok": False,
                "returncode": proc.returncode,
                "error": (proc.stderr or "Sin salida JSON desde PowerShell").strip(),
            }

        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            # Extrae el ultimo objeto JSON si hubo ruido previo
            start = stdout.find("{")
            end = stdout.rfind("}")
            if start != -1 and end > start:
                data = json.loads(stdout[start : end + 1])
            else:
                return {
                    "ok": False,
                    "returncode": proc.returncode,
                    "error": f"Salida no JSON: {stdout[:300]}",
                }
        return data

    def probe_hardware(self) -> HardwareProfile:
        payload = self._run_ps_json("probe_hw.ps1", timeout=25)
        if not payload.get("ok"):
            raise RuntimeError(payload.get("error") or "Fallo en probe_hw.ps1")
        hw = parse_hardware_probe_dict(payload)
        if hw.power.perf_boost_mode_ac is None:
            full_power = self.get_power_state()
            if full_power.scheme_guid or full_power.procthrottlemax_ac is not None:
                hw.power = full_power
        return hw

    def get_power_state(self) -> PowerState:
        payload = self._run_ps_json("power_ctl.ps1", ["-Action", "get"], timeout=15)
        if not payload.get("ok"):
            return PowerState(power_overlay_guid=get_windows_power_overlay_guid())
        state = PowerState.from_dict(payload)
        state.power_overlay_guid = get_windows_power_overlay_guid()
        return state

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
        clamped_cap = max(50, min(100, int(cpu_boost_cap_pct)))
        args = [
            "-Action",
            "apply",
            "-ProcThrottleMaxAc",
            str(clamped_cap),
            "-ProcThrottleMaxDc",
            str(clamped_cap),
        ]
        if cpu_boost_cap1_pct is not None:
            cap1_val = max(50, min(100, int(cpu_boost_cap1_pct)))
            args.extend([
                "-ProcThrottleMax1Ac",
                str(cap1_val),
                "-ProcThrottleMax1Dc",
                str(cap1_val),
            ])
        if perf_boost_mode is not None:
            boost_val = max(0, min(6, int(perf_boost_mode)))
            args.extend([
                "-PerfBoostModeAc",
                str(boost_val),
                "-PerfBoostModeDc",
                str(boost_val),
            ])
        if cpu_freq_max_mhz is not None:
            freq_val = max(0, int(cpu_freq_max_mhz))
            args.extend([
                "-ProcFreqMaxAc",
                str(freq_val),
                "-ProcFreqMaxDc",
                str(freq_val),
            ])
        if cpu_freq_max1_mhz is not None:
            freq1_val = max(0, int(cpu_freq_max1_mhz))
            args.extend([
                "-ProcFreqMax1Ac",
                str(freq1_val),
                "-ProcFreqMax1Dc",
                str(freq1_val),
            ])
        if perf_epp is not None:
            epp_val = max(0, min(100, int(perf_epp)))
            args.extend([
                "-PerfEppAc",
                str(epp_val),
                "-PerfEppDc",
                str(epp_val),
            ])
        if perf_epp1 is not None:
            epp1_val = max(0, min(100, int(perf_epp1)))
            args.extend([
                "-PerfEpp1Ac",
                str(epp1_val),
                "-PerfEpp1Dc",
                str(epp1_val),
            ])
        if intel_gfx_power is not None:
            gfx_val = max(0, min(2, int(intel_gfx_power)))
            args.extend([
                "-IntelGfxPowerAc",
                str(gfx_val),
                "-IntelGfxPowerDc",
                str(gfx_val),
            ])
        res = self._run_ps_json("power_ctl.ps1", args, timeout=15)
        if power_overlay:
            res["power_overlay"] = set_windows_power_overlay_guid(power_overlay)
        return res

    def restore_power_state(self, state: PowerState) -> dict[str, Any]:
        args = ["-Action", "restore"]
        if state.scheme_guid:
            args.extend(["-SchemeGuid", str(state.scheme_guid)])
        if state.procthrottlemax_ac is not None:
            args.extend(["-ProcThrottleMaxAc", str(int(state.procthrottlemax_ac))])
        if state.procthrottlemax_dc is not None:
            args.extend(["-ProcThrottleMaxDc", str(int(state.procthrottlemax_dc))])
        if state.procthrottlemax1_ac is not None:
            args.extend(["-ProcThrottleMax1Ac", str(int(state.procthrottlemax1_ac))])
        if state.procthrottlemax1_dc is not None:
            args.extend(["-ProcThrottleMax1Dc", str(int(state.procthrottlemax1_dc))])
        if state.perf_boost_mode_ac is not None:
            args.extend(["-PerfBoostModeAc", str(int(state.perf_boost_mode_ac))])
        if state.perf_boost_mode_dc is not None:
            args.extend(["-PerfBoostModeDc", str(int(state.perf_boost_mode_dc))])
        if state.proc_freq_max_ac is not None:
            args.extend(["-ProcFreqMaxAc", str(int(state.proc_freq_max_ac))])
        if state.proc_freq_max_dc is not None:
            args.extend(["-ProcFreqMaxDc", str(int(state.proc_freq_max_dc))])
        if state.proc_freq_max1_ac is not None:
            args.extend(["-ProcFreqMax1Ac", str(int(state.proc_freq_max1_ac))])
        if state.proc_freq_max1_dc is not None:
            args.extend(["-ProcFreqMax1Dc", str(int(state.proc_freq_max1_dc))])
        if state.perf_epp_ac is not None:
            args.extend(["-PerfEppAc", str(int(state.perf_epp_ac))])
        if state.perf_epp_dc is not None:
            args.extend(["-PerfEppDc", str(int(state.perf_epp_dc))])
        if state.perf_epp1_ac is not None:
            args.extend(["-PerfEpp1Ac", str(int(state.perf_epp1_ac))])
        if state.perf_epp1_dc is not None:
            args.extend(["-PerfEpp1Dc", str(int(state.perf_epp1_dc))])
        if state.intel_gfx_power_ac is not None:
            args.extend(["-IntelGfxPowerAc", str(int(state.intel_gfx_power_ac))])
        if state.intel_gfx_power_dc is not None:
            args.extend(["-IntelGfxPowerDc", str(int(state.intel_gfx_power_dc))])
        res = self._run_ps_json("power_ctl.ps1", args, timeout=15)
        if state.power_overlay_guid:
            res["power_overlay_restore"] = set_windows_power_overlay_guid(state.power_overlay_guid)
        return res

    def get_memory_usage_mb(self) -> dict[str, float | None]:
        """Consulta rapida (<1 ms) de RAM total y usada via GlobalMemoryStatusEx."""
        if sys.platform != "win32":
            return {"total_mb": None, "used_mb": None, "avail_mb": None}
        try:
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_mb = round(stat.ullTotalPhys / (1024.0 * 1024.0), 1)
                avail_mb = round(stat.ullAvailPhys / (1024.0 * 1024.0), 1)
                used_mb = round(max(0.0, total_mb - avail_mb), 1)
                return {"total_mb": total_mb, "used_mb": used_mb, "avail_mb": avail_mb}
        except Exception:
            pass
        return {"total_mb": None, "used_mb": None, "avail_mb": None}

    def get_top_ram_consumers(self, limit: int = 5) -> list[dict[str, Any]]:
        """Consulta unica rapida de procesos que mas RAM consumen (solo lectura, nunca cierra nada)."""
        if sys.platform != "win32":
            return []
        safe_limit = max(1, min(20, int(limit)))
        ps_cmd = (
            "$items = Get-Process -ErrorAction SilentlyContinue | "
            "Where-Object { $_.Id -gt 4 -and $_.ProcessName -notin @('Idle','System','Memory Compression') } | "
            "Group-Object -Property ProcessName | "
            "ForEach-Object { "
            "  $sum = ($_.Group | Measure-Object -Property WorkingSet64 -Sum).Sum; "
            "  [PSCustomObject]@{ name = $_.Name; ram_mb = [math]::Round($sum / 1MB, 1); instances = $_.Count } "
            "} | Sort-Object -Property ram_mb -Descending | "
            f"Select-Object -First {safe_limit}; "
            "@($items) | ConvertTo-Json -Depth 3 -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                cwd=str(self.repo_root),
            )
            stdout = (proc.stdout or "").strip()
            if not stdout:
                return []
            parsed = json.loads(stdout)
            if isinstance(parsed, dict):
                parsed = [parsed]
            if not isinstance(parsed, list):
                return []
            results: list[dict[str, Any]] = []
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                results.append({
                    "name": str(item.get("name") or "unknown"),
                    "ram_mb": float(item.get("ram_mb") or 0.0),
                    "instances": int(item.get("instances") or 1),
                })
            return results
        except Exception:
            return []

    def launch_watchdog(self, orchestrator_pid: int, snapshot_path: Path) -> int | None:
        script_path = self.scripts_dir / "watchdog_restore.ps1"
        if not script_path.exists():
            return None

        cmd = [
            "powershell",
            "-NoProfile",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
            "-OrchestratorPid",
            str(orchestrator_pid),
            "-SnapshotPath",
            str(snapshot_path.resolve()),
            "-RepoRoot",
            str(self.repo_root),
        ]
        creationflags = 0
        if sys.platform == "win32":
            creationflags = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        proc = subprocess.Popen(
            cmd,
            cwd=str(self.repo_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=(os.name != "nt"),
        )
        return proc.pid

    def bootstrap_tools(self, force: bool = False) -> dict[str, Any]:
        args = ["-RepoRoot", str(self.repo_root)]
        if force:
            args.append("-Force")
        return self._run_ps_json("bootstrap_tools.ps1", args, timeout=300)

    def query_window(self, process_name: str | None = None) -> dict[str, Any]:
        args = ["-Action", "query"]
        if process_name:
            args.extend(["-ProcessName", process_name])
        return self._run_ps_json("window_ctl.ps1", args, timeout=15)

    def resize_window(self, process_name: str | None, width: int, height: int) -> dict[str, Any]:
        args = ["-Action", "resize", "-Width", str(width), "-Height", str(height)]
        if process_name:
            args.extend(["-ProcessName", process_name])
        return self._run_ps_json("window_ctl.ps1", args, timeout=15)
