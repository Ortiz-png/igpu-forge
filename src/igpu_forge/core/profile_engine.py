"""Motor de seleccion y resolucion de perfiles de hardware, modo termico y juego."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from igpu_forge.core.models import HardwareProfile, MonitorInfo, ResolvedProfile

VALID_SCALE_MODES = ("sgsr", "fsr1", "nis", "cas", "lanczos")
VALID_THERMAL_MODES = ("screen-safe", "cool", "tdp-gpu", "smart", "balanced", "perf")
VALID_PRESETS = ("heavy", "max")
PRESET_TO_GAME_PROFILE = {
    "heavy": "heavy-3d-cool",
    "max": "max-visual-native",
}
HIGH_APU_KEYWORDS = ("780m", "880m", "890m", "arc", "xe-lpg", "radeon 7", "radeon 8")


def load_json_profiles(directory: Path) -> dict[str, dict[str, Any]]:
    """Carga todos los perfiles JSON (excluyendo _schema.json) de un directorio."""
    profiles: dict[str, dict[str, Any]] = {}
    if not directory.exists():
        return profiles
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("_"):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        profile_id = str(data.get("id") or path.stem)
        profiles[profile_id] = data
    return profiles


def select_hardware_profile_id(hw: HardwareProfile) -> str:
    """Selecciona el perfil de hardware optimo segun iGPU, RAM y topologia Flex Mode."""
    gpu_name = (hw.igpu.name or "").lower()
    is_modern_high_apu = any(keyword in gpu_name for keyword in HIGH_APU_KEYWORDS)

    if hw.flex_mode and hw.total_ram_mb >= 16384:
        return "mid-24gb-flex"

    if hw.total_ram_mb <= 12288 or hw.memory_topology == "single-channel":
        return "entry-low-vram"

    if is_modern_high_apu or (hw.total_ram_mb >= 30000 and not hw.flex_mode):
        return "high-modern-apu"

    if hw.total_ram_mb >= 16384:
        return "mid-24gb-flex"

    return "entry-low-vram"


def compute_dual_channel_ceiling(hw: HardwareProfile, rule: str) -> float | None:
    """Aplica la regla de techo Dual-Channel (ej. 2x_smallest_dimm para Flex Mode)."""
    if rule == "2x_smallest_dimm" and len(hw.dimms) >= 2:
        caps = [d.capacity_mb for d in hw.dimms if d.capacity_mb > 0]
        if len(caps) >= 2:
            return float(min(caps) * 2)
    if hw.dual_channel_ceiling_mb is not None and hw.dual_channel_ceiling_mb > 0:
        return float(hw.dual_channel_ceiling_mb)
    return None


def resolve_fps_cap(frame_pacing: dict[str, Any], monitor: MonitorInfo) -> tuple[int, list[str]]:
    """Calcula un limite de FPS libre de judder segun la tasa de refresco del monitor."""
    notes: list[str] = []
    high_refresh_or_vrr = monitor.refresh_rate_hz >= 120 or monitor.vrr_supported

    if high_refresh_or_vrr:
        cap = int(frame_pacing.get("fps_cap_high_refresh", 60))
        return cap, notes

    cap = int(frame_pacing.get("fps_cap_60hz", 60))
    allow_40_only_high = bool(frame_pacing.get("allow_40fps_only_high_refresh_or_vrr", True))
    if allow_40_only_high and cap == 40:
        cap = int(frame_pacing.get("fps_cap_60hz_alt", 30))
        notes.append("40 FPS deshabilitado en monitor 60 Hz fijo para evitar judder; ajustado a divisor entero.")
    return cap, notes


class ProfileEngine:
    """Resuelve el perfil efectivo combinando hardware, modo termico, receta de juego y overrides CLI."""

    def __init__(self, profiles_root: Path) -> None:
        self.profiles_root = profiles_root
        self.hardware_dir = profiles_root / "hardware"
        self.games_dir = profiles_root / "games"

    def list_hardware_profiles(self) -> dict[str, dict[str, Any]]:
        return load_json_profiles(self.hardware_dir)

    def list_game_profiles(self) -> dict[str, dict[str, Any]]:
        return load_json_profiles(self.games_dir)

    def resolve(
        self,
        hw: HardwareProfile,
        profile_id: str | None = None,
        game_profile_id: str | None = None,
        scale_mode_override: str | None = None,
        sharpness_override: float | None = None,
        thermal_mode: str = "cool",
        fps_cap_override: int | None = None,
        preset: str | None = None,
    ) -> ResolvedProfile:
        hw_profiles = self.list_hardware_profiles()
        if not hw_profiles:
            raise FileNotFoundError(f"No se encontraron perfiles de hardware en {self.hardware_dir}")

        chosen_id = profile_id or select_hardware_profile_id(hw)
        if chosen_id not in hw_profiles:
            available = ", ".join(sorted(hw_profiles.keys()))
            raise KeyError(f"Perfil de hardware '{chosen_id}' no encontrado. Disponibles: {available}")

        thermal_clean = (thermal_mode or "cool").strip().lower()
        if thermal_clean not in VALID_THERMAL_MODES:
            raise ValueError(
                f"thermal_mode invalido '{thermal_clean}'. Validos: {', '.join(VALID_THERMAL_MODES)}"
            )

        effective_game_profile_id = game_profile_id
        if preset is not None:
            preset_clean = preset.strip().lower()
            if preset_clean not in PRESET_TO_GAME_PROFILE:
                raise ValueError(
                    f"preset invalido '{preset_clean}'. Validos: {', '.join(VALID_PRESETS)}"
                )
            if not effective_game_profile_id:
                effective_game_profile_id = PRESET_TO_GAME_PROFILE[preset_clean]

        raw_hw = hw_profiles[chosen_id]
        upscaler_cfg = dict(raw_hw.get("upscaler") or {})
        frame_cfg = dict(raw_hw.get("frame_pacing") or {})
        sys_cfg = dict(raw_hw.get("system_tuning") or {})
        render_cfg = dict(raw_hw.get("default_render") or {"width": 1280, "height": 720})
        target_cfg = dict(raw_hw.get("target_display") or {"width": hw.monitor.width, "height": hw.monitor.height})

        scale_mode = str(upscaler_cfg.get("scale_mode") or "nis").lower()
        sharpness = float(upscaler_cfg.get("sharpness", 0.35))
        hotkey = str(upscaler_cfg.get("hotkey") or "Alt+Shift+A")
        vsync = bool(upscaler_cfg.get("vsync", True))
        render_w = int(render_cfg.get("width", 1280))
        render_h = int(render_cfg.get("height", 720))

        cpu_boost_cap_pct = int(sys_cfg.get("cpu_boost_cap_pct", 80))
        cpu_boost_cap1_pct = (
            int(sys_cfg["cpu_boost_cap1_pct"]) if sys_cfg.get("cpu_boost_cap1_pct") is not None else None
        )
        perf_boost_mode = int(sys_cfg.get("perf_boost_mode", 0))
        cpu_freq_max_mhz = int(sys_cfg.get("cpu_freq_max_mhz", 2300))
        cpu_freq_max1_mhz = int(sys_cfg.get("cpu_freq_max1_mhz", 0))
        perf_epp = int(sys_cfg["perf_epp"]) if sys_cfg.get("perf_epp") is not None else None
        perf_epp1 = int(sys_cfg["perf_epp1"]) if sys_cfg.get("perf_epp1") is not None else None
        intel_gfx_power = int(sys_cfg.get("intel_gfx_power", 1))
        power_overlay: str | None = str(sys_cfg["power_overlay"]).strip().lower() if sys_cfg.get("power_overlay") else None
        target_pkg_watts: float | None = (
            float(sys_cfg["target_pkg_watts"]) if sys_cfg.get("target_pkg_watts") is not None else None
        )
        frame_rate_limiter_enabled = bool(thermal_clean in ("cool", "screen-safe"))

        # Aplicar bloque thermal_modes del perfil de hardware si existe
        thermal_modes_cfg = raw_hw.get("thermal_modes") or {}
        t_cfg = thermal_modes_cfg.get(thermal_clean) or {}
        if t_cfg:
            if t_cfg.get("power_overlay") is not None:
                power_overlay = str(t_cfg["power_overlay"]).strip().lower() or None
            if t_cfg.get("perf_boost_mode") is not None:
                perf_boost_mode = int(t_cfg["perf_boost_mode"])
            if t_cfg.get("cpu_boost_cap_pct") is not None:
                cpu_boost_cap_pct = int(t_cfg["cpu_boost_cap_pct"])
            if t_cfg.get("cpu_boost_cap1_pct") is not None:
                cpu_boost_cap1_pct = int(t_cfg["cpu_boost_cap1_pct"])
            if t_cfg.get("cpu_freq_max_mhz") is not None:
                cpu_freq_max_mhz = int(t_cfg["cpu_freq_max_mhz"])
            if t_cfg.get("cpu_freq_max1_mhz") is not None:
                cpu_freq_max1_mhz = int(t_cfg["cpu_freq_max1_mhz"])
            if t_cfg.get("perf_epp") is not None:
                perf_epp = int(t_cfg["perf_epp"])
            if t_cfg.get("perf_epp1") is not None:
                perf_epp1 = int(t_cfg["perf_epp1"])
            if t_cfg.get("intel_gfx_power") is not None:
                intel_gfx_power = int(t_cfg["intel_gfx_power"])
            if t_cfg.get("target_pkg_watts") is not None:
                target_pkg_watts = float(t_cfg["target_pkg_watts"])
            if t_cfg.get("scale_mode"):
                scale_mode = str(t_cfg["scale_mode"]).lower()
            if t_cfg.get("sharpness") is not None:
                sharpness = float(t_cfg["sharpness"])
            if t_cfg.get("frame_rate_limiter_enabled") is not None:
                frame_rate_limiter_enabled = bool(t_cfg["frame_rate_limiter_enabled"])

        notes: list[str] = []
        fps_cap, fps_notes = resolve_fps_cap(frame_cfg, hw.monitor)
        notes.extend(fps_notes)

        resolved_game_id: str | None = None
        if effective_game_profile_id:
            game_profiles = self.list_game_profiles()
            if effective_game_profile_id not in game_profiles:
                raise KeyError(f"Perfil de juego '{effective_game_profile_id}' no encontrado.")
            gprof = game_profiles[effective_game_profile_id]
            resolved_game_id = effective_game_profile_id

            g_win = gprof.get("window") or {}
            if g_win.get("width") and g_win.get("height"):
                render_w = int(g_win["width"])
                render_h = int(g_win["height"])

            g_up = gprof.get("upscaler") or {}
            if g_up.get("scale_mode"):
                scale_mode = str(g_up["scale_mode"]).lower()
            if g_up.get("sharpness") is not None:
                sharpness = float(g_up["sharpness"])

            g_fp = gprof.get("frame_pacing") or {}
            if g_fp.get("fps_cap") is not None:
                fps_cap = int(g_fp["fps_cap"])
            elif gprof.get("fps_cap") is not None:
                fps_cap = int(gprof["fps_cap"])

            if g_fp.get("frame_rate_limiter_enabled") is not None:
                frame_rate_limiter_enabled = bool(g_fp["frame_rate_limiter_enabled"])
            elif gprof.get("frame_rate_limiter_enabled") is not None:
                frame_rate_limiter_enabled = bool(gprof["frame_rate_limiter_enabled"])

            if gprof.get("notes"):
                notes.append(str(gprof["notes"]))

        if scale_mode_override:
            mode_clean = scale_mode_override.strip().lower()
            if mode_clean not in VALID_SCALE_MODES:
                raise ValueError(f"scale_mode invalido '{mode_clean}'. Validos: {', '.join(VALID_SCALE_MODES)}")
            scale_mode = mode_clean
            mode_presets = upscaler_cfg.get("mode_presets") or {}
            if sharpness_override is None and mode_clean in mode_presets:
                preset_sharp = mode_presets[mode_clean].get("sharpness")
                if preset_sharp is not None:
                    sharpness = float(preset_sharp)

        if sharpness_override is not None:
            sharpness = max(0.0, min(1.0, float(sharpness_override)))

        if fps_cap_override is not None:
            cap_val = int(fps_cap_override)
            if cap_val < 15 or cap_val > 240:
                raise ValueError(f"fps_cap invalido ({cap_val}). Debe estar entre 15 y 240.")
            fps_cap = cap_val
            frame_rate_limiter_enabled = True

        rule = str(sys_cfg.get("dual_channel_ceiling_rule") or "none")
        dual_ceiling = compute_dual_channel_ceiling(hw, rule)
        flex_aware = bool(sys_cfg.get("flex_mode_aware", False))
        working_set_budget = int(sys_cfg.get("working_set_budget_mb", 8192))

        if flex_aware and dual_ceiling is not None and dual_ceiling > 0:
            safe_budget = int(dual_ceiling * 0.885)
            if working_set_budget > safe_budget:
                working_set_budget = safe_budget
            notes.append(
                f"Flex Mode activo: techo Dual-Channel={int(dual_ceiling)} MB, presupuesto sugerido={working_set_budget} MB."
            )

        e_freq_label = f"{cpu_freq_max_mhz}MHz" if cpu_freq_max_mhz > 0 else "sin limite"
        p_freq_label = f"{cpu_freq_max1_mhz}MHz" if cpu_freq_max1_mhz > 0 else "sin limite"
        e_epp_label = f" EPP={perf_epp}" if perf_epp is not None else ""
        p_epp_label = f" EPP={perf_epp1}" if perf_epp1 is not None else ""
        p_cap_label = f" cap={cpu_boost_cap1_pct}%" if cpu_boost_cap1_pct is not None else ""
        tdp_label = f", techo PKG={target_pkg_watts:.0f}W" if target_pkg_watts is not None else ""
        notes.append(
            f"Modo termico '{thermal_clean}': E-cores={e_freq_label} cap={cpu_boost_cap_pct}%{e_epp_label} | "
            f"P-cores={p_freq_label}{p_cap_label}{p_epp_label} | "
            f"PERFBOOSTMODE={perf_boost_mode}, Intel GFX={intel_gfx_power}{tdp_label}, "
            f"Magpie FPS limiter={'ON' if frame_rate_limiter_enabled else 'OFF'} ({fps_cap} FPS)."
        )

        return ResolvedProfile(
            id=chosen_id,
            name=str(raw_hw.get("name") or chosen_id),
            scale_mode=scale_mode,
            sharpness=round(sharpness, 2),
            hotkey=hotkey,
            vsync=vsync,
            render_width=render_w,
            render_height=render_h,
            target_width=int(hw.monitor.width or target_cfg.get("width", 1920)),
            target_height=int(hw.monitor.height or target_cfg.get("height", 1080)),
            fps_cap=fps_cap,
            cpu_boost_cap_pct=cpu_boost_cap_pct,
            working_set_budget_mb=working_set_budget,
            flex_mode_aware=flex_aware,
            dual_channel_ceiling_mb=dual_ceiling,
            thermal_mode=thermal_clean,
            perf_boost_mode=perf_boost_mode,
            cpu_freq_max_mhz=cpu_freq_max_mhz,
            cpu_freq_max1_mhz=cpu_freq_max1_mhz,
            cpu_boost_cap1_pct=cpu_boost_cap1_pct,
            perf_epp=perf_epp,
            perf_epp1=perf_epp1,
            intel_gfx_power=intel_gfx_power,
            power_overlay=power_overlay,
            target_pkg_watts=target_pkg_watts,
            frame_rate_limiter_enabled=frame_rate_limiter_enabled,
            raw_profile=raw_hw,
            game_profile_id=resolved_game_id,
            notes=notes,
        )
