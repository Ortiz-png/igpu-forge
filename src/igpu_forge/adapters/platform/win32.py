"""Adaptador de plataforma Windows 10/11 via PowerShell 5.1 estandar (sin Ring-0)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from igpu_forge.core.models import HardwareProfile, PowerState
from igpu_forge.core.probe import parse_hardware_probe_dict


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
        return parse_hardware_probe_dict(payload)

    def get_power_state(self) -> PowerState:
        payload = self._run_ps_json("power_ctl.ps1", ["-Action", "get"], timeout=15)
        if not payload.get("ok"):
            return PowerState()
        return PowerState.from_dict(payload)

    def apply_power_tuning(self, cpu_boost_cap_pct: int) -> dict[str, Any]:
        clamped = max(50, min(100, int(cpu_boost_cap_pct)))
        return self._run_ps_json(
            "power_ctl.ps1",
            [
                "-Action",
                "apply",
                "-ProcThrottleMaxAc",
                str(clamped),
                "-ProcThrottleMaxDc",
                str(clamped),
            ],
            timeout=15,
        )

    def restore_power_state(self, state: PowerState) -> dict[str, Any]:
        args = ["-Action", "restore"]
        if state.scheme_guid:
            args.extend(["-SchemeGuid", str(state.scheme_guid)])
        if state.procthrottlemax_ac is not None:
            args.extend(["-ProcThrottleMaxAc", str(int(state.procthrottlemax_ac))])
        if state.procthrottlemax_dc is not None:
            args.extend(["-ProcThrottleMaxDc", str(int(state.procthrottlemax_dc))])
        return self._run_ps_json("power_ctl.ps1", args, timeout=15)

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
