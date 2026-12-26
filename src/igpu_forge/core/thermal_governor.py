"""Dynamic thermal load estimator, reversible runtime thermal governor, and session diagnostician."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Callable


THERMAL_STEP_DOWN_THRESHOLD = 78.0
MIN_CPU_BOOST_CAP_PCT = 70
MAX_STEP_DOWNS_PER_SESSION = 2
CPU_BOOST_STEP_PCT = 5
MIN_PCORE_FREQ_MAX1_MHZ = 1700
PCORE_FREQ_STEP_MHZ = 250


def _opt_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def classify_thermal_state(thermal_load_index: float) -> str:
    """Map a 0..100 thermal load index to a discrete Spanish thermal state."""
    if thermal_load_index < 35.0:
        return "FRIO"
    if thermal_load_index < 65.0:
        return "TIBIO"
    if thermal_load_index < 85.0:
        return "CALIENTE"
    return "SATURADO"


def compute_thermal_load(
    gpu_util_pct: float | None,
    gpu_busy_ms: float | None = None,
    cpu_util_pct: float | None = None,
    cpu_freq_pct: float | None = None,
    temp_c: float | None = None,
    temp_static: bool = False,
    pkg_watts: float | None = None,
) -> tuple[float, str]:
    """Compute `(thermal_load_index, thermal_state)` from GPU/CPU load, real watts, and live temperature.

    Weights (re-normalized across present inputs):
      - GPU utilization % : 50%
      - GPU busy ms       : 20% (33.33 ms == 100%)
      - CPU freq/boost %  : 20% (40%..120% -> 0..100)
      - CPU utilization % : 10%
    Real `temp_c` reinforces the index ONLY when `not temp_static`.
    Real EMI RAPL `pkg_watts` anchors the thermal index when > 0.
    """
    gpu_u = _opt_float(gpu_util_pct)
    gpu_b = _opt_float(gpu_busy_ms)
    cpu_u = _opt_float(cpu_util_pct)
    cpu_f = _opt_float(cpu_freq_pct)
    temp = _opt_float(temp_c)
    watts = _opt_float(pkg_watts)

    weighted_sum = 0.0
    total_weight = 0.0

    if gpu_u is not None:
        gpu_u_norm = _clamp(gpu_u, 0.0, 100.0)
        weighted_sum += 0.50 * gpu_u_norm
        total_weight += 0.50

    if gpu_b is not None and gpu_b >= 0.0:
        # 16.67 ms (60 FPS) -> ~50, 33.33 ms (30 FPS heavy iGPU saturation) -> 100
        gpu_b_norm = _clamp((gpu_b / 33.33) * 100.0, 0.0, 100.0)
        weighted_sum += 0.20 * gpu_b_norm
        total_weight += 0.20

    if cpu_f is not None and cpu_f >= 0.0:
        # 40% idle -> 0, 100% base -> 75, >=120% aggressive turbo -> 100
        cpu_f_norm = _clamp(((cpu_f - 40.0) / 80.0) * 100.0, 0.0, 100.0)
        weighted_sum += 0.20 * cpu_f_norm
        total_weight += 0.20

    if cpu_u is not None:
        cpu_u_norm = _clamp(cpu_u, 0.0, 100.0)
        weighted_sum += 0.10 * cpu_u_norm
        total_weight += 0.10

    index = (weighted_sum / total_weight) if total_weight > 0.0 else 0.0

    # Reinforce using real temperature ONLY when the ACPI/IGCL sensor is live (not frozen).
    if temp is not None and not temp_static:
        if temp >= 90.0:
            index = max(index + 15.0, 88.0)
        elif temp >= 82.0:
            index = max(index + min(12.0, (temp - 76.0) * 1.2), 72.0)
        elif temp >= 75.0:
            index += (temp - 75.0) * 0.8

    # Reinforce/anchor with real package wattage (Windows 11 EMI RAPL) when present.
    if watts is not None and watts > 0.0:
        if watts >= 32.0:
            index = max(index, min(98.0, 88.0 + (watts - 32.0) * 0.6))
        elif watts >= 24.0:
            index = max(index, 72.0 + (watts - 24.0) * 1.5)
        elif watts >= 18.0:
            index = max(index, 55.0 + (watts - 18.0) * 1.5)

    index = round(_clamp(index, 0.0, 100.0), 2)
    return index, classify_thermal_state(index)


class ThermalGovernor:
    """Monitors live thermal load / Flex Mode breaches and triggers reversible CPU boost step-downs."""

    def __init__(
        self,
        initial_boost_cap_pct: int = 88,
        initial_perf_boost_mode: int = 1,
        on_step_down: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        events_path: Path | None = None,
        sustained_seconds: float = 20.0,
        cooldown_seconds: float = 60.0,
        *,
        initial_freq_max_mhz: int = 0,
        initial_freq_max1_mhz: int = 0,
        max_pkg_watts: float | None = None,
        preserve_efficient_boost: bool = False,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.initial_boost_cap_pct = max(MIN_CPU_BOOST_CAP_PCT, min(100, int(initial_boost_cap_pct)))
        self.initial_perf_boost_mode = int(initial_perf_boost_mode)
        self.initial_freq_max_mhz = max(0, int(initial_freq_max_mhz))
        self.initial_freq_max1_mhz = max(0, int(initial_freq_max1_mhz))
        parsed_max_watts = _opt_float(max_pkg_watts)
        self.max_pkg_watts = (
            parsed_max_watts if (parsed_max_watts is not None and parsed_max_watts > 0.0) else None
        )
        self.preserve_efficient_boost = bool(preserve_efficient_boost)
        self.current_boost_cap_pct = self.initial_boost_cap_pct
        self.current_boost_cap1_pct = self.initial_boost_cap_pct
        self.current_perf_boost_mode = self.initial_perf_boost_mode
        self.current_freq_max_mhz = self.initial_freq_max_mhz
        self.current_freq_max1_mhz = self.initial_freq_max1_mhz

        self.on_step_down = on_step_down
        self.events_path = Path(events_path) if events_path is not None else None
        self.sustained_seconds = max(0.0, float(sustained_seconds))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._clock = clock or time.monotonic

        self.step_down_count = 0
        self.max_step_downs = MAX_STEP_DOWNS_PER_SESSION
        self.min_boost_cap_pct = MIN_CPU_BOOST_CAP_PCT
        self.min_freq_max_mhz = 2500
        self.freq_step_mhz = 350
        self.min_freq_max1_mhz = MIN_PCORE_FREQ_MAX1_MHZ
        self.freq1_step_mhz = PCORE_FREQ_STEP_MHZ
        self.step_size_pct = CPU_BOOST_STEP_PCT

        self._high_load_since: float | None = None
        self._last_step_down_ts: float | None = None
        self._last_flex_alert_ts: float | None = None
        self.events: list[dict[str, Any]] = []

    def _record_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append(event)
        if self.events_path is not None:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            serialized = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
            with self.events_path.open("a", encoding="utf-8") as fh:
                fh.write(serialized + "\n")
        return event

    def evaluate(self, live_snapshot: dict[str, Any]) -> dict[str, Any] | None:
        """Evaluate a live telemetry snapshot and trigger step-down or Flex Mode events when needed."""
        now = float(self._clock())
        pkg_watts = _opt_float(live_snapshot.get("pkg_watts"))

        raw_idx = _opt_float(live_snapshot.get("thermal_load_index"))
        if raw_idx is None:
            thermal_idx, thermal_state = compute_thermal_load(
                gpu_util_pct=live_snapshot.get("gpu_util_pct"),
                gpu_busy_ms=live_snapshot.get("game_gpu_busy_ms"),
                cpu_util_pct=live_snapshot.get("cpu_util_pct"),
                cpu_freq_pct=live_snapshot.get("cpu_freq_pct"),
                temp_c=live_snapshot.get("temp_c"),
                temp_static=bool(live_snapshot.get("thermal_sensor_static", False)),
                pkg_watts=pkg_watts,
            )
        else:
            thermal_idx = round(_clamp(raw_idx, 0.0, 100.0), 2)
            thermal_state = str(
                live_snapshot.get("thermal_state") or classify_thermal_state(thermal_idx)
            )

        # 1. Sustained high thermal load OR sustained package power above budget -> reversible step-down
        watts_exceeded = (
            self.max_pkg_watts is not None
            and pkg_watts is not None
            and pkg_watts > self.max_pkg_watts
        )
        high_load = thermal_idx >= THERMAL_STEP_DOWN_THRESHOLD or watts_exceeded

        if high_load:
            if self._high_load_since is None:
                self._high_load_since = now
            sustained = now - self._high_load_since
            cooldown_ok = (
                self._last_step_down_ts is None
                or (now - self._last_step_down_ts) >= self.cooldown_seconds
            )
            hybrid_pcore_mode = self.initial_freq_max1_mhz > 0
            can_step_down = self.step_down_count < self.max_step_downs and (
                self.current_boost_cap_pct > self.min_boost_cap_pct
                or self.current_perf_boost_mode != 0
                or (
                    hybrid_pcore_mode
                    and (
                        self.current_freq_max1_mhz > self.min_freq_max1_mhz
                        or self.current_boost_cap1_pct > self.min_boost_cap_pct
                    )
                )
                or (
                    not hybrid_pcore_mode
                    and self.preserve_efficient_boost
                    and self.current_freq_max_mhz > self.min_freq_max_mhz
                )
            )
            if sustained >= self.sustained_seconds and cooldown_ok and can_step_down:
                prev_cap = self.current_boost_cap_pct
                prev_cap1 = self.current_boost_cap1_pct
                prev_mode = self.current_perf_boost_mode
                prev_freq = self.current_freq_max_mhz
                prev_freq1 = self.current_freq_max1_mhz

                if hybrid_pcore_mode:
                    # Hybrid Alder Lake-H: step down P-cores (250 MHz steps, floor 1700 MHz) & P-core boost cap (floor 70%)
                    new_freq1 = max(self.min_freq_max1_mhz, prev_freq1 - self.freq1_step_mhz)
                    new_cap1 = max(self.min_boost_cap_pct, prev_cap1 - self.step_size_pct)
                    new_cap = new_cap1
                    new_freq = prev_freq
                    new_mode = prev_mode if self.preserve_efficient_boost else 0
                    payload: dict[str, Any] = {
                        "cpu_boost_cap_pct": new_cap,
                        "cpu_boost_cap1_pct": new_cap1,
                        "perf_boost_mode": new_mode,
                        "cpu_freq_max1_mhz": new_freq1,
                    }
                    if new_freq > 0:
                        payload["cpu_freq_max_mhz"] = new_freq
                else:
                    new_cap = max(self.min_boost_cap_pct, prev_cap - self.step_size_pct)
                    new_cap1 = prev_cap1
                    new_freq1 = prev_freq1
                    if self.preserve_efficient_boost and prev_freq > 0:
                        new_mode = prev_mode
                        new_freq = max(self.min_freq_max_mhz, prev_freq - self.freq_step_mhz)
                    else:
                        new_mode = 0
                        new_freq = prev_freq
                    payload = {
                        "cpu_boost_cap_pct": new_cap,
                        "perf_boost_mode": new_mode,
                    }
                    if new_freq > 0:
                        payload["cpu_freq_max_mhz"] = new_freq

                callback_result: dict[str, Any] | None = None
                if self.on_step_down is not None:
                    callback_result = self.on_step_down(payload)

                self.current_boost_cap_pct = new_cap
                self.current_boost_cap1_pct = new_cap1
                self.current_perf_boost_mode = new_mode
                self.current_freq_max_mhz = new_freq
                self.current_freq_max1_mhz = new_freq1
                self.step_down_count += 1
                self._last_step_down_ts = now
                self._high_load_since = now

                if watts_exceeded and thermal_idx < THERMAL_STEP_DOWN_THRESHOLD:
                    trigger_reason = "pkg_watts"
                elif watts_exceeded:
                    trigger_reason = "thermal_and_watts"
                else:
                    trigger_reason = "thermal_load"

                from_state: dict[str, Any] = {
                    "cpu_boost_cap_pct": prev_cap,
                    "perf_boost_mode": prev_mode,
                    "cpu_freq_max_mhz": prev_freq,
                }
                if hybrid_pcore_mode:
                    from_state["cpu_boost_cap1_pct"] = prev_cap1
                    from_state["cpu_freq_max1_mhz"] = prev_freq1

                event = {
                    "ts_ms": int(time.time() * 1000),
                    "event": "THERMAL_STEP_DOWN",
                    "trigger_reason": trigger_reason,
                    "thermal_load_index": thermal_idx,
                    "thermal_state": thermal_state,
                    "pkg_watts": pkg_watts,
                    "max_pkg_watts": self.max_pkg_watts,
                    "sustained_seconds": round(sustained, 2),
                    "step_number": self.step_down_count,
                    "from": from_state,
                    "to": payload,
                    "callback_result": callback_result,
                }
                return self._record_event(event)
        else:
            self._high_load_since = None

        # 2. Flex Mode dual-channel ceiling breach
        if live_snapshot.get("in_dual_channel_zone") is False:
            flex_cooldown_ok = (
                self._last_flex_alert_ts is None
                or (now - self._last_flex_alert_ts) >= self.cooldown_seconds
            )
            if flex_cooldown_ok:
                self._last_flex_alert_ts = now
                event = {
                    "ts_ms": int(time.time() * 1000),
                    "event": "FLEX_MODE_BREACH",
                    "ram_used_mb": live_snapshot.get("ram_used_mb"),
                    "dual_channel_ceiling_mb": live_snapshot.get("dual_channel_ceiling_mb"),
                    "primary_game": live_snapshot.get("primary_game"),
                    "message": (
                        "Uso de RAM fuera de zona dual-channel (Flex Mode); "
                        "el ancho de banda de la iGPU cae a single-channel."
                    ),
                }
                return self._record_event(event)

        return None

    def build_diagnosis(
        self,
        summary: dict[str, Any],
        profile_dict: dict[str, Any],
    ) -> dict[str, Any]:
        """Generate a structured Spanish technical diagnosis and concrete next command."""
        primary_game = summary.get("primary_game")
        game_fps = _opt_float(summary.get("game_fps_avg"))
        if game_fps is None:
            game_fps = _opt_float(summary.get("fps_avg"))
        game_1pct = _opt_float(summary.get("game_fps_1pct_low"))
        if game_1pct is None:
            game_1pct = _opt_float(summary.get("fps_1pct_low"))
        gpu_busy = _opt_float(summary.get("game_gpu_busy_avg_ms"))
        if gpu_busy is None:
            gpu_busy = _opt_float(summary.get("gpu_busy_avg_ms"))
        cpu_busy = _opt_float(summary.get("cpu_busy_avg_ms"))
        gpu_util_avg = _opt_float(summary.get("gpu_util_avg_pct"))
        gpu_util_p95 = _opt_float(summary.get("gpu_util_p95_pct"))
        cpu_util_avg = _opt_float(summary.get("cpu_util_avg_pct"))
        cpu_freq_avg = _opt_float(summary.get("cpu_freq_avg_pct"))
        cpu_freq_peak = _opt_float(summary.get("cpu_freq_peak_pct"))
        ram_peak = _opt_float(summary.get("ram_peak_mb"))
        ram_avg = _opt_float(summary.get("ram_avg_mb"))
        ceiling_mb = _opt_float(summary.get("dual_channel_ceiling_mb"))
        flex_breaches = int(summary.get("flex_mode_breaches") or 0)
        temp_peak = _opt_float(summary.get("temp_peak_c"))
        temp_static = bool(summary.get("thermal_sensor_static", False))
        pkg_watts_avg = _opt_float(summary.get("pkg_watts_avg"))
        pkg_watts_peak = _opt_float(summary.get("pkg_watts_peak"))
        cpu_watts_avg = _opt_float(summary.get("cpu_watts_avg"))
        igpu_watts_avg = _opt_float(summary.get("igpu_watts_avg"))
        shared_vram_peak_mb = _opt_float(summary.get("shared_vram_peak_mb"))
        tool_ram_avg = _opt_float(summary.get("tool_ram_avg_mb"))
        tool_cpu_avg = _opt_float(summary.get("tool_cpu_avg_pct"))

        thermal_idx = _opt_float(summary.get("thermal_load_index"))
        thermal_state = summary.get("thermal_state")
        if thermal_idx is None or not thermal_state:
            thermal_idx, thermal_state = compute_thermal_load(
                gpu_util_pct=gpu_util_p95 if gpu_util_p95 is not None else gpu_util_avg,
                gpu_busy_ms=gpu_busy,
                cpu_util_pct=cpu_util_avg,
                cpu_freq_pct=cpu_freq_avg,
                temp_c=temp_peak,
                temp_static=temp_static,
                pkg_watts=pkg_watts_avg,
            )

        gpu_saturated = (
            (gpu_util_p95 is not None and gpu_util_p95 >= 90.0)
            or (gpu_util_avg is not None and gpu_util_avg >= 82.0)
            or (gpu_busy is not None and gpu_busy >= 25.0)
            or (game_fps is not None and game_fps < 35.0 and (gpu_util_avg or 0.0) >= 70.0)
        )
        flex_breached = flex_breaches > 0 or (
            ram_peak is not None and ceiling_mb is not None and ram_peak > ceiling_mb
        )
        cpu_bound = (not gpu_saturated) and (
            (cpu_util_avg is not None and cpu_util_avg >= 85.0)
            or (
                cpu_busy is not None
                and gpu_busy is not None
                and cpu_busy > gpu_busy * 1.35
                and (gpu_util_avg is None or gpu_util_avg < 75.0)
            )
        )

        if gpu_saturated and flex_breached:
            bottleneck = "FLEX_MODE_RAM_AND_GPU"
        elif gpu_saturated:
            bottleneck = "GPU_SATURATED"
        elif cpu_bound:
            bottleneck = "CPU_BOUND"
        else:
            bottleneck = "BALANCED"

        findings: list[str] = []
        next_actions: list[str] = []

        if primary_game:
            fps_desc = f"{game_fps:.1f} FPS" if game_fps is not None else "N/D"
            low_desc = f"{game_1pct:.1f} FPS" if game_1pct is not None else "N/D"
            busy_desc = f", GPU busy={gpu_busy:.1f} ms" if gpu_busy is not None else ""
            findings.append(
                f"Juego aislado ({primary_game}): promedio {fps_desc}, 1% low {low_desc}{busy_desc}."
            )

        if gpu_saturated:
            findings.append(
                "La iGPU trabajo saturada "
                f"(GPU util avg={gpu_util_avg}%, p95={gpu_util_p95}%, GPU busy={gpu_busy} ms), "
                "limitando fluidez y elevando la carga termica."
            )
            next_actions.append(
                "Bajar resolucion interna a 1280x720 o 960x540 y usar escalador NIS (1 pase) con tope de FPS estable (30-45 FPS)."
            )

        if flex_breached:
            flex_mode_assessment = (
                f"CRITICO: RAM pico {ram_peak} MB (promedio {ram_avg} MB) supero el techo dual-channel "
                f"de {ceiling_mb} MB ({flex_breaches} muestras en zona single-channel Flex Mode)."
            )
            findings.append(flex_mode_assessment)
            next_actions.append(
                "Cerrar navegadores/IDEs/overlays pesados y bajar calidad de texturas para mantener la RAM debajo de 14.8 GB (zona dual-channel)."
            )
        else:
            flex_mode_assessment = (
                f"SALUDABLE: RAM pico {ram_peak} MB dentro del techo dual-channel ({ceiling_mb} MB, 0 brechas)."
            )

        if cpu_bound:
            findings.append(
                f"Cuello de botella en CPU detectado (cpu_util_avg={cpu_util_avg}%, cpu_busy={cpu_busy} ms)."
            )
            next_actions.append(
                "Reducir densidad de fisicas/NPCs/sombras de CPU y evitar recortar demasiado el boost de CPU."
            )

        if temp_static:
            thermal_assessment = (
                f"Estado termico estimado: {thermal_state} (indice={thermal_idx}/100). "
                f"Sensor ACPI congelado en {temp_peak} C (estatico); estimacion basada en carga real GPU/CPU "
                f"(reducciones automaticas aplicadas: {self.step_down_count})."
            )
            findings.append(
                f"Sensor termico ACPI estatico ({temp_peak} C invariable bajo carga); "
                f"indice termico inferido={thermal_idx}/100 ({thermal_state})."
            )
        else:
            thermal_assessment = (
                f"Estado termico: {thermal_state} (indice={thermal_idx}/100, pico={temp_peak} C, "
                f"reducciones automaticas: {self.step_down_count})."
            )
            if thermal_state in ("CALIENTE", "SATURADO"):
                findings.append(thermal_assessment)

        if cpu_freq_peak is not None and cpu_freq_peak > 100.0:
            findings.append(
                f"Turbo Boost activo hasta {cpu_freq_peak:.1f}% de frecuencia base "
                f"(promedio {cpu_freq_avg:.1f}%), compitiendo por el TDP compartido con la iGPU."
            )

        if pkg_watts_avg is not None or pkg_watts_peak is not None:
            power_parts: list[str] = []
            if pkg_watts_avg is not None and pkg_watts_peak is not None:
                power_parts.append(f"PKG avg={pkg_watts_avg:.1f} W / peak={pkg_watts_peak:.1f} W")
            elif pkg_watts_avg is not None:
                power_parts.append(f"PKG avg={pkg_watts_avg:.1f} W")
            elif pkg_watts_peak is not None:
                power_parts.append(f"PKG peak={pkg_watts_peak:.1f} W")
            if cpu_watts_avg is not None:
                power_parts.append(f"CPU={cpu_watts_avg:.1f} W")
            if igpu_watts_avg is not None:
                power_parts.append(f"iGPU={igpu_watts_avg:.1f} W")
            findings.append(f"Potencia real medida (EMI RAPL): {', '.join(power_parts)}.")

        if shared_vram_peak_mb is not None:
            findings.append(
                f"VRAM compartida pico asignada a la iGPU: {shared_vram_peak_mb:.1f} MB."
            )

        if tool_ram_avg is not None or tool_cpu_avg is not None:
            findings.append(
                f"Overhead propio de igpu-forge: RAM={tool_ram_avg} MB, CPU={tool_cpu_avg}% (telemetria PDH cero-fork)."
            )

        heavy_aaa_saturated = bottleneck in ("GPU_SATURATED", "FLEX_MODE_RAM_AND_GPU") and (
            (game_fps is not None and game_fps < 40.0)
            or (gpu_busy is not None and gpu_busy >= 28.0)
            or thermal_state in ("CALIENTE", "SATURADO")
        )

        if heavy_aaa_saturated:
            recommended_command = "igpu-forge.cmd start --thermal cool --preset heavy"
            next_actions.append(
                "Ejecutar con perfil termico frio y preset pesado: `igpu-forge.cmd start --thermal cool --preset heavy`."
            )
        elif thermal_state in ("CALIENTE", "SATURADO"):
            recommended_command = "igpu-forge.cmd start --thermal cool"
            next_actions.append(
                "Activar perfil termico frio para limitar Turbo Boost y ruido del ventilador: `igpu-forge.cmd start --thermal cool`."
            )
        else:
            recommended_command = "igpu-forge.cmd start"
            if not next_actions:
                next_actions.append(
                    "Perfil equilibrado; mantener configuracion actual o subir un escalon de nitidez si se desea mas detalle."
                )

        if not findings:
            findings.append(
                "Sesion equilibrada sin saturacion critica de iGPU, CPU ni desbordamiento de Flex Mode."
            )

        return {
            "session_id": summary.get("session_id"),
            "profile_id": profile_dict.get("id") if isinstance(profile_dict, dict) else None,
            "primary_game": primary_game,
            "bottleneck": bottleneck,
            "thermal_load_index": thermal_idx,
            "thermal_state": thermal_state,
            "thermal_sensor_static": temp_static,
            "thermal_assessment": thermal_assessment,
            "flex_mode_assessment": flex_mode_assessment,
            "governor_step_downs": self.step_down_count,
            "final_cpu_boost_cap_pct": self.current_boost_cap_pct,
            "final_cpu_boost_cap1_pct": self.current_boost_cap1_pct,
            "final_cpu_freq_max1_mhz": self.current_freq_max1_mhz,
            "final_perf_boost_mode": self.current_perf_boost_mode,
            "findings": findings,
            "next_actions": next_actions,
            "recommended_command": recommended_command,
        }

    def save_diagnosis(self, diagnosis: dict[str, Any], out_path: Path) -> Path:
        """Persist diagnosis JSON cleanly and return its path."""
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(diagnosis, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return target
