"""Zero-fork native Windows PDH (GPU/CPU/EMI RAPL/VRAM), memory, Magpie, IGCL, and ACPI collector."""

from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

from .intel_igcl import IntelIgclProbe


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_PDH_ERROR_SUCCESS = 0x00000000
_PDH_CSTATUS_VALID_DATA = 0x00000000
_PDH_CSTATUS_NEW_DATA = 0x00000001
_PDH_MORE_DATA = 0x800007D2

_PDH_FMT_DOUBLE = 0x00000200
_PDH_FMT_NOCAP100 = 0x00008000

_GPU_3D_COUNTER = r"\GPU Engine(*engtype_3D)\Utilization Percentage"
_GPU_SHARED_MEM_COUNTER = r"\GPU Adapter Memory(*)\Shared Usage"
_ENERGY_POWER_COUNTER = r"\Energy Meter(*)\Power"
_CPU_UTIL_COUNTER = r"\Processor Information(_Total)\% Processor Utility"
_CPU_UTIL_FALLBACK_COUNTER = r"\Processor(_Total)\% Processor Time"
_CPU_FREQ_COUNTER = r"\Processor Information(_Total)\% of Maximum Frequency"
_THERMAL_HP_COUNTER = r"\Thermal Zone Information(*)\High Precision Temperature"
_THERMAL_STD_COUNTER = r"\Thermal Zone Information(*)\Temperature"

_MAGPIE_CLASS_PREFIX = "Window_Magpie_"


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _FileTime(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _ProcessMemoryCounters(ctypes.Structure):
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


class _PdhFmtCounterValueUnion(ctypes.Union):
    _fields_ = [
        ("longValue", ctypes.c_long),
        ("doubleValue", ctypes.c_double),
        ("largeValue", ctypes.c_int64),
        ("AnsiStringValue", ctypes.c_char_p),
        ("WideStringValue", ctypes.c_wchar_p),
    ]


class _PdhFmtCounterValue(ctypes.Structure):
    _fields_ = [
        ("CStatus", wintypes.DWORD),
        ("u", _PdhFmtCounterValueUnion),
    ]


class _PdhFmtCounterValueItemW(ctypes.Structure):
    _fields_ = [
        ("szName", ctypes.c_wchar_p),
        ("FmtValue", _PdhFmtCounterValue),
    ]


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _filetime_to_seconds(ft: _FileTime) -> float:
    ticks_100ns = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
    return ticks_100ns * 1e-7


def _raw_acpi_to_celsius(raw: float, high_precision: bool) -> float | None:
    if not math.isfinite(raw):
        return None
    if high_precision and raw > 2000.0:
        celsius = (raw / 10.0) - 273.15
    elif raw > 200.0:
        celsius = raw - 273.15
    elif 0.0 < raw < 150.0:
        celsius = raw
    else:
        return None
    if -10.0 <= celsius <= 140.0:
        return round(celsius, 2)
    return None


def read_memory_status_mb() -> tuple[float | None, float | None]:
    """Return `(ram_used_mb, ram_total_mb)` via Win32 `GlobalMemoryStatusEx`."""
    if sys.platform != "win32":
        return None, None
    try:
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        if not ok:
            return None, None
        total_mb = status.ullTotalPhys / (1024.0 * 1024.0)
        avail_mb = status.ullAvailPhys / (1024.0 * 1024.0)
        used_mb = max(0.0, total_mb - avail_mb)
        return round(used_mb, 2), round(total_mb, 2)
    except Exception:
        return None, None


def read_foreground_process_name() -> str | None:
    """Return executable name of the current foreground window using Win32 ctypes."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None

        handle = kernel32.OpenProcess(
            _PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            pid.value,
        )
        if not handle:
            return None
        try:
            buf_len = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(buf_len.value)
            ok = kernel32.QueryFullProcessImageNameW(
                handle,
                0,
                buf,
                ctypes.byref(buf_len),
            )
            if not ok or not buf.value:
                return None
            return Path(buf.value).name
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def detect_magpie_scaling() -> bool:
    """Return True if a visible Magpie fullscreen overlay window (`Window_Magpie_*`) is active."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        enum_proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        user32.EnumWindows.argtypes = [enum_proc_t, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetClassNameW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int

        found = False
        class_buf = ctypes.create_unicode_buffer(128)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            nonlocal found
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetClassNameW(hwnd, class_buf, 128)
            if length > 0 and class_buf.value.startswith(_MAGPIE_CLASS_PREFIX):
                found = True
                return False
            return True

        cb = enum_proc_t(_enum_cb)
        user32.EnumWindows(cb, 0)
        return found
    except Exception:
        return False


def _parse_energy_power_items(
    items: list[tuple[str, float]],
) -> tuple[float | None, float | None, float | None]:
    """Parse Windows 11 EMI RAPL `\\Energy Meter(*)\\Power` milliwatt samples into watts."""
    pkg_mw: list[float] = []
    pp0_mw: list[float] = []
    pp1_mw: list[float] = []

    for name, raw_val in items:
        upper = name.upper()
        clamped_mw = max(0.0, raw_val)
        if "PKG" in upper:
            pkg_mw.append(clamped_mw)
        elif "PP0" in upper:
            pp0_mw.append(clamped_mw)
        elif "PP1" in upper:
            pp1_mw.append(clamped_mw)

    pkg_watts = round(sum(pkg_mw) / 1000.0, 2) if pkg_mw else None
    cpu_watts = round(sum(pp0_mw) / 1000.0, 2) if pp0_mw else None
    igpu_watts = round(sum(pp1_mw) / 1000.0, 2) if pp1_mw else None
    return pkg_watts, cpu_watts, igpu_watts


def read_self_memory_mb() -> float | None:
    """Return working-set RAM (MB) of the current Python/igpu-forge process via psapi.dll."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel32.GetCurrentProcess()

        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ProcessMemoryCounters),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        if not ok:
            return None
        return round(counters.WorkingSetSize / (1024.0 * 1024.0), 2)
    except Exception:
        return None


def read_self_process_cpu_seconds() -> float | None:
    """Return cumulative kernel+user CPU seconds for the current process via kernel32.dll."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel32.GetCurrentProcess()

        creation = _FileTime()
        exit_time = _FileTime()
        kernel_time = _FileTime()
        user_time = _FileTime()

        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_FileTime),
            ctypes.POINTER(_FileTime),
            ctypes.POINTER(_FileTime),
            ctypes.POINTER(_FileTime),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        ok = kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        )
        if not ok:
            return None
        return _filetime_to_seconds(kernel_time) + _filetime_to_seconds(user_time)
    except Exception:
        return None


class _SelfOverheadTracker:
    """Tracks current process WorkingSet RAM (MB) and CPU % without spawning subprocesses."""

    def __init__(self) -> None:
        self._cpu_count = max(1, os.cpu_count() or 1)
        self._prev_cpu_s = read_self_process_cpu_seconds()
        self._prev_mono = time.monotonic()

    def sample(self) -> tuple[float | None, float | None]:
        ram_mb = read_self_memory_mb()
        now_mono = time.monotonic()
        now_cpu_s = read_self_process_cpu_seconds()

        cpu_pct: float | None = None
        if now_cpu_s is not None and self._prev_cpu_s is not None:
            delta_wall = now_mono - self._prev_mono
            delta_cpu = max(0.0, now_cpu_s - self._prev_cpu_s)
            if delta_wall > 0.005:
                pct = (delta_cpu / (delta_wall * self._cpu_count)) * 100.0
                cpu_pct = round(max(0.0, min(100.0, pct)), 3)
            else:
                cpu_pct = 0.0

        self._prev_cpu_s = now_cpu_s
        self._prev_mono = now_mono
        return ram_mb, cpu_pct


class _PdhSession:
    """Native Win32 PDH query session using locale-independent `PdhAddEnglishCounterW`."""

    def __init__(self) -> None:
        self._pdh: Any = None
        self._query: ctypes.c_void_p | None = None
        self._gpu_counter: ctypes.c_void_p | None = None
        self._gpu_shared_mem_counter: ctypes.c_void_p | None = None
        self._energy_counter: ctypes.c_void_p | None = None
        self._cpu_util_counter: ctypes.c_void_p | None = None
        self._cpu_freq_counter: ctypes.c_void_p | None = None
        self._thermal_hp_counter: ctypes.c_void_p | None = None
        self._thermal_std_counter: ctypes.c_void_p | None = None
        self._primed_at: float | None = None
        self.error_count = 0
        self.last_error: str | None = None

        if sys.platform == "win32":
            self._open()

    def _bind_functions(self, pdh: Any) -> None:
        pdh.PdhOpenQueryW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhOpenQueryW.restype = ctypes.c_uint32

        pdh.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhAddEnglishCounterW.restype = ctypes.c_uint32

        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhCollectQueryData.restype = ctypes.c_uint32

        pdh.PdhGetFormattedCounterValue.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(_PdhFmtCounterValue),
        ]
        pdh.PdhGetFormattedCounterValue.restype = ctypes.c_uint32

        pdh.PdhGetFormattedCounterArrayW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        pdh.PdhGetFormattedCounterArrayW.restype = ctypes.c_uint32

        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        pdh.PdhCloseQuery.restype = ctypes.c_uint32

    def _add_counter(self, path: str, *, required: bool = True) -> ctypes.c_void_p | None:
        if self._pdh is None or self._query is None:
            return None
        handle = ctypes.c_void_p()
        status = self._pdh.PdhAddEnglishCounterW(self._query, path, None, ctypes.byref(handle))
        if status == _PDH_ERROR_SUCCESS and handle.value:
            return handle
        if required:
            self.error_count += 1
            self.last_error = f"PdhAddEnglishCounterW({path}) failed: 0x{status:08X}"
        return None

    def _open(self) -> None:
        try:
            pdh = ctypes.windll.pdh
            self._bind_functions(pdh)
            self._pdh = pdh

            query = ctypes.c_void_p()
            status = pdh.PdhOpenQueryW(None, None, ctypes.byref(query))
            if status != _PDH_ERROR_SUCCESS or not query.value:
                self.error_count += 1
                self.last_error = f"PdhOpenQueryW failed: 0x{status:08X}"
                return
            self._query = query

            self._gpu_counter = self._add_counter(_GPU_3D_COUNTER, required=True)
            self._gpu_shared_mem_counter = self._add_counter(_GPU_SHARED_MEM_COUNTER, required=False)
            self._energy_counter = self._add_counter(_ENERGY_POWER_COUNTER, required=False)
            self._cpu_util_counter = self._add_counter(_CPU_UTIL_COUNTER, required=False)
            if self._cpu_util_counter is None:
                self._cpu_util_counter = self._add_counter(_CPU_UTIL_FALLBACK_COUNTER, required=True)
            self._cpu_freq_counter = self._add_counter(_CPU_FREQ_COUNTER, required=True)

            # Optional zero-fork ACPI thermal counters (not present on all hardware/VMs)
            self._thermal_hp_counter = self._add_counter(_THERMAL_HP_COUNTER, required=False)
            if self._thermal_hp_counter is None:
                self._thermal_std_counter = self._add_counter(_THERMAL_STD_COUNTER, required=False)

            collect_status = pdh.PdhCollectQueryData(self._query)
            if collect_status == _PDH_ERROR_SUCCESS:
                self._primed_at = time.monotonic()
            else:
                self.error_count += 1
                self.last_error = f"Initial PdhCollectQueryData failed: 0x{collect_status:08X}"
        except Exception as exc:
            self.error_count += 1
            self.last_error = str(exc)

    def _read_scalar(self, counter: ctypes.c_void_p | None, fmt: int) -> float | None:
        if self._pdh is None or counter is None:
            return None
        val = _PdhFmtCounterValue()
        status = self._pdh.PdhGetFormattedCounterValue(counter, fmt, None, ctypes.byref(val))
        if status != _PDH_ERROR_SUCCESS:
            return None
        if val.CStatus not in (_PDH_CSTATUS_VALID_DATA, _PDH_CSTATUS_NEW_DATA):
            return None
        return _finite_float(val.u.doubleValue)

    def _read_array_items(self, counter: ctypes.c_void_p | None, fmt: int) -> list[tuple[str, float]]:
        if self._pdh is None or counter is None:
            return []
        for _ in range(2):
            buf_size = wintypes.DWORD(0)
            item_count = wintypes.DWORD(0)
            status = self._pdh.PdhGetFormattedCounterArrayW(
                counter,
                fmt,
                ctypes.byref(buf_size),
                ctypes.byref(item_count),
                None,
            )
            if status == _PDH_ERROR_SUCCESS and item_count.value == 0:
                return []
            if status != _PDH_MORE_DATA or buf_size.value == 0:
                return []

            raw_buf = (ctypes.c_byte * buf_size.value)()
            status = self._pdh.PdhGetFormattedCounterArrayW(
                counter,
                fmt,
                ctypes.byref(buf_size),
                ctypes.byref(item_count),
                raw_buf,
            )
            if status == _PDH_MORE_DATA:
                continue
            if status != _PDH_ERROR_SUCCESS:
                return []

            items = ctypes.cast(raw_buf, ctypes.POINTER(_PdhFmtCounterValueItemW))
            parsed_items: list[tuple[str, float]] = []
            for idx in range(item_count.value):
                item = items[idx]
                fmt_val = item.FmtValue
                if fmt_val.CStatus in (_PDH_CSTATUS_VALID_DATA, _PDH_CSTATUS_NEW_DATA):
                    parsed = _finite_float(fmt_val.u.doubleValue)
                    if parsed is not None:
                        parsed_items.append((item.szName or "", parsed))
            return parsed_items
        return []

    def _read_array_values(self, counter: ctypes.c_void_p | None, fmt: int) -> list[float]:
        return [val for _, val in self._read_array_items(counter, fmt)]

    def read(self) -> dict[str, float | None]:
        """Collect one PDH sample for GPU/CPU, EMI RAPL watts, shared VRAM, and ACPI temp."""
        empty: dict[str, float | None] = {
            "gpu_util_pct": None,
            "cpu_util_pct": None,
            "cpu_freq_pct": None,
            "temp_c": None,
            "pkg_watts": None,
            "cpu_watts": None,
            "igpu_watts": None,
            "shared_vram_mb": None,
        }
        if self._pdh is None or self._query is None:
            return empty

        # Ensure rate counters have a non-zero delta after initial prime.
        if self._primed_at is not None:
            since_prime = time.monotonic() - self._primed_at
            if since_prime < 0.08:
                time.sleep(0.08 - since_prime)
            self._primed_at = None

        status = self._pdh.PdhCollectQueryData(self._query)
        if status != _PDH_ERROR_SUCCESS:
            self.error_count += 1
            self.last_error = f"PdhCollectQueryData failed: 0x{status:08X}"
            return empty

        gpu_util_pct: float | None = None
        if self._gpu_counter is not None:
            gpu_items = self._read_array_values(self._gpu_counter, _PDH_FMT_DOUBLE)
            if gpu_items:
                gpu_util_pct = round(max(0.0, min(100.0, sum(gpu_items))), 2)
            else:
                gpu_util_pct = 0.0

        pkg_watts: float | None = None
        cpu_watts: float | None = None
        igpu_watts: float | None = None
        if self._energy_counter is not None:
            energy_items = self._read_array_items(self._energy_counter, _PDH_FMT_DOUBLE)
            if energy_items:
                pkg_watts, cpu_watts, igpu_watts = _parse_energy_power_items(energy_items)

        shared_vram_mb: float | None = None
        if self._gpu_shared_mem_counter is not None:
            vram_items = self._read_array_values(self._gpu_shared_mem_counter, _PDH_FMT_DOUBLE)
            if vram_items:
                shared_vram_mb = round(max(0.0, max(vram_items)) / (1024.0 * 1024.0), 1)

        cpu_util_raw = self._read_scalar(self._cpu_util_counter, _PDH_FMT_DOUBLE | _PDH_FMT_NOCAP100)
        cpu_util_pct = (
            round(max(0.0, min(100.0, cpu_util_raw)), 2)
            if cpu_util_raw is not None
            else None
        )

        cpu_freq_raw = self._read_scalar(self._cpu_freq_counter, _PDH_FMT_DOUBLE | _PDH_FMT_NOCAP100)
        cpu_freq_pct = (
            round(max(0.0, min(300.0, cpu_freq_raw)), 2)
            if cpu_freq_raw is not None
            else None
        )

        temp_c: float | None = None
        if self._thermal_hp_counter is not None:
            raw_temps = self._read_array_values(self._thermal_hp_counter, _PDH_FMT_DOUBLE)
            parsed_temps = [
                c for val in raw_temps if (c := _raw_acpi_to_celsius(val, high_precision=True)) is not None
            ]
            if parsed_temps:
                temp_c = max(parsed_temps)
        elif self._thermal_std_counter is not None:
            raw_temps = self._read_array_values(self._thermal_std_counter, _PDH_FMT_DOUBLE)
            parsed_temps = [
                c for val in raw_temps if (c := _raw_acpi_to_celsius(val, high_precision=False)) is not None
            ]
            if parsed_temps:
                temp_c = max(parsed_temps)

        return {
            "gpu_util_pct": gpu_util_pct,
            "cpu_util_pct": cpu_util_pct,
            "cpu_freq_pct": cpu_freq_pct,
            "temp_c": temp_c,
            "pkg_watts": pkg_watts,
            "cpu_watts": cpu_watts,
            "igpu_watts": igpu_watts,
            "shared_vram_mb": shared_vram_mb,
        }

    def close(self) -> None:
        if self._pdh is not None and self._query is not None:
            try:
                self._pdh.PdhCloseQuery(self._query)
            except Exception:
                pass
        self._query = None
        self._gpu_counter = None
        self._gpu_shared_mem_counter = None
        self._energy_counter = None
        self._cpu_util_counter = None
        self._cpu_freq_counter = None
        self._thermal_hp_counter = None
        self._thermal_std_counter = None


def detect_static_thermal_sensor(
    temp_history: list[float],
    gpu_util_history: list[float],
    cpu_util_history: list[float] | None = None,
) -> bool:
    """Detect frozen ACPI thermal zones (e.g. OEM TZ00 stuck at 27.85 C / 301 K)."""
    if not temp_history:
        return False

    t_min = min(temp_history)
    t_max = max(temp_history)
    spread = t_max - t_min

    # If temperature actually moves by >= 0.5 C, the sensor is live.
    if spread >= 0.5:
        return False

    latest = temp_history[-1]
    peak_gpu = max(gpu_util_history) if gpu_util_history else 0.0
    peak_cpu = max(cpu_util_history) if cpu_util_history else 0.0

    # Classic Intel/OEM dummy ACPI stub (301.0 K == 27.85 C)
    if 27.80 <= latest <= 27.90 and (len(temp_history) >= 2 or peak_gpu >= 15.0 or peak_cpu >= 20.0):
        return True

    # Flat reading under sustained GPU or CPU load
    if len(temp_history) >= 3 and spread < 0.05 and (peak_gpu >= 25.0 or peak_cpu >= 35.0):
        return True

    # Suspiciously low ambient-like reading that never budges across >= 5 samples
    if len(temp_history) >= 5 and spread < 0.05 and latest <= 32.0:
        return True

    return False


class WinPerfCollector:
    """Zero-fork Windows collector for PDH GPU/CPU, Flex Mode RAM, self-overhead, and ACPI thermal."""

    name = "win_perf"

    def __init__(
        self,
        dual_channel_ceiling_mb: float | None = None,
        interval_s: float = 1.0,
    ) -> None:
        self.dual_channel_ceiling_mb = dual_channel_ceiling_mb
        self.interval_s = max(0.2, float(interval_s))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pdh: _PdhSession | None = None
        self._igcl: IntelIgclProbe | None = None
        self._igcl_initialized = False
        self._overhead = _SelfOverheadTracker()
        self._temp_history: list[float] = []
        self._gpu_history: list[float] = []
        self._cpu_history: list[float] = []

    @property
    def pdh_error_count(self) -> int:
        return self._pdh.error_count if self._pdh is not None else 0

    @property
    def last_pdh_error(self) -> str | None:
        return self._pdh.last_error if self._pdh is not None else None

    def is_available(self) -> bool:
        return sys.platform == "win32"

    def _ensure_pdh(self) -> _PdhSession:
        if self._pdh is None:
            self._pdh = _PdhSession()
        return self._pdh

    def _ensure_igcl(self) -> IntelIgclProbe | None:
        if not self._igcl_initialized:
            self._igcl_initialized = True
            if sys.platform == "win32":
                try:
                    self._igcl = IntelIgclProbe()
                except Exception:
                    self._igcl = None
        return self._igcl

    def collect_once(
        self,
        target_process: str | None = None,
        *,
        force_cim: bool = False,
    ) -> dict[str, Any]:
        """Collect a single zero-fork native Windows telemetry sample synchronously."""
        _ = force_cim  # Kept for API backward compatibility; no subprocess/CIM is spawned.
        igcl_temp_c: float | None = None
        gpu_clock_mhz: float | None = None
        with self._lock:
            pdh = self._ensure_pdh()
            pdh_data = pdh.read()
            igcl = self._ensure_igcl()
            if igcl is not None and igcl.supported:
                igcl_data = igcl.read()
                igcl_temp_c = igcl_data.get("temp_c")
                gpu_clock_mhz = igcl_data.get("gpu_clock_mhz")
            tool_ram_mb, tool_cpu_pct = self._overhead.sample()

        ram_used_mb, _ = read_memory_status_mb()
        fg_process = read_foreground_process_name()
        magpie_scaling = detect_magpie_scaling()

        gpu_util_pct = pdh_data["gpu_util_pct"]
        cpu_util_pct = pdh_data["cpu_util_pct"]
        cpu_freq_pct = pdh_data["cpu_freq_pct"]
        pkg_watts = pdh_data["pkg_watts"]
        cpu_watts = pdh_data["cpu_watts"]
        igpu_watts = pdh_data["igpu_watts"]
        shared_vram_mb = pdh_data["shared_vram_mb"]

        if igcl_temp_c is not None:
            temp_c: float | None = igcl_temp_c
            thermal_sensor_static = False
        else:
            temp_c = pdh_data["temp_c"]
            with self._lock:
                if temp_c is not None:
                    self._temp_history.append(temp_c)
                    if len(self._temp_history) > 64:
                        del self._temp_history[:-64]
                if gpu_util_pct is not None:
                    self._gpu_history.append(gpu_util_pct)
                    if len(self._gpu_history) > 64:
                        del self._gpu_history[:-64]
                if cpu_util_pct is not None:
                    self._cpu_history.append(cpu_util_pct)
                    if len(self._cpu_history) > 64:
                        del self._cpu_history[:-64]
                thermal_sensor_static = detect_static_thermal_sensor(
                    self._temp_history,
                    self._gpu_history,
                    self._cpu_history,
                )

        ceiling = self.dual_channel_ceiling_mb
        in_dual_channel_zone: bool | None = None
        if ram_used_mb is not None and ceiling is not None and ceiling > 0.0:
            in_dual_channel_zone = ram_used_mb <= ceiling

        return {
            "ts_ms": int(time.time() * 1000),
            "source": self.name,
            "process_name": fg_process or target_process,
            "fps": None,
            "frametime_ms": None,
            "display_latency_ms": None,
            "cpu_busy_ms": None,
            "gpu_busy_ms": None,
            "gpu_util_pct": gpu_util_pct,
            "cpu_util_pct": cpu_util_pct,
            "cpu_freq_pct": cpu_freq_pct,
            "ram_used_mb": ram_used_mb,
            "ram_dual_channel_ceiling_mb": ceiling,
            "in_dual_channel_zone": in_dual_channel_zone,
            "temp_c": temp_c,
            "thermal_sensor_static": thermal_sensor_static,
            "pkg_watts": pkg_watts,
            "cpu_watts": cpu_watts,
            "igpu_watts": igpu_watts,
            "shared_vram_mb": shared_vram_mb,
            "magpie_scaling": magpie_scaling,
            "gpu_clock_mhz": gpu_clock_mhz,
            "tool_ram_mb": tool_ram_mb,
            "tool_cpu_pct": tool_cpu_pct,
        }

    def _run(
        self,
        target_process: str | None,
        on_sample: Callable[[dict[str, Any]], None],
    ) -> None:
        while not self._stop_event.is_set():
            cycle_start = time.monotonic()
            sample = self.collect_once(target_process=target_process)
            if self._stop_event.is_set():
                break
            try:
                on_sample(sample)
            except Exception:
                pass
            elapsed = time.monotonic() - cycle_start
            wait_s = max(0.05, self.interval_s - elapsed)
            self._stop_event.wait(timeout=wait_s)

    def start(
        self,
        target_process: str | None,
        on_sample: Callable[[dict[str, Any]], None],
    ) -> None:
        """Start periodic zero-fork collection in a daemon thread."""
        if not self.is_available():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._ensure_pdh()
            self._thread = threading.Thread(
                target=self._run,
                args=(target_process, on_sample),
                name="igpu-forge-win-perf",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """Stop the background collection thread and close PDH query handles."""
        self._stop_event.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(2.0, self.interval_s + 1.0))
        with self._lock:
            self._thread = None
            if self._pdh is not None:
                self._pdh.close()
                self._pdh = None
            if self._igcl is not None:
                self._igcl.close()
                self._igcl = None
            self._igcl_initialized = False

    def close(self) -> None:
        """Release PDH and IGCL resources explicitly when used synchronously."""
        self.stop()

    def __del__(self) -> None:
        try:
            if self._pdh is not None:
                self._pdh.close()
                self._pdh = None
            if self._igcl is not None:
                self._igcl.close()
                self._igcl = None
        except Exception:
            pass
