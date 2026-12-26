"""Defensive 64-bit ctypes wrapper for Intel Graphics Control Library (ControlLib.dll / IGCL)."""

from __future__ import annotations

import ctypes
import math
import os
import sys
from typing import Any


_CONTROLLIB_PATH = r"C:\Windows\System32\ControlLib.dll"

_CTL_RESULT_SUCCESS = 0x00000000
_CTL_RESULT_ERROR_UNSUPPORTED_FEATURE = 0x40000019
_CTL_IMPL_VERSION = (1 << 16) | 1

_CTL_TEMP_SENSORS_GLOBAL = 0
_CTL_TEMP_SENSORS_GPU = 1
_CTL_FREQ_DOMAIN_GPU = 0


class _CtlGuid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]


class _CtlInitArgs(ctypes.Structure):
    _fields_ = [
        ("Size", ctypes.c_uint32),
        ("Version", ctypes.c_uint8),
        ("AppVersion", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("SupportedVersion", ctypes.c_uint32),
        ("ApplicationUID", _CtlGuid),
    ]


class _CtlTempProperties(ctypes.Structure):
    _fields_ = [
        ("Size", ctypes.c_uint32),
        ("Version", ctypes.c_uint8),
        ("type", ctypes.c_uint32),
        ("maxTemperature", ctypes.c_double),
    ]


class _CtlFreqProperties(ctypes.Structure):
    _fields_ = [
        ("Size", ctypes.c_uint32),
        ("Version", ctypes.c_uint8),
        ("type", ctypes.c_uint32),
        ("canControl", ctypes.c_uint8),
        ("isThrottleEventSupported", ctypes.c_uint8),
        ("min", ctypes.c_double),
        ("max", ctypes.c_double),
    ]


class _CtlFreqState(ctypes.Structure):
    _fields_ = [
        ("Size", ctypes.c_uint32),
        ("Version", ctypes.c_uint8),
        ("currentVoltage", ctypes.c_double),
        ("request", ctypes.c_double),
        ("tdp", ctypes.c_double),
        ("efficient", ctypes.c_double),
        ("actual", ctypes.c_double),
        ("throttleReasons", ctypes.c_uint32),
    ]


def _finite_in_range(value: float, low: float, high: float) -> float | None:
    if not math.isfinite(value):
        return None
    if low <= value <= high:
        return value
    return None


class IntelIgclProbe:
    """Optional Intel IGCL temperature and GPU clock probe with zero per-tick cost when unsupported."""

    def __init__(self, dll_path: str = _CONTROLLIB_PATH) -> None:
        self.dll_path = dll_path
        self.supported = False
        self.has_temp_sensors = False
        self.has_freq_domains = False
        self.last_status: int | None = None
        self.last_error: str | None = None

        self._dll: Any = None
        self._api_handle: ctypes.c_void_p | None = None
        self._temp_handles: list[ctypes.c_void_p] = []
        self._freq_handles: list[ctypes.c_void_p] = []

        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            self._init_igcl()

    def _bind_functions(self, dll: Any) -> None:
        dll.ctlInit.argtypes = [
            ctypes.POINTER(_CtlInitArgs),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        dll.ctlInit.restype = ctypes.c_uint32

        dll.ctlClose.argtypes = [ctypes.c_void_p]
        dll.ctlClose.restype = ctypes.c_uint32

        dll.ctlEnumerateDevices.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        dll.ctlEnumerateDevices.restype = ctypes.c_uint32

        dll.ctlEnumTemperatureSensors.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        dll.ctlEnumTemperatureSensors.restype = ctypes.c_uint32

        dll.ctlTemperatureGetState.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_double),
        ]
        dll.ctlTemperatureGetState.restype = ctypes.c_uint32

        if hasattr(dll, "ctlTemperatureGetProperties"):
            dll.ctlTemperatureGetProperties.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_CtlTempProperties),
            ]
            dll.ctlTemperatureGetProperties.restype = ctypes.c_uint32

        dll.ctlEnumFrequencyDomains.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        dll.ctlEnumFrequencyDomains.restype = ctypes.c_uint32

        dll.ctlFrequencyGetState.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_CtlFreqState),
        ]
        dll.ctlFrequencyGetState.restype = ctypes.c_uint32

        if hasattr(dll, "ctlFrequencyGetProperties"):
            dll.ctlFrequencyGetProperties.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_CtlFreqProperties),
            ]
            dll.ctlFrequencyGetProperties.restype = ctypes.c_uint32

    def _collect_device_sensors(self, dll: Any, device_handle: ctypes.c_void_p) -> None:
        # 1. Temperature sensors
        temp_count = ctypes.c_uint32(0)
        t_status = int(dll.ctlEnumTemperatureSensors(device_handle, ctypes.byref(temp_count), None))
        if t_status == _CTL_RESULT_SUCCESS and temp_count.value > 0:
            raw_temps = (ctypes.c_void_p * temp_count.value)()
            t_status = int(
                dll.ctlEnumTemperatureSensors(device_handle, ctypes.byref(temp_count), raw_temps)
            )
            if t_status == _CTL_RESULT_SUCCESS:
                preferred: list[ctypes.c_void_p] = []
                fallback: list[ctypes.c_void_p] = []
                has_props = hasattr(dll, "ctlTemperatureGetProperties")
                for idx in range(temp_count.value):
                    raw_ptr = raw_temps[idx]
                    if not raw_ptr:
                        continue
                    handle = ctypes.c_void_p(raw_ptr)
                    is_preferred = False
                    if has_props:
                        props = _CtlTempProperties()
                        props.Size = ctypes.sizeof(_CtlTempProperties)
                        props.Version = 0
                        p_status = int(dll.ctlTemperatureGetProperties(handle, ctypes.byref(props)))
                        if p_status == _CTL_RESULT_SUCCESS and props.type in (
                            _CTL_TEMP_SENSORS_GPU,
                            _CTL_TEMP_SENSORS_GLOBAL,
                        ):
                            is_preferred = True
                    if is_preferred:
                        preferred.append(handle)
                    else:
                        fallback.append(handle)
                self._temp_handles.extend(preferred if preferred else fallback)
        elif t_status == _CTL_RESULT_ERROR_UNSUPPORTED_FEATURE:
            self.last_status = t_status

        # 2. Frequency domains
        freq_count = ctypes.c_uint32(0)
        f_status = int(dll.ctlEnumFrequencyDomains(device_handle, ctypes.byref(freq_count), None))
        if f_status == _CTL_RESULT_SUCCESS and freq_count.value > 0:
            raw_freqs = (ctypes.c_void_p * freq_count.value)()
            f_status = int(
                dll.ctlEnumFrequencyDomains(device_handle, ctypes.byref(freq_count), raw_freqs)
            )
            if f_status == _CTL_RESULT_SUCCESS:
                preferred_f: list[ctypes.c_void_p] = []
                fallback_f: list[ctypes.c_void_p] = []
                has_fprops = hasattr(dll, "ctlFrequencyGetProperties")
                for idx in range(freq_count.value):
                    raw_ptr = raw_freqs[idx]
                    if not raw_ptr:
                        continue
                    handle = ctypes.c_void_p(raw_ptr)
                    is_gpu = False
                    if has_fprops:
                        props = _CtlFreqProperties()
                        props.Size = ctypes.sizeof(_CtlFreqProperties)
                        props.Version = 0
                        p_status = int(dll.ctlFrequencyGetProperties(handle, ctypes.byref(props)))
                        if p_status == _CTL_RESULT_SUCCESS and props.type == _CTL_FREQ_DOMAIN_GPU:
                            is_gpu = True
                    if is_gpu:
                        preferred_f.append(handle)
                    else:
                        fallback_f.append(handle)
                self._freq_handles.extend(preferred_f if preferred_f else fallback_f)
        elif f_status == _CTL_RESULT_ERROR_UNSUPPORTED_FEATURE:
            self.last_status = f_status

    def _init_igcl(self) -> None:
        if not os.path.isfile(self.dll_path):
            return
        try:
            dll = ctypes.WinDLL(self.dll_path)
            self._bind_functions(dll)
            self._dll = dll

            init_args = _CtlInitArgs()
            init_args.Size = ctypes.sizeof(_CtlInitArgs)
            init_args.Version = 0
            init_args.AppVersion = _CTL_IMPL_VERSION
            init_args.flags = 0

            api_handle = ctypes.c_void_p()
            status = int(dll.ctlInit(ctypes.byref(init_args), ctypes.byref(api_handle)))
            self.last_status = status
            if status != _CTL_RESULT_SUCCESS or not api_handle.value:
                self.supported = False
                self._dll = None
                return
            self._api_handle = api_handle

            dev_count = ctypes.c_uint32(0)
            status = int(dll.ctlEnumerateDevices(api_handle, ctypes.byref(dev_count), None))
            self.last_status = status
            if status != _CTL_RESULT_SUCCESS or dev_count.value == 0:
                self.supported = False
                self.close()
                return

            devices = (ctypes.c_void_p * dev_count.value)()
            status = int(dll.ctlEnumerateDevices(api_handle, ctypes.byref(dev_count), devices))
            self.last_status = status
            if status != _CTL_RESULT_SUCCESS:
                self.supported = False
                self.close()
                return

            for idx in range(dev_count.value):
                raw_dev = devices[idx]
                if raw_dev:
                    self._collect_device_sensors(dll, ctypes.c_void_p(raw_dev))

            self.has_temp_sensors = bool(self._temp_handles)
            self.has_freq_domains = bool(self._freq_handles)

            if self.has_temp_sensors or self.has_freq_domains:
                self.supported = True
            else:
                # Unsupported on this iGPU (e.g. 0x40000019 on Alder Lake-H UHD): release immediately for 0 CPU cost.
                self.supported = False
                self.close()
        except Exception as exc:
            self.last_error = str(exc)
            self.supported = False
            self.close()

    def read(self) -> dict[str, float | None]:
        """Read GPU temperature (C) and clock (MHz), returning None fields with zero overhead if unsupported."""
        if not self.supported or self._dll is None or self._api_handle is None:
            return {"temp_c": None, "gpu_clock_mhz": None}

        temp_c: float | None = None
        if self._temp_handles:
            temps: list[float] = []
            for handle in self._temp_handles:
                try:
                    raw_temp = ctypes.c_double(0.0)
                    status = int(self._dll.ctlTemperatureGetState(handle, ctypes.byref(raw_temp)))
                    if status == _CTL_RESULT_SUCCESS:
                        parsed = _finite_in_range(raw_temp.value, -10.0, 140.0)
                        if parsed is not None:
                            temps.append(parsed)
                except Exception:
                    continue
            if temps:
                temp_c = round(max(temps), 2)

        gpu_clock_mhz: float | None = None
        if self._freq_handles:
            clocks: list[float] = []
            for handle in self._freq_handles:
                try:
                    state = _CtlFreqState()
                    state.Size = ctypes.sizeof(_CtlFreqState)
                    state.Version = 0
                    status = int(self._dll.ctlFrequencyGetState(handle, ctypes.byref(state)))
                    if status == _CTL_RESULT_SUCCESS:
                        candidate = state.actual if state.actual > 0.0 else state.request
                        parsed = _finite_in_range(candidate, 1.0, 10000.0)
                        if parsed is not None:
                            clocks.append(parsed)
                except Exception:
                    continue
            if clocks:
                gpu_clock_mhz = round(max(clocks), 1)

        return {
            "temp_c": temp_c,
            "gpu_clock_mhz": gpu_clock_mhz,
        }

    def close(self) -> None:
        """Close the Intel IGCL API handle idempotently."""
        dll = self._dll
        api_handle = self._api_handle
        self._api_handle = None
        self._temp_handles = []
        self._freq_handles = []
        self.supported = False

        if dll is not None and api_handle is not None:
            try:
                dll.ctlClose(api_handle)
            except Exception:
                pass
        self._dll = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
