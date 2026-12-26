"""Human feedback parser and closed-loop profile tuning engine for igpu-forge."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import unicodedata
from pathlib import Path
from typing import Any


RESOLUTION_LADDER: tuple[tuple[int, int], ...] = (
    (960, 540),
    (1152, 648),
    (1280, 720),
    (1366, 768),
    (1440, 810),
    (1600, 900),
    (1920, 1080),
)

_LINE_PREFIX_MAP: dict[str, tuple[str, ...]] = {
    "fluency": ("fluidez", "fps", "rendimiento", "estabilidad", "frame"),
    "clarity": ("imagen", "nitidez", "claridad", "calidad", "visual", "bordes"),
    "latency": ("latencia", "respuesta", "input", "control", "raton", "teclado"),
    "thermal": ("termica", "temperatura", "calor", "ruido", "ventilador", "temp"),
}

_STUTTER_KEYWORDS = (
    "tiron",
    "tirones",
    "stutter",
    "microstutter",
    "trabon",
    "trabones",
    "congel",
    "salto",
    "saltos",
    "pausa",
    "rasca",
    "inestable",
    "irregular",
)
_LOW_FLUENCY_KEYWORDS = (
    "baja",
    "bajo",
    "lento",
    "lenta",
    "pocos fps",
    "diapositiva",
    "injuga",
    "horrible",
    "va mal",
    "mal",
)
_SMOOTH_KEYWORDS = (
    "fluida",
    "fluido",
    "suave",
    "estable",
    "constante",
    "excelente",
    "perfecta",
    "perfecto",
    "bien",
    "buena",
    "bueno",
)

_OVERSHARP_KEYWORDS = (
    "halo",
    "halos",
    "sobre nitid",
    "sobrenitid",
    "exceso",
    "artificial",
    "ringing",
    "grano",
    "demasiado nitid",
    "muy afilad",
)
_ALIASING_KEYWORDS = (
    "diente",
    "sierra",
    "aliasing",
    "serrucho",
    "pixelad",
    "escalonad",
)
_BLURRY_KEYWORDS = (
    "borrosa",
    "borroso",
    "lavada",
    "lavado",
    "nublada",
    "desenfocad",
    "blur",
    "poca nitidez",
    "blanda",
    "opaca",
)
_SHARP_KEYWORDS = (
    "nitida",
    "nitido",
    "clara",
    "claro",
    "limpia",
    "definida",
    "bien",
    "buena",
)

_SLUGGISH_KEYWORDS = (
    "pesada",
    "pesado",
    "lenta",
    "lento",
    "lag",
    "retraso",
    "tarda",
    "gomosa",
    "gomoso",
    "flotante",
    "torpe",
    "alta",
)
_SNAPPY_KEYWORDS = (
    "rapida",
    "rapido",
    "inmediata",
    "inmediato",
    "directa",
    "reactiva",
    "agil",
    "instantanea",
    "baja",
    "excelente",
)
_NORMAL_LATENCY_KEYWORDS = ("normal", "aceptable", "bien", "ok", "estandar")

_HOT_KEYWORDS = (
    "caliente",
    "calor",
    "arde",
    "hierve",
    "ventilador fuerte",
    "ruido",
    "ruidoso",
    "ruidosa",
    "turbina",
    "fuerte",
    "throttling",
    "alta",
)
_WARM_KEYWORDS = ("tibia", "tibio", "templada", "templado", "moderada", "normal")
_COOL_KEYWORDS = ("fresca", "fresco", "fria", "frio", "silenciosa", "silencioso", "baja", "bien")


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower())
    without_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", without_marks).strip()


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    for kw in keywords:
        if " " in kw:
            if kw in text:
                return True
        else:
            if re.search(rf"\b{re.escape(kw)}", text):
                return True
    return False


def _classify_fluency(segment: str) -> str:
    if not segment:
        return "unknown"
    if _contains_any(segment, _STUTTER_KEYWORDS):
        return "stutter"
    if _contains_any(segment, _LOW_FLUENCY_KEYWORDS):
        return "low"
    if _contains_any(segment, _SMOOTH_KEYWORDS):
        return "smooth"
    return "unknown"


def _classify_clarity(segment: str) -> str:
    if not segment:
        return "unknown"
    if _contains_any(segment, _OVERSHARP_KEYWORDS):
        return "oversharpened"
    if _contains_any(segment, _ALIASING_KEYWORDS):
        return "aliasing"
    if _contains_any(segment, _BLURRY_KEYWORDS):
        return "blurry"
    if _contains_any(segment, _SHARP_KEYWORDS):
        return "sharp"
    return "unknown"


def _classify_latency(segment: str) -> str:
    if not segment:
        return "unknown"
    if _contains_any(segment, _SLUGGISH_KEYWORDS):
        return "sluggish"
    if _contains_any(segment, _SNAPPY_KEYWORDS):
        return "snappy"
    if _contains_any(segment, _NORMAL_LATENCY_KEYWORDS):
        return "normal"
    return "unknown"


def _classify_thermal(segment: str) -> str:
    if not segment:
        return "unknown"
    if _contains_any(segment, _HOT_KEYWORDS):
        return "hot"
    if _contains_any(segment, _WARM_KEYWORDS):
        return "warm"
    if _contains_any(segment, _COOL_KEYWORDS):
        return "cool"
    return "unknown"


def parse_human_feedback(text: str) -> dict[str, Any]:
    """Parse the 4-line Spanish human feedback template or free-form user notes."""
    raw_text = text or ""
    non_empty_lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    assigned: dict[str, str] = {
        "fluency": "",
        "clarity": "",
        "latency": "",
        "thermal": "",
    }
    unmatched_lines: list[str] = []

    for line in non_empty_lines:
        matched_key: str | None = None
        value_part = line
        if ":" in line:
            prefix_raw, rest = line.split(":", 1)
            prefix_norm = _normalize_text(prefix_raw)
            for field_name, prefixes in _LINE_PREFIX_MAP.items():
                if any(p in prefix_norm for p in prefixes):
                    matched_key = field_name
                    value_part = rest.strip()
                    break

        if matched_key is not None and not assigned[matched_key]:
            assigned[matched_key] = value_part
        else:
            unmatched_lines.append(line)

    # Positional fallback for unlabeled 4-line responses.
    field_order = ("fluency", "clarity", "latency", "thermal")
    if len(unmatched_lines) > 1:
        for line in unmatched_lines:
            for field_name in field_order:
                if not assigned[field_name]:
                    assigned[field_name] = line
                    break
    elif len(unmatched_lines) == 1:
        # Single free-form sentence: scan across all dimensions.
        free_norm = _normalize_text(unmatched_lines[0])
        if not assigned["fluency"] and _classify_fluency(free_norm) != "unknown":
            assigned["fluency"] = unmatched_lines[0]
        if not assigned["clarity"] and _classify_clarity(free_norm) != "unknown":
            assigned["clarity"] = unmatched_lines[0]
        if not assigned["latency"] and _classify_latency(free_norm) != "unknown":
            assigned["latency"] = unmatched_lines[0]
        if not assigned["thermal"] and _classify_thermal(free_norm) != "unknown":
            assigned["thermal"] = unmatched_lines[0]

    fluency = _classify_fluency(_normalize_text(assigned["fluency"]))
    clarity = _classify_clarity(_normalize_text(assigned["clarity"]))
    latency = _classify_latency(_normalize_text(assigned["latency"]))
    thermal = _classify_thermal(_normalize_text(assigned["thermal"]))

    return {
        "fluency": fluency,
        "clarity": clarity,
        "latency": latency,
        "thermal": thermal,
        "lines": assigned,
        "raw_text": raw_text,
    }


def _get_render_resolution(profile: dict[str, Any]) -> tuple[int, int]:
    for key in ("render", "default_render", "window"):
        block = profile.get(key)
        if isinstance(block, dict) and "width" in block and "height" in block:
            try:
                return int(block["width"]), int(block["height"])
            except (TypeError, ValueError):
                pass
    if "render_width" in profile and "render_height" in profile:
        try:
            return int(profile["render_width"]), int(profile["render_height"])
        except (TypeError, ValueError):
            pass
    internal_res = profile.get("internal_resolution")
    if isinstance(internal_res, str) and "x" in internal_res.lower():
        parts = internal_res.lower().split("x", 1)
        try:
            return int(parts[0]), int(parts[1])
        except ValueError:
            pass
    return 1366, 768


def _set_render_resolution(profile: dict[str, Any], width: int, height: int) -> None:
    updated = False
    for key in ("render", "default_render", "window"):
        block = profile.get(key)
        if isinstance(block, dict) and "width" in block and "height" in block:
            block["width"] = width
            block["height"] = height
            updated = True
    if "render_width" in profile and "render_height" in profile:
        profile["render_width"] = width
        profile["render_height"] = height
        updated = True
    if "internal_resolution" in profile:
        profile["internal_resolution"] = f"{width}x{height}"
        updated = True
    if not updated:
        profile.setdefault("render", {})
        profile["render"]["width"] = width
        profile["render"]["height"] = height


def _get_target_resolution(profile: dict[str, Any]) -> tuple[int, int]:
    block = profile.get("target_display")
    if isinstance(block, dict) and "width" in block and "height" in block:
        try:
            return int(block["width"]), int(block["height"])
        except (TypeError, ValueError):
            pass
    return 1920, 1080


def _step_resolution(
    width: int,
    height: int,
    delta: int,
    max_width: int,
    max_height: int,
) -> tuple[int, int]:
    allowed = [
        res for res in RESOLUTION_LADDER if res[0] <= max_width and res[1] <= max_height
    ]
    if not allowed:
        return width, height

    current_pixels = width * height
    nearest_idx = min(
        range(len(allowed)),
        key=lambda i: abs(allowed[i][0] * allowed[i][1] - current_pixels),
    )
    target_idx = max(0, min(len(allowed) - 1, nearest_idx + delta))
    return allowed[target_idx]


def _get_upscaler_settings(profile: dict[str, Any]) -> tuple[str, float, bool]:
    upscaler = profile.get("upscaler")
    if isinstance(upscaler, dict):
        mode = str(upscaler.get("scale_mode", "fsr1")).lower()
        sharpness = float(upscaler.get("sharpness", 0.45))
        vsync = bool(upscaler.get("vsync", True))
        return mode, sharpness, vsync
    mode = str(profile.get("scale_mode", profile.get("scaler_backend", "fsr1"))).lower()
    sharpness = float(profile.get("rcas_sharpness", profile.get("sharpness", 0.45)))
    vsync = bool(profile.get("vsync", True))
    return mode, sharpness, vsync


def _set_upscaler_settings(
    profile: dict[str, Any],
    *,
    scale_mode: str | None = None,
    sharpness: float | None = None,
    vsync: bool | None = None,
) -> None:
    if isinstance(profile.get("upscaler"), dict):
        upscaler = profile["upscaler"]
        if scale_mode is not None:
            upscaler["scale_mode"] = scale_mode
        if sharpness is not None:
            upscaler["sharpness"] = round(max(0.0, min(1.0, sharpness)), 2)
        if vsync is not None:
            upscaler["vsync"] = vsync
        return

    if "scale_mode" in profile or "rcas_sharpness" in profile or "sharpness" in profile:
        if scale_mode is not None:
            profile["scale_mode"] = scale_mode
        if sharpness is not None:
            key = "rcas_sharpness" if "rcas_sharpness" in profile else "sharpness"
            profile[key] = round(max(0.0, min(1.0, sharpness)), 2)
        if vsync is not None:
            profile["vsync"] = vsync
        return

    upscaler = profile.setdefault("upscaler", {})
    if scale_mode is not None:
        upscaler["scale_mode"] = scale_mode
    if sharpness is not None:
        upscaler["sharpness"] = round(max(0.0, min(1.0, sharpness)), 2)
    if vsync is not None:
        upscaler["vsync"] = vsync


def _get_fps_cap(profile: dict[str, Any]) -> int | None:
    fp = profile.get("frame_pacing")
    if isinstance(fp, dict):
        for key in ("fps_cap", "fps_cap_60hz"):
            if fp.get(key) is not None:
                try:
                    return int(fp[key])
                except (TypeError, ValueError):
                    pass
    if profile.get("fps_cap") is not None:
        try:
            return int(profile["fps_cap"])
        except (TypeError, ValueError):
            pass
    return None


def _set_fps_cap(profile: dict[str, Any], value: int) -> None:
    clamped = max(30, min(120, int(value)))
    fp = profile.get("frame_pacing")
    if isinstance(fp, dict):
        if "fps_cap" in fp or "fps_cap_60hz" not in fp:
            fp["fps_cap"] = clamped
        if "fps_cap_60hz" in fp:
            fp["fps_cap_60hz"] = clamped
        return
    if "fps_cap" in profile:
        profile["fps_cap"] = clamped
        return
    profile.setdefault("frame_pacing", {})["fps_cap"] = clamped


def _get_cpu_boost_cap(profile: dict[str, Any]) -> int:
    tuning = profile.get("system_tuning")
    if isinstance(tuning, dict) and tuning.get("cpu_boost_cap_pct") is not None:
        try:
            return int(tuning["cpu_boost_cap_pct"])
        except (TypeError, ValueError):
            pass
    if profile.get("cpu_boost_cap_pct") is not None:
        try:
            return int(profile["cpu_boost_cap_pct"])
        except (TypeError, ValueError):
            pass
    return 95


def _set_cpu_boost_cap(profile: dict[str, Any], value: int) -> None:
    clamped = max(70, min(100, int(value)))
    if isinstance(profile.get("system_tuning"), dict):
        profile["system_tuning"]["cpu_boost_cap_pct"] = clamped
    elif "cpu_boost_cap_pct" in profile:
        profile["cpu_boost_cap_pct"] = clamped
    else:
        profile.setdefault("system_tuning", {})["cpu_boost_cap_pct"] = clamped


def _get_working_set_budget(profile: dict[str, Any]) -> int | None:
    tuning = profile.get("system_tuning")
    if isinstance(tuning, dict) and tuning.get("working_set_budget_mb") is not None:
        try:
            return int(tuning["working_set_budget_mb"])
        except (TypeError, ValueError):
            pass
    if profile.get("working_set_budget_mb") is not None:
        try:
            return int(profile["working_set_budget_mb"])
        except (TypeError, ValueError):
            pass
    return None


def _set_working_set_budget(profile: dict[str, Any], value: int) -> None:
    clamped = max(8192, int(value))
    if isinstance(profile.get("system_tuning"), dict):
        profile["system_tuning"]["working_set_budget_mb"] = clamped
        profile["system_tuning"]["flex_mode_aware"] = True
    elif "working_set_budget_mb" in profile:
        profile["working_set_budget_mb"] = clamped
    else:
        tuning = profile.setdefault("system_tuning", {})
        tuning["working_set_budget_mb"] = clamped
        tuning["flex_mode_aware"] = True


def _add_note(profile: dict[str, Any], note: str) -> None:
    if isinstance(profile.get("notes"), list):
        if note not in profile["notes"]:
            profile["notes"].append(note)


def analyze_and_tune(
    feedback_data: dict[str, Any],
    session_summary: dict[str, Any] | None,
    current_profile: dict[str, Any],
    feedback_dir: Path,
) -> dict[str, Any]:
    """Correlate human feedback with telemetry metrics and produce a tuned profile override."""
    summary = session_summary if isinstance(session_summary, dict) else {}
    next_profile = copy.deepcopy(current_profile)

    fluency = str(feedback_data.get("fluency", "unknown"))
    clarity = str(feedback_data.get("clarity", "unknown"))
    latency = str(feedback_data.get("latency", "unknown"))
    thermal = str(feedback_data.get("thermal", "unknown"))

    fps_avg = (
        summary.get("game_fps_avg")
        if summary.get("game_fps_avg") is not None
        else summary.get("fps_avg")
    )
    fps_1pct = (
        summary.get("game_fps_1pct_low")
        if summary.get("game_fps_1pct_low") is not None
        else summary.get("fps_1pct_low")
    )
    stutter_frames = int(summary.get("stutter_frames") or 0)
    display_latency = (
        summary.get("game_display_latency_avg_ms")
        if summary.get("game_display_latency_avg_ms") is not None
        else summary.get("display_latency_avg_ms")
    )
    gpu_util = summary.get("gpu_util_avg_pct")
    gpu_util_p95 = summary.get("gpu_util_p95_pct")
    ram_peak = summary.get("ram_peak_mb")
    ceiling_mb = summary.get("dual_channel_ceiling_mb")
    flex_breaches = int(summary.get("flex_mode_breaches") or 0)
    temp_peak = summary.get("temp_peak_c")
    thermal_sensor_static = bool(summary.get("thermal_sensor_static", False))
    thermal_load_index = summary.get("thermal_load_index")
    thermal_state = str(summary.get("thermal_state") or "").upper()
    primary_game = summary.get("primary_game")

    cur_w, cur_h = _get_render_resolution(next_profile)
    max_w, max_h = _get_target_resolution(next_profile)
    scale_mode, sharpness, vsync = _get_upscaler_settings(next_profile)
    fps_cap = _get_fps_cap(next_profile)
    cpu_boost_cap = _get_cpu_boost_cap(next_profile)
    ws_budget = _get_working_set_budget(next_profile)

    hypotheses: list[str] = []
    adjustments: list[dict[str, Any]] = []
    resolution_lowered = False

    # 1. Fluency / stutter vs Flex Mode RAM spillover
    ram_near_ceiling = (
        ram_peak is not None
        and ceiling_mb is not None
        and float(ram_peak) > (float(ceiling_mb) - 1536.0)
    )
    has_flex_issue = flex_breaches > 0 or ram_near_ceiling
    has_fluency_issue = fluency in ("stutter", "low") or stutter_frames >= 5

    if has_flex_issue and (fluency in ("stutter", "low") or stutter_frames > 0 or flex_breaches >= 5):
        hypotheses.append(
            "Tirones o perdida de ancho de banda correlacionados con desbordamiento de la zona dual-channel "
            f"(flex_mode_breaches={flex_breaches}, ram_peak_mb={ram_peak}): "
            "el sistema invade el segmento single-channel y recorta a la mitad el ancho de banda de la iGPU."
        )
        base_budget = ws_budget if ws_budget is not None else int((ceiling_mb or 16384) - 1536)
        new_budget = max(8192, base_budget - 1024)
        _set_working_set_budget(next_profile, new_budget)
        adjustments.append(
            {
                "parameter": "system_tuning.working_set_budget_mb",
                "from": ws_budget,
                "to": new_budget,
                "reason": "Mantener el uso de RAM dentro de la zona dual-channel (Flex Mode seguro).",
            }
        )
        _add_note(
            next_profile,
            "Cerrar navegador/apps en segundo plano y bajar texturas un escalon para evitar salir de dual-channel.",
        )

    if has_fluency_issue:
        unstable_1pct = (
            fps_avg is not None
            and fps_1pct is not None
            and float(fps_avg) > 0
            and float(fps_1pct) < 0.72 * float(fps_avg)
        )
        gpu_saturated = gpu_util is not None and float(gpu_util) >= 94.0

        if not has_flex_issue or stutter_frames > 0 or fluency == "low" or gpu_saturated:
            if not has_flex_issue:
                hypotheses.append(
                    "Fluidez irregular o tirones por saturacion de la iGPU o frame pacing inestable "
                    f"(fps_avg={fps_avg}, fps_1pct_low={fps_1pct}, stutter_frames={stutter_frames}, gpu_util={gpu_util}%)."
                )
            new_w, new_h = _step_resolution(cur_w, cur_h, -1, max_w, max_h)
            if (new_w, new_h) != (cur_w, cur_h):
                _set_render_resolution(next_profile, new_w, new_h)
                adjustments.append(
                    {
                        "parameter": "render_resolution",
                        "from": f"{cur_w}x{cur_h}",
                        "to": f"{new_w}x{new_h}",
                        "reason": "Reducir carga de pixeles en iGPU para elevar el 1% low y eliminar tirones.",
                    }
                )
                cur_w, cur_h = new_w, new_h
                resolution_lowered = True

            if unstable_1pct or fluency == "low" or gpu_saturated:
                target_cap = fps_cap or 60
                if fps_1pct is not None and float(fps_1pct) < 42.0:
                    new_cap = 30 if target_cap > 40 else max(30, target_cap - 5)
                elif fps_cap is None or fps_cap >= 60:
                    new_cap = 45 if (fps_avg is not None and float(fps_avg) < 55.0) else 58
                else:
                    new_cap = max(30, fps_cap - 5)
                if new_cap != fps_cap:
                    _set_fps_cap(next_profile, new_cap)
                    adjustments.append(
                        {
                            "parameter": "frame_pacing.fps_cap",
                            "from": fps_cap,
                            "to": new_cap,
                            "reason": "Fijar techo de FPS alcanzable para estabilizar frametimes.",
                        }
                    )
                    fps_cap = new_cap

    # 2. Latency / responsiveness
    high_display_latency = display_latency is not None and float(display_latency) >= 35.0
    if latency == "sluggish" or high_display_latency:
        gpu_near_max = gpu_util is not None and float(gpu_util) >= 95.0
        if scale_mode == "fsr1":
            hypotheses.append(
                "Latencia percibida pesada con FSR 1.0 (doble pase EASU+RCAS) "
                f"(display_latency_avg_ms={display_latency}, gpu_util={gpu_util}%): "
                "cambiar a NIS de 1 pase y evitar saturacion al 99% de GPU reduce la cola de render."
            )
            new_sharp = min(sharpness, 0.35)
            _set_upscaler_settings(
                next_profile,
                scale_mode="nis",
                sharpness=new_sharp,
                vsync=False if vsync else None,
            )
            adjustments.append(
                {
                    "parameter": "upscaler.scale_mode",
                    "from": scale_mode,
                    "to": "nis",
                    "reason": "NIS usa un solo pase con menor latencia de escalado que FSR 1.0.",
                }
            )
            scale_mode = "nis"
            if new_sharp != sharpness:
                adjustments.append(
                    {
                        "parameter": "upscaler.sharpness",
                        "from": round(sharpness, 2),
                        "to": round(new_sharp, 2),
                        "reason": "Ajustar nitidez al preset equilibrado de NIS.",
                    }
                )
                sharpness = new_sharp
            if vsync:
                adjustments.append(
                    {
                        "parameter": "upscaler.vsync",
                        "from": True,
                        "to": False,
                        "reason": "Desactivar V-Sync del escalador para reducir latencia de presentacion.",
                    }
                )
                vsync = False
        else:
            hypotheses.append(
                "Latencia de respuesta elevada por cola de render/GPU saturada "
                f"(display_latency_avg_ms={display_latency}, gpu_util={gpu_util}%)."
            )
            if vsync:
                _set_upscaler_settings(next_profile, vsync=False)
                adjustments.append(
                    {
                        "parameter": "upscaler.vsync",
                        "from": True,
                        "to": False,
                        "reason": "Evitar espera de V-Sync adicional en el escalador.",
                    }
                )
                vsync = False

        if gpu_near_max or fps_cap is None or fps_cap >= 60:
            if fps_avg is not None and float(fps_avg) > 35.0:
                recommended_cap = max(30, min(58, int(round(float(fps_avg) * 0.9))))
            else:
                recommended_cap = 55 if (fps_cap is None or fps_cap >= 60) else max(30, fps_cap - 5)
            if recommended_cap != fps_cap:
                _set_fps_cap(next_profile, recommended_cap)
                adjustments.append(
                    {
                        "parameter": "frame_pacing.fps_cap",
                        "from": fps_cap,
                        "to": recommended_cap,
                        "reason": "Mantener la iGPU por debajo del 99% para eliminar la cola de input lag.",
                    }
                )
                fps_cap = recommended_cap

    # 3. Clarity: blurry / oversharpened / aliasing
    if clarity == "blurry":
        has_gpu_headroom = (
            not resolution_lowered
            and not has_fluency_issue
            and (gpu_util is None or float(gpu_util) < 88.0)
        )
        hypotheses.append(
            "Imagen percibida borrosa: resolucion interna baja para escalado a "
            f"{max_w}x{max_h} o nitidez RCAS insuficiente (actual={sharpness:.2f})."
        )
        if has_gpu_headroom:
            new_w, new_h = _step_resolution(cur_w, cur_h, +1, max_w, max_h)
            if (new_w, new_h) != (cur_w, cur_h):
                _set_render_resolution(next_profile, new_w, new_h)
                adjustments.append(
                    {
                        "parameter": "render_resolution",
                        "from": f"{cur_w}x{cur_h}",
                        "to": f"{new_w}x{new_h}",
                        "reason": "Subir un escalon de resolucion interna aprovechando margen de GPU.",
                    }
                )
                cur_w, cur_h = new_w, new_h

        new_sharp = round(min(1.0, sharpness + 0.10), 2)
        if new_sharp != round(sharpness, 2):
            _set_upscaler_settings(next_profile, sharpness=new_sharp)
            adjustments.append(
                {
                    "parameter": "upscaler.sharpness",
                    "from": round(sharpness, 2),
                    "to": new_sharp,
                    "reason": "Incrementar RCAS +0.10 para recuperar nitidez tras el escalado.",
                }
            )
            sharpness = new_sharp

    elif clarity == "oversharpened":
        hypotheses.append(
            "Halos o exceso de nitidez detectados: el filtro RCAS actual "
            f"({sharpness:.2f}) introduce artefactos de ringing en bordes de alto contraste."
        )
        new_sharp = round(max(0.0, sharpness - 0.15), 2)
        if new_sharp != round(sharpness, 2):
            _set_upscaler_settings(next_profile, sharpness=new_sharp)
            adjustments.append(
                {
                    "parameter": "upscaler.sharpness",
                    "from": round(sharpness, 2),
                    "to": new_sharp,
                    "reason": "Reducir RCAS -0.15 para eliminar halos y artefactos de borde.",
                }
            )
            sharpness = new_sharp

    elif clarity == "aliasing":
        hypotheses.append(
            "Dientes de sierra visibles: baja densidad de pixeles en bordes diagonales "
            "o nitidez excesiva acentuando el aliasing."
        )
        new_sharp = round(max(0.0, sharpness - 0.10), 2)
        if new_sharp != round(sharpness, 2):
            _set_upscaler_settings(next_profile, sharpness=new_sharp)
            adjustments.append(
                {
                    "parameter": "upscaler.sharpness",
                    "from": round(sharpness, 2),
                    "to": new_sharp,
                    "reason": "Suavizar RCAS -0.10 para no acentuar dientes de sierra.",
                }
            )
            sharpness = new_sharp
        if not resolution_lowered and not has_fluency_issue and (gpu_util is None or float(gpu_util) < 88.0):
            new_w, new_h = _step_resolution(cur_w, cur_h, +1, max_w, max_h)
            if (new_w, new_h) != (cur_w, cur_h):
                _set_render_resolution(next_profile, new_w, new_h)
                adjustments.append(
                    {
                        "parameter": "render_resolution",
                        "from": f"{cur_w}x{cur_h}",
                        "to": f"{new_w}x{new_h}",
                        "reason": "Aumentar resolucion interna un escalon para reducir aliasing.",
                    }
                )
                cur_w, cur_h = new_w, new_h

    # 4. Thermal / acoustic headroom (real temp or thermal_load_index when ACPI is static)
    high_temp = (
        temp_peak is not None
        and not thermal_sensor_static
        and float(temp_peak) >= 85.0
    )
    high_thermal_load = (
        (thermal_load_index is not None and float(thermal_load_index) >= 75.0)
        or thermal_state in ("CALIENTE", "SATURADO")
    )
    heavy_game_load = (
        (fps_avg is not None and float(fps_avg) < 40.0)
        or (gpu_util_p95 is not None and float(gpu_util_p95) >= 92.0)
        or (gpu_util is not None and float(gpu_util) >= 88.0)
        or thermal_state == "SATURADO"
    )
    recommended_flags: list[str] = []

    if thermal == "hot" or high_temp or high_thermal_load:
        thermal_detail = (
            f"thermal_load_index={thermal_load_index}, thermal_state={thermal_state or 'N/D'}"
            if (thermal_sensor_static or thermal_load_index is not None)
            else f"temp_peak_c={temp_peak}"
        )
        hypotheses.append(
            "Temperatura, carga termica o ruido de ventilador elevados por TDP compartido CPU+iGPU "
            f"({thermal_detail}): recortar el boost de CPU, usar `--thermal cool` y escalado NIS "
            "libera margen termico para la iGPU."
        )
        recommended_flags.append("--thermal cool")
        new_cpu_cap = max(70, cpu_boost_cap - 5)
        if new_cpu_cap != cpu_boost_cap:
            _set_cpu_boost_cap(next_profile, new_cpu_cap)
            adjustments.append(
                {
                    "parameter": "system_tuning.cpu_boost_cap_pct",
                    "from": cpu_boost_cap,
                    "to": new_cpu_cap,
                    "reason": "Reducir cpu_boost_cap_pct en 5% para bajar TDP compartido y ruido de ventilador.",
                }
            )
            cpu_boost_cap = new_cpu_cap

        if isinstance(next_profile.get("system_tuning"), dict) and (
            thermal == "hot" or thermal_state == "SATURADO"
        ):
            prev_boost_mode = next_profile["system_tuning"].get("perf_boost_mode")
            if prev_boost_mode != 0:
                next_profile["system_tuning"]["perf_boost_mode"] = 0
                adjustments.append(
                    {
                        "parameter": "system_tuning.perf_boost_mode",
                        "from": prev_boost_mode,
                        "to": 0,
                        "reason": "Desactivar Turbo Boost agresivo (--thermal cool) para reducir calor y ventilador.",
                    }
                )

        if scale_mode == "fsr1" and (thermal == "hot" or thermal_state == "SATURADO"):
            new_sharp = min(sharpness, 0.35)
            _set_upscaler_settings(next_profile, scale_mode="nis", sharpness=new_sharp)
            adjustments.append(
                {
                    "parameter": "upscaler.scale_mode",
                    "from": scale_mode,
                    "to": "nis",
                    "reason": "Cambiar FSR 1.0 (2 pases) a NIS (1 pase) para reducir carga termica de la iGPU.",
                }
            )
            scale_mode = "nis"
            sharpness = new_sharp

        _add_note(
            next_profile,
            "Usar `--thermal cool` y escalador NIS (1 pase) para mantener la laptop mas fresca y silenciosa.",
        )

        if heavy_game_load:
            recommended_flags.append("--preset heavy")
            game_label = f" ({primary_game})" if primary_game else ""
            hypotheses.append(
                f"Juego exigente con carga pesada{game_label} "
                f"(game_fps_avg={fps_avg}, gpu_util={gpu_util}%, thermal_state={thermal_state or 'N/D'}): "
                "se recomienda ejecutar con `--thermal cool --preset heavy`."
            )
            _add_note(
                next_profile,
                "Para juegos AAA pesados saturados usar: `igpu-forge.cmd start --thermal cool --preset heavy`.",
            )

    recommended_command = (
        "igpu-forge.cmd start " + " ".join(recommended_flags)
        if recommended_flags
        else "igpu-forge.cmd start"
    )

    if not hypotheses:
        hypotheses.append(
            "La sesion muestra equilibrio saludable entre fluidez, nitidez, latencia y termica; "
            "no se requieren cambios agresivos al perfil actual."
        )

    feedback_path = Path(feedback_dir)
    feedback_path.mkdir(parents=True, exist_ok=True)
    now_utc = dt.datetime.now(dt.timezone.utc)
    timestamp = now_utc.strftime("%Y%m%dT%H%M%SZ")
    report_file = feedback_path / f"feedback_{timestamp}.json"
    suffix = 1
    while report_file.exists():
        report_file = feedback_path / f"feedback_{timestamp}_{suffix}.json"
        suffix += 1

    result: dict[str, Any] = {
        "timestamp": timestamp,
        "feedback": feedback_data,
        "telemetry_summary": summary or None,
        "hypotheses": hypotheses,
        "recommended_adjustments": adjustments,
        "recommended_command": recommended_command,
        "next_profile_override": next_profile,
        "report_path": str(report_file),
    }

    report_file.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return result
