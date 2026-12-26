"""Non-invasive Win32 background hardware agent (EcoQoS + priority + working-set trim).

Uses pure Win32 APIs via ``ctypes`` (zero external dependencies, zero spawned
subprocesses, anticheat-safe access masks, and 100% reversible state tracking).
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
import sys
import time
from typing import Any, Callable


# ---------------------------------------------------------------------------
# Strict allowlist & absolute denylist
# ---------------------------------------------------------------------------

SAFE_BACKGROUND_TARGETS: frozenset[str] = frozenset(
    {
        "brave.exe",
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "opera.exe",
        "vivaldi.exe",
        "discord.exe",
        "whatsapp.exe",
        "telegram.exe",
        "slack.exe",
        "teams.exe",
        "ms-teams.exe",
        "spotify.exe",
        "code.exe",
        "antigravity ide.exe",
        "steamwebhelper.exe",
        "epicwebhelper.exe",
        "msedgewebview2.exe",
        "onedrive.exe",
        "searchhost.exe",
        "searchindexer.exe",
        "docker desktop.exe",
        "com.docker.backend.exe",
    }
)

NEVER_TOUCH_PROCESSES: frozenset[str] = frozenset(
    {
        # Core Windows / audio / graphics composition
        "system",
        "idle",
        "system idle process",
        "csrss.exe",
        "dwm.exe",
        "wininit.exe",
        "winlogon.exe",
        "services.exe",
        "lsass.exe",
        "smss.exe",
        "svchost.exe",
        "explorer.exe",
        "audiodg.exe",
        "fontdrvhost.exe",
        # Own tooling & runtimes
        "magpie.exe",
        "python.exe",
        "pythonw.exe",
        # Anti-cheat services & primary game launchers
        "vgc.exe",
        "vgtray.exe",
        "beservice.exe",
        "steam.exe",
    }
)

NEVER_TOUCH_PREFIXES: tuple[str, ...] = (
    "presentmon",
    "easyanticheat",
    "bedaisy",
    "faceit",
    "ricochet",
    "pncrt",
)


# ---------------------------------------------------------------------------
# Win32 constants & ctypes structures
# ---------------------------------------------------------------------------

TH32CS_SNAPPROCESS = 0x00000002
MAX_PATH = 260

PROCESS_SET_QUOTA = 0x0100
PROCESS_SET_INFORMATION = 0x0200
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

IDLE_PRIORITY_CLASS = 0x00000040
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
NORMAL_PRIORITY_CLASS = 0x00000020
ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
HIGH_PRIORITY_CLASS = 0x00000080
REALTIME_PRIORITY_CLASS = 0x00000100

STILL_ACTIVE = 259

PROCESS_INFORMATION_CLASS_POWER_THROTTLING = 4
PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1

ERROR_INVALID_PARAMETER = 87

_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_BYTES_PER_MIB = 1024.0 * 1024.0


def _normalize_process_name(name: str) -> str:
    """Return lowercase executable basename for consistent matching."""
    cleaned = name.strip().replace("/", "\\")
    if "\\" in cleaned:
        cleaned = cleaned.rsplit("\\", 1)[-1]
    return cleaned.lower()


def is_eligible_background_process(
    pid: int,
    name: str,
    exclude_pids: set[int],
    exclude_names: set[str],
    foreground_pid: int | None = None,
) -> bool:
    """Pure safety filter determining whether a process may be Eco-throttled.

    Defense-in-depth policy:
    1. Rejects invalid/system PIDs, current PID, parent PID, foreground PID, and
       explicitly excluded PIDs.
    2. Rejects any process matching ``NEVER_TOUCH_PROCESSES``,
       ``NEVER_TOUCH_PREFIXES``, or ``exclude_names``.
    3. Allows ONLY processes explicitly listed in ``SAFE_BACKGROUND_TARGETS``.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 4:
        return False

    if pid == os.getpid() or pid == os.getppid():
        return False

    if foreground_pid is not None and pid == foreground_pid:
        return False

    if exclude_pids and pid in exclude_pids:
        return False

    norm_name = _normalize_process_name(name)
    if not norm_name:
        return False

    if norm_name in NEVER_TOUCH_PROCESSES:
        return False

    if any(norm_name.startswith(prefix) for prefix in NEVER_TOUCH_PREFIXES):
        return False

    if exclude_names:
        norm_excludes = {_normalize_process_name(item) for item in exclude_names if item}
        if norm_name in norm_excludes:
            return False

    return norm_name in SAFE_BACKGROUND_TARGETS


if sys.platform == "win32":
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * MAX_PATH),
        ]

    class PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
        _fields_ = [
            ("Version", wintypes.DWORD),
            ("ControlMask", wintypes.DWORD),
            ("StateMask", wintypes.DWORD),
        ]

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]


class _Win32Api:
    """Lazy, strongly-typed Win32 ctypes bindings (loaded only on Windows)."""

    def __init__(self) -> None:
        self._kernel32: Any | None = None
        self._user32: Any | None = None
        self._psapi: Any | None = None
        self._loaded = False

    def ensure_loaded(self) -> bool:
        if sys.platform != "win32":
            return False
        if self._loaded:
            return True

        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)

        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

        kernel32.Process32FirstW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESSENTRY32W),
        ]
        kernel32.Process32FirstW.restype = wintypes.BOOL

        kernel32.Process32NextW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESSENTRY32W),
        ]
        kernel32.Process32NextW.restype = wintypes.BOOL

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE

        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
        kernel32.GetPriorityClass.restype = wintypes.DWORD

        kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetPriorityClass.restype = wintypes.BOOL

        kernel32.SetProcessInformation.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetProcessInformation.restype = wintypes.BOOL

        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL

        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL

        self._kernel32 = kernel32
        self._user32 = user32
        self._psapi = psapi
        self._loaded = True
        return True

    @property
    def kernel32(self) -> Any:
        self.ensure_loaded()
        return self._kernel32

    @property
    def user32(self) -> Any:
        self.ensure_loaded()
        return self._user32

    @property
    def psapi(self) -> Any:
        self.ensure_loaded()
        return self._psapi


_WIN32 = _Win32Api()


@dataclass(slots=True)
class _TrackedProcess:
    pid: int
    name: str
    original_priority: int
    priority_changed: bool
    eco_enabled: bool
    creation_time: int | None


class BackgroundHardwareAgent:
    """Safely shifts non-game background apps to EcoQoS + BelowNormal and trims RAM.

    Every priority/EcoQoS change is tracked per PID (with creation-time identity
    verification to prevent PID-reuse collisions) and reverted by :meth:`restore`.
    """

    def __init__(
        self,
        cooldown_seconds: float = 45.0,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._clock: Callable[[], float] = clock or time.monotonic
        self._tracked: dict[int, _TrackedProcess] = {}
        self._last_reclaim_ts: float | None = None

    @staticmethod
    def is_supported() -> bool:
        """Return True when running on Windows where Win32 APIs are available."""
        return sys.platform == "win32"

    # ------------------------------------------------------------------
    # Zero-subprocess Win32 inspection helpers
    # ------------------------------------------------------------------

    def _get_foreground_pid(self) -> int | None:
        if not self.is_supported():
            return None
        from ctypes import wintypes

        hwnd = _WIN32.user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD(0)
        _WIN32.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) if pid.value else None

    def _enumerate_processes(self) -> list[tuple[int, str]]:
        """Enumerate running ``(pid, exe_name)`` pairs via Toolhelp32 (<2 ms)."""
        if not self.is_supported():
            return []

        snap = _WIN32.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE_VALUE:
            return []

        results: list[tuple[int, str]] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = _WIN32.kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                results.append((int(entry.th32ProcessID), str(entry.szExeFile)))
                ok = _WIN32.kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            _WIN32.kernel32.CloseHandle(snap)
        return results

    def _open_process(self, pid: int, access_masks: tuple[int, ...]) -> tuple[int | None, int]:
        """Try opening a process handle with progressively narrower safe masks."""
        last_err = 0
        for mask in access_masks:
            ctypes.set_last_error(0)
            handle = _WIN32.kernel32.OpenProcess(mask, False, int(pid))
            if handle:
                return int(handle), mask
            last_err = ctypes.get_last_error()
            if last_err == ERROR_INVALID_PARAMETER:
                return None, 0
        return None, last_err

    @staticmethod
    def _get_creation_time(handle: int) -> int | None:
        creation = FILETIME()
        exit_ft = FILETIME()
        kernel_ft = FILETIME()
        user_ft = FILETIME()
        ok = _WIN32.kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_ft),
            ctypes.byref(kernel_ft),
            ctypes.byref(user_ft),
        )
        if not ok:
            return None
        return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)

    @staticmethod
    def _is_process_alive(handle: int) -> bool:
        from ctypes import wintypes

        code = wintypes.DWORD(0)
        ok = _WIN32.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        if not ok:
            return False
        return int(code.value) == STILL_ACTIVE

    @staticmethod
    def _get_working_set_bytes(handle: int) -> int | None:
        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        ok = _WIN32.psapi.GetProcessMemoryInfo(
            handle,
            ctypes.byref(counters),
            counters.cb,
        )
        if not ok:
            return None
        return int(counters.WorkingSetSize)

    @staticmethod
    def _set_eco_qos(handle: int, enable: bool) -> bool:
        state = PROCESS_POWER_THROTTLING_STATE(
            Version=PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            ControlMask=PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
            StateMask=PROCESS_POWER_THROTTLING_EXECUTION_SPEED if enable else 0,
        )
        ctypes.set_last_error(0)
        return bool(
            _WIN32.kernel32.SetProcessInformation(
                handle,
                PROCESS_INFORMATION_CLASS_POWER_THROTTLING,
                ctypes.byref(state),
                ctypes.sizeof(state),
            )
        )

    @staticmethod
    def _trim_handle_working_set(handle: int) -> tuple[bool, float]:
        before_bytes = BackgroundHardwareAgent._get_working_set_bytes(handle)
        ctypes.set_last_error(0)
        trimmed = bool(_WIN32.psapi.EmptyWorkingSet(handle))
        if not trimmed:
            return False, 0.0
        after_bytes = BackgroundHardwareAgent._get_working_set_bytes(handle)
        if before_bytes is None or after_bytes is None:
            return True, 0.0
        reclaimed = max(0, before_bytes - after_bytes)
        return True, reclaimed / _BYTES_PER_MIB

    def _get_process_priority(self, pid: int) -> int | None:
        """Query the current Win32 priority class for ``pid`` (None if inaccessible)."""
        if not self.is_supported():
            return None
        handle, _ = self._open_process(pid, (PROCESS_QUERY_LIMITED_INFORMATION,))
        if not handle:
            return None
        try:
            prio = int(_WIN32.kernel32.GetPriorityClass(handle))
            return prio if prio != 0 else None
        finally:
            _WIN32.kernel32.CloseHandle(handle)

    # ------------------------------------------------------------------
    # Per-PID primitive operations (also used by live unit tests)
    # ------------------------------------------------------------------

    def _apply_eco_to_pid(
        self,
        pid: int,
        name: str = "",
        *,
        trim_ram: bool = True,
    ) -> dict[str, Any]:
        """Apply BelowNormal priority, EcoQoS, and optional working-set trim to ``pid``."""
        if not self.is_supported():
            return {
                "ok": False,
                "pid": pid,
                "throttled": False,
                "priority_changed": False,
                "eco_applied": False,
                "trimmed": False,
                "reclaimed_mb": 0.0,
                "error": "unsupported platform",
            }

        access_masks = (
            (
                PROCESS_SET_INFORMATION | PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA,
                PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA,
                PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION,
            )
            if trim_ram
            else (
                PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION,
                PROCESS_SET_INFORMATION | PROCESS_QUERY_INFORMATION,
            )
        )

        handle, granted_mask = self._open_process(pid, access_masks)
        if not handle:
            return {
                "ok": False,
                "pid": pid,
                "throttled": False,
                "priority_changed": False,
                "eco_applied": False,
                "trimmed": False,
                "reclaimed_mb": 0.0,
                "error": f"OpenProcess failed for pid={pid} (winerr={granted_mask})",
            }

        try:
            if not self._is_process_alive(handle):
                return {
                    "ok": False,
                    "pid": pid,
                    "throttled": False,
                    "priority_changed": False,
                    "eco_applied": False,
                    "trimmed": False,
                    "reclaimed_mb": 0.0,
                    "error": f"Process exited before apply (pid={pid})",
                }

            creation_time = self._get_creation_time(handle)
            existing = self._tracked.get(pid)
            if existing is not None and existing.creation_time == creation_time:
                original_priority = existing.original_priority
            else:
                original_priority = int(_WIN32.kernel32.GetPriorityClass(handle))
                if original_priority == 0:
                    err = ctypes.get_last_error()
                    return {
                        "ok": False,
                        "pid": pid,
                        "throttled": False,
                        "priority_changed": False,
                        "eco_applied": False,
                        "trimmed": False,
                        "reclaimed_mb": 0.0,
                        "error": f"GetPriorityClass failed for pid={pid} (winerr={err})",
                    }

            # Never touch realtime processes.
            if original_priority == REALTIME_PRIORITY_CLASS:
                return {
                    "ok": False,
                    "pid": pid,
                    "throttled": False,
                    "priority_changed": False,
                    "eco_applied": False,
                    "trimmed": False,
                    "reclaimed_mb": 0.0,
                    "error": f"Refused realtime priority process pid={pid}",
                }

            current_priority = int(_WIN32.kernel32.GetPriorityClass(handle))
            priority_changed = existing.priority_changed if (existing and existing.creation_time == creation_time) else False
            if current_priority not in (IDLE_PRIORITY_CLASS, BELOW_NORMAL_PRIORITY_CLASS):
                if _WIN32.kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS):
                    priority_changed = True

            eco_applied = self._set_eco_qos(handle, enable=True)

            trimmed = False
            reclaimed_mb = 0.0
            if trim_ram and (granted_mask & PROCESS_SET_QUOTA):
                trimmed, reclaimed_mb = self._trim_handle_working_set(handle)

            throttled = priority_changed or eco_applied
            if throttled:
                self._tracked[pid] = _TrackedProcess(
                    pid=pid,
                    name=_normalize_process_name(name) if name else (existing.name if existing else ""),
                    original_priority=original_priority,
                    priority_changed=priority_changed,
                    eco_enabled=eco_applied or (existing.eco_enabled if existing else False),
                    creation_time=creation_time,
                )

            return {
                "ok": throttled or trimmed,
                "pid": pid,
                "throttled": throttled,
                "priority_changed": priority_changed,
                "eco_applied": eco_applied,
                "trimmed": trimmed,
                "reclaimed_mb": round(reclaimed_mb, 3),
                "error": None,
            }
        finally:
            _WIN32.kernel32.CloseHandle(handle)

    def _trim_pid(self, pid: int) -> tuple[bool, float, str | None]:
        """Trim working set of ``pid`` without altering priority/EcoQoS."""
        if not self.is_supported():
            return False, 0.0, "unsupported platform"

        handle, granted_or_err = self._open_process(
            pid,
            (
                PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA,
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA,
            ),
        )
        if not handle:
            return False, 0.0, f"OpenProcess failed for pid={pid} (winerr={granted_or_err})"

        try:
            if not self._is_process_alive(handle):
                return False, 0.0, None
            trimmed, reclaimed_mb = self._trim_handle_working_set(handle)
            return trimmed, reclaimed_mb, None
        finally:
            _WIN32.kernel32.CloseHandle(handle)

    def _restore_pid(self, pid: int) -> dict[str, Any]:
        """Restore original priority and disable EcoQoS for a tracked ``pid``."""
        record = self._tracked.pop(pid, None)
        if record is None:
            return {"status": "not_tracked", "pid": pid, "error": None}

        if not self.is_supported():
            return {"status": "error", "pid": pid, "error": "unsupported platform"}

        handle, err = self._open_process(
            pid,
            (
                PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION,
                PROCESS_SET_INFORMATION | PROCESS_QUERY_INFORMATION,
            ),
        )
        if not handle:
            if err in (0, ERROR_INVALID_PARAMETER):
                return {"status": "exited", "pid": pid, "error": None}
            return {
                "status": "error",
                "pid": pid,
                "error": f"OpenProcess failed on restore for pid={pid} (winerr={err})",
            }

        try:
            if not self._is_process_alive(handle):
                return {"status": "exited", "pid": pid, "error": None}

            current_creation = self._get_creation_time(handle)
            if (
                record.creation_time is not None
                and current_creation is not None
                and current_creation != record.creation_time
            ):
                # PID was recycled by the OS for a different process.
                return {"status": "exited", "pid": pid, "error": None}

            errors: list[str] = []
            if record.eco_enabled:
                if not self._set_eco_qos(handle, enable=False):
                    winerr = ctypes.get_last_error()
                    errors.append(
                        f"SetProcessInformation(EcoQoS off) failed for pid={pid} (winerr={winerr})"
                    )

            if record.priority_changed and record.original_priority:
                ctypes.set_last_error(0)
                if not _WIN32.kernel32.SetPriorityClass(handle, record.original_priority):
                    winerr = ctypes.get_last_error()
                    errors.append(
                        f"SetPriorityClass restore failed for pid={pid} (winerr={winerr})"
                    )

            if errors:
                return {"status": "error", "pid": pid, "error": "; ".join(errors)}
            return {"status": "restored", "pid": pid, "error": None}
        finally:
            _WIN32.kernel32.CloseHandle(handle)

    # ------------------------------------------------------------------
    # Public contract
    # ------------------------------------------------------------------

    def apply_background_eco(
        self,
        exclude_pids: set[int] | None = None,
        exclude_names: set[str] | None = None,
        trim_ram: bool = True,
    ) -> dict[str, Any]:
        """Throttle eligible non-game background processes and optionally trim RAM."""
        if not self.is_supported():
            return {
                "ok": False,
                "throttled_count": 0,
                "reclaimed_mb": 0.0,
                "processes": [],
                "errors": ["unsupported platform"],
            }

        ex_pids = set(exclude_pids) if exclude_pids else set()
        ex_names = set(exclude_names) if exclude_names else set()
        foreground_pid = self._get_foreground_pid()

        throttled_count = 0
        total_reclaimed_mb = 0.0
        affected_names: set[str] = set()
        errors: list[str] = []

        for pid, exe_name in self._enumerate_processes():
            if not is_eligible_background_process(
                pid=pid,
                name=exe_name,
                exclude_pids=ex_pids,
                exclude_names=ex_names,
                foreground_pid=foreground_pid,
            ):
                continue

            outcome = self._apply_eco_to_pid(pid, name=exe_name, trim_ram=trim_ram)
            if outcome["throttled"]:
                throttled_count += 1
                affected_names.add(_normalize_process_name(exe_name))
            total_reclaimed_mb += float(outcome["reclaimed_mb"])
            if not outcome["ok"] and outcome["error"]:
                # Access denied on protected/elevated helper subprocesses is common;
                # keep a compact diagnostic without failing the overall pass.
                errors.append(str(outcome["error"]))

        return {
            "ok": True,
            "throttled_count": throttled_count,
            "reclaimed_mb": round(total_reclaimed_mb, 2),
            "processes": sorted(affected_names),
            "errors": errors,
        }

    def reclaim_background_ram(
        self,
        exclude_pids: set[int] | None = None,
        exclude_names: set[str] | None = None,
    ) -> dict[str, Any]:
        """Trim working sets of safe background processes while respecting cooldown."""
        if not self.is_supported():
            return {
                "ok": False,
                "skipped": True,
                "trimmed_count": 0,
                "reclaimed_mb": 0.0,
            }

        now = float(self._clock())
        if (
            self._last_reclaim_ts is not None
            and (now - self._last_reclaim_ts) < self.cooldown_seconds
        ):
            return {
                "ok": True,
                "skipped": True,
                "trimmed_count": 0,
                "reclaimed_mb": 0.0,
            }

        ex_pids = set(exclude_pids) if exclude_pids else set()
        ex_names = set(exclude_names) if exclude_names else set()
        foreground_pid = self._get_foreground_pid()

        trimmed_count = 0
        total_reclaimed_mb = 0.0

        for pid, exe_name in self._enumerate_processes():
            if not is_eligible_background_process(
                pid=pid,
                name=exe_name,
                exclude_pids=ex_pids,
                exclude_names=ex_names,
                foreground_pid=foreground_pid,
            ):
                continue

            trimmed, reclaimed_mb, _ = self._trim_pid(pid)
            if trimmed:
                trimmed_count += 1
                total_reclaimed_mb += reclaimed_mb

        self._last_reclaim_ts = now
        return {
            "ok": True,
            "skipped": False,
            "trimmed_count": trimmed_count,
            "reclaimed_mb": round(total_reclaimed_mb, 2),
        }

    def restore(self) -> dict[str, Any]:
        """Idempotently restore priority class and disable EcoQoS for tracked PIDs."""
        if not self.is_supported():
            self._tracked.clear()
            return {
                "ok": False,
                "restored_count": 0,
                "exited_count": 0,
                "errors": ["unsupported platform"],
            }

        restored_count = 0
        exited_count = 0
        errors: list[str] = []

        for pid in list(self._tracked.keys()):
            result = self._restore_pid(pid)
            status = result["status"]
            if status == "restored":
                restored_count += 1
            elif status == "exited":
                exited_count += 1
            elif status == "error" and result["error"]:
                errors.append(str(result["error"]))

        return {
            "ok": len(errors) == 0,
            "restored_count": restored_count,
            "exited_count": exited_count,
            "errors": errors,
        }
