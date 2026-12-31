"""Interfaz de linea de comandos (CLI) de igpu-forge."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from igpu_forge import __version__
from igpu_forge.adapters.factory import (
    create_platform_adapter,
    create_restore_upscaler_adapter,
    create_telemetry_collectors,
    create_upscaler_adapter,
    get_backend_availability,
    get_magpie_dir,
    get_presentmon_path,
)
from igpu_forge.adapters.upscaler.magpie import MagpieUpscalerAdapter
from igpu_forge.core.config_patcher import atomic_write_text
from igpu_forge.core.probe import detect_hardware
from igpu_forge.core.profile_engine import (
    ProfileEngine,
    VALID_PRESETS,
    VALID_SCALE_MODES,
    VALID_THERMAL_MODES,
)
from igpu_forge.core.transaction import TransactionManager


def resolve_repo_root() -> Path:
    """Ubica la raiz del proyecto (contiene profiles/ y scripts/)."""
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "profiles").exists():
        return candidate
    return Path.cwd().resolve()


def _new_session_id() -> str:
    return datetime.now(timezone.utc).strftime("sess-%Y%m%d-%H%M%S")


def _format_hybrid_power_summary(profile: Any) -> str:
    e_freq = getattr(profile, "cpu_freq_max_mhz", 0) or 0
    p_freq = getattr(profile, "cpu_freq_max1_mhz", 0) or 0
    e_epp = getattr(profile, "perf_epp", None)
    p_epp = getattr(profile, "perf_epp1", None)
    gfx = getattr(profile, "intel_gfx_power", None)

    e_freq_str = f"{e_freq}MHz" if e_freq > 0 else "sin limite"
    p_freq_str = f"{p_freq}MHz" if p_freq > 0 else "sin limite"
    e_epp_str = f" EPP={e_epp}" if e_epp is not None else ""
    p_epp_str = f" EPP={p_epp}" if p_epp is not None else ""
    gfx_str = str(gfx) if gfx is not None else "--"
    return f"E-cores: {e_freq_str}{e_epp_str} | P-cores: {p_freq_str}{p_epp_str} | Intel GFX={gfx_str}"


def _build_bg_exclude_names(
    target_process: str | None = None,
    primary_game: str | None = None,
) -> set[str]:
    names: set[str] = {
        "Magpie.exe",
        "PresentMon.exe",
        "presentmon.exe",
        "python.exe",
        "powershell.exe",
    }
    for raw in (target_process, primary_game):
        if not raw:
            continue
        clean = str(raw).strip()
        if not clean:
            continue
        names.add(clean)
        if clean.lower().endswith(".exe"):
            names.add(clean[:-4])
        else:
            names.add(f"{clean}.exe")
    return names


def _print_header(title: str) -> None:
    print(f"\n=== {title} ===")


def _fmt_opt(val: Any, suffix: str = "", digits: int = 1, fallback: str = "--") -> str:
    if val is None:
        return fallback
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if digits == 0:
        return f"{int(round(num))}{suffix}"
    return f"{num:.{digits}f}{suffix}"


def _format_power_summary_line(summary: dict[str, Any]) -> str | None:
    """Formatea la linea de potencia real (EMI RAPL) y VRAM compartida si hay datos."""
    pkg_avg = summary.get("pkg_watts_avg")
    pkg_peak = summary.get("pkg_watts_peak")
    cpu_avg = summary.get("cpu_watts_avg")
    igpu_avg = summary.get("igpu_watts_avg")
    vram_peak_mb = summary.get("shared_vram_peak_mb")
    if all(v is None for v in (pkg_avg, pkg_peak, cpu_avg, igpu_avg, vram_peak_mb)):
        return None

    pkg_avg_s = _fmt_opt(pkg_avg, suffix=" W", digits=1, fallback="N/A")
    pkg_peak_s = _fmt_opt(pkg_peak, suffix=" W", digits=1, fallback="N/A")
    cpu_s = _fmt_opt(cpu_avg, suffix=" W", digits=1, fallback="N/A")
    igpu_s = _fmt_opt(igpu_avg, suffix=" W", digits=1, fallback="N/A")
    vram_gb = (float(vram_peak_mb) / 1024.0) if vram_peak_mb is not None else None
    vram_s = _fmt_opt(vram_gb, suffix=" GB", digits=2, fallback="N/A")
    return (
        f"Potencia   : PKG avg={pkg_avg_s} (pico {pkg_peak_s}) | "
        f"CPU={cpu_s} | iGPU={igpu_s} | VRAM compartida pico={vram_s}"
    )


def _format_live_line(
    live: dict[str, Any],
    governor_cap_pct: int,
    governor_steps: int,
    target_process: str | None,
    show_magpie_status: bool = False,
) -> str:
    game = live.get("primary_game") or target_process or "Esperando juego"
    if len(str(game)) > 20:
        game = str(game)[:17] + "..."

    fps_live = _fmt_opt(live.get("game_fps_live"), digits=1)
    fps_1p = _fmt_opt(live.get("game_fps_1pct_low"), digits=1)
    gpu_pct = _fmt_opt(live.get("gpu_util_pct"), suffix="%", digits=0)
    gpu_busy = _fmt_opt(live.get("game_gpu_busy_ms"), suffix="ms", digits=1)
    cpu_pct = _fmt_opt(live.get("cpu_util_pct"), suffix="%", digits=0)
    cpu_freq = _fmt_opt(live.get("cpu_freq_pct"), suffix="%", digits=0)

    ram_mb = live.get("ram_used_mb")
    ceil_mb = live.get("dual_channel_ceiling_mb")
    in_dc = live.get("in_dual_channel_zone")
    if ram_mb is not None and ceil_mb is not None and float(ceil_mb) > 0:
        ram_gb = float(ram_mb) / 1024.0
        ceil_gb = float(ceil_mb) / 1024.0
        dc_tag = "OK" if in_dc is not False else "FLEX!"
        ram_str = f"{ram_gb:.1f}/{ceil_gb:.0f}GB[{dc_tag}]"
    elif ram_mb is not None:
        ram_str = f"{float(ram_mb) / 1024.0:.1f}GB"
    else:
        ram_str = "--"

    vram_mb = live.get("shared_vram_mb")
    vram_part = f" | VRAM {float(vram_mb) / 1024.0:.1f}G" if vram_mb is not None else ""

    pkg_w = live.get("pkg_watts")
    watts_part = ""
    if pkg_w is not None:
        cpu_w = _fmt_opt(live.get("cpu_watts"), digits=1)
        gpu_w = _fmt_opt(live.get("igpu_watts"), digits=1)
        watts_part = f" | W {float(pkg_w):.1f}W(C:{cpu_w} G:{gpu_w})"

    magpie_scaling = live.get("magpie_scaling")
    magpie_part = ""
    if show_magpie_status and magpie_scaling is not None:
        magpie_part = f" | Magpie:{'ON' if bool(magpie_scaling) else 'OFF'}"

    thermal_state = str(live.get("thermal_state") or "N/D")
    thermal_idx = _fmt_opt(live.get("thermal_load_index"), digits=0)
    gov_str = f"Cap:{governor_cap_pct}%(-{governor_steps})"

    tool_ram = _fmt_opt(live.get("tool_ram_mb"), suffix="MB", digits=0)
    tool_cpu = _fmt_opt(live.get("tool_cpu_pct"), suffix="%", digits=1)

    return (
        f"[LIVE] {game} | FPS {fps_live} (1% {fps_1p}) | "
        f"GPU {gpu_pct} ({gpu_busy}) | CPU {cpu_pct} @{cpu_freq} | "
        f"RAM {ram_str}{vram_part}{watts_part}{magpie_part} | "
        f"Term {thermal_state}({thermal_idx}) {gov_str} | "
        f"Forge {tool_ram}/{tool_cpu}"
    )


def _print_flex_mode_preflight(platform: Any, profile: Any) -> None:
    """Advierte si la RAM previa al juego amenaza el techo Dual-Channel Flex Mode (nunca cierra procesos)."""
    if not getattr(profile, "flex_mode_aware", False):
        return
    ceiling_mb = getattr(profile, "dual_channel_ceiling_mb", None)
    if not ceiling_mb or float(ceiling_mb) <= 0:
        return

    mem_info: dict[str, Any] = {}
    if hasattr(platform, "get_memory_usage_mb"):
        try:
            mem_info = platform.get_memory_usage_mb() or {}
        except Exception:
            mem_info = {}

    used_mb = mem_info.get("used_mb")
    if used_mb is None:
        return

    used_mb_f = float(used_mb)
    ceiling_f = float(ceiling_mb)
    projected_game_mb = 4096.0
    threat_threshold_mb = max(ceiling_f - projected_game_mb, ceiling_f * 0.62)

    if used_mb_f < threat_threshold_mb:
        print(
            f"[PREFLIGHT RAM] Uso actual: {used_mb_f / 1024.0:.1f} GB / {ceiling_f / 1024.0:.1f} GB "
            "Dual-Channel (margen saludable para Flex Mode)."
        )
        return

    _print_header("Preflight RAM Flex Mode (aviso preventivo)")
    pct = (used_mb_f / ceiling_f) * 100.0
    print(
        f"RAM usada ahora : {used_mb_f:.0f} MB ({used_mb_f / 1024.0:.1f} GB) vs techo Dual-Channel "
        f"{ceiling_f:.0f} MB ({ceiling_f / 1024.0:.1f} GB) [{pct:.0f}%]."
    )
    print(
        "Aviso           : Al abrir un juego 3D (+4 a 8 GB), la RAM puede cruzar 16 GB y caer a "
        "zona single-channel (perdida de ancho de banda iGPU y tirones)."
    )

    consumers: list[dict[str, Any]] = []
    if hasattr(platform, "get_top_ram_consumers"):
        try:
            consumers = platform.get_top_ram_consumers(limit=3) or []
        except Exception:
            consumers = []

    if consumers:
        print("Procesos pesados en fondo (sugerencia opcional; igpu-forge NO cierra nada automaticamente):")
        for idx, item in enumerate(consumers[:3], start=1):
            name = item.get("name", "unknown")
            ram_mb = float(item.get("ram_mb") or 0.0)
            inst = int(item.get("instances") or 1)
            inst_note = f" ({inst} procesos)" if inst > 1 else ""
            print(f"  {idx}. {name}{inst_note}: {ram_mb:.0f} MB ({ram_mb / 1024.0:.2f} GB)")


def _print_diagnosis_summary(diagnosis: dict[str, Any], diagnosis_path: Path | None = None) -> None:
    _print_header("Diagnostico tecnico de la sesion")
    if diagnosis.get("primary_game"):
        print(f"Juego detectado : {diagnosis.get('primary_game')}")
    print(f"Cuello botella  : {diagnosis.get('bottleneck', 'N/D')}")
    print(f"Termica         : {diagnosis.get('thermal_assessment', 'N/D')}")
    print(f"Flex Mode RAM   : {diagnosis.get('flex_mode_assessment', 'N/D')}")

    findings = diagnosis.get("findings") or []
    if findings:
        print("Hallazgos clave:")
        for item in findings:
            print(f"  - {item}")

    actions = diagnosis.get("next_actions") or []
    if actions:
        print("Acciones sugeridas:")
        for act in actions:
            print(f"  - {act}")

    rec_cmd = diagnosis.get("recommended_command")
    if rec_cmd:
        print(f"Comando recom.  : {rec_cmd}")
    if diagnosis_path:
        print(f"Diagnostico JSON: {diagnosis_path}")


def _cmd_status(args: argparse.Namespace, repo_root: Path) -> int:
    platform = create_platform_adapter(repo_root)
    hw = detect_hardware(platform)
    engine = ProfileEngine(repo_root / "profiles")
    profile = engine.resolve(
        hw,
        profile_id=args.profile,
        thermal_mode=args.thermal,
        preset=args.preset,
    )

    state_dir = repo_root / "state"
    restore_upscaler = create_restore_upscaler_adapter(repo_root)
    tx = TransactionManager(state_dir, platform, restore_upscaler)
    snap = tx.load_snapshot()
    backends = get_backend_availability(repo_root, dual_channel_ceiling_mb=profile.dual_channel_ceiling_mb)

    payload = {
        "version": __version__,
        "repo_root": str(repo_root),
        "hardware": hw.to_dict(),
        "selected_profile": profile.to_dict(),
        "transaction": {
            "dirty": tx.is_dirty(),
            "status": (snap or {}).get("status", "IDLE"),
            "session_id": (snap or {}).get("session_id"),
        },
        "backends": backends,
    }

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    _print_header(f"igpu-forge v{__version__} - Estado del sistema")
    print(f"OS      : {hw.os_name} ({hw.os_version})")
    print(f"CPU     : {hw.cpu_name} ({hw.cpu_cores}C/{hw.cpu_logical_processors}T)")
    print(f"iGPU    : {hw.igpu.name} [{hw.igpu.vendor}] driver={hw.igpu.driver_version or 'N/A'}")
    ram_gb = hw.total_ram_mb / 1024.0 if hw.total_ram_mb else 0.0
    dimm_desc = " + ".join(f"{int(d.capacity_mb / 1024)}GB" for d in hw.dimms) if hw.dimms else "N/A"
    print(f"RAM     : {ram_gb:.1f} GB ({dimm_desc}) | topologia={hw.memory_topology} | Flex Mode={hw.flex_mode}")
    if hw.dual_channel_ceiling_mb:
        print(
            f"          Techo Dual-Channel: {int(hw.dual_channel_ceiling_mb)} MB "
            f"({hw.dual_channel_ceiling_mb / 1024:.1f} GB)"
        )
    print(f"Monitor : {hw.monitor.width}x{hw.monitor.height} @ {hw.monitor.refresh_rate_hz} Hz")
    print(
        f"Energia : {hw.power.scheme_name or 'N/A'} ({hw.power.scheme_guid or 'N/A'}) "
        f"| PROCTHROTTLEMAX AC={hw.power.procthrottlemax_ac}% DC={hw.power.procthrottlemax_dc}% "
        f"| P-cores(1) AC={hw.power.procthrottlemax1_ac}% DC={hw.power.procthrottlemax1_dc}%"
    )
    print(
        f"          PERFBOOSTMODE AC={hw.power.perf_boost_mode_ac} DC={hw.power.perf_boost_mode_dc} "
        f"| PROCFREQMAX E={hw.power.proc_freq_max_ac} MHz / P={hw.power.proc_freq_max1_ac} MHz "
        f"| EPP E={hw.power.perf_epp_ac}/{hw.power.perf_epp_dc} P={hw.power.perf_epp1_ac}/{hw.power.perf_epp1_dc} "
        f"| Intel GFX AC={hw.power.intel_gfx_power_ac}"
    )

    _print_header("Perfil recomendado")
    game_suffix = f" + receta={profile.game_profile_id}" if profile.game_profile_id else ""
    print(f"Perfil  : {profile.id} ({profile.name}){game_suffix}")
    tdp_tag = f" | Techo PKG={profile.target_pkg_watts:.0f}W" if profile.target_pkg_watts is not None else ""
    print(
        f"Termico : {profile.thermal_mode.upper()} | {_format_hybrid_power_summary(profile)} | "
        f"PERFBOOSTMODE={profile.perf_boost_mode} | E-cap={profile.cpu_boost_cap_pct}% | "
        f"P-cap={profile.cpu_boost_cap1_pct if profile.cpu_boost_cap1_pct is not None else '--'}%{tdp_tag}"
    )
    print(f"Escalado: {profile.render_width}x{profile.render_height} -> {profile.target_width}x{profile.target_height}")
    print(
        f"Upscaler: {profile.scale_mode.upper()} | sharpness={profile.sharpness:.2f} | "
        f"hotkey={profile.hotkey} | FPS limiter={'ON' if profile.frame_rate_limiter_enabled else 'OFF'} ({profile.fps_cap} FPS)"
    )
    print(f"Memoria : working-set budget={profile.working_set_budget_mb} MB")
    for note in profile.notes:
        print(f"  * {note}")

    _print_header("Estado transaccional y backends")
    tx_state = payload["transaction"]["status"]
    print(f"Transaccion : {tx_state} (dirty={payload['transaction']['dirty']})")
    print(f"Magpie      : {'DISPONIBLE' if backends['upscaler']['magpie_available'] else 'NO DESCARGADO (ejecuta bootstrap)'}")
    print(f"PresentMon  : {'DISPONIBLE' if backends['telemetry']['presentmon_available'] else 'NO DESCARGADO (fallback WinPerf)'}")
    print(f"WinPerf     : {'DISPONIBLE' if backends['telemetry']['win_perf_available'] else 'NO DISPONIBLE'}")
    return 0


def _cmd_bootstrap(args: argparse.Namespace, repo_root: Path) -> int:
    platform = create_platform_adapter(repo_root)
    print("Preparando herramientas portables en vendor/ (Magpie v0.13.0 + PresentMon v2.6.1)...")
    res = platform.bootstrap_tools(force=bool(args.force))
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        if not res.get("ok"):
            print(f"[ERROR] Bootstrap fallo: {res.get('error')}", file=sys.stderr)
            return 1
        mag = res.get("magpie") or {}
        pm = res.get("presentmon") or {}
        print(f"  - Magpie v{mag.get('version')} [{mag.get('status')}]: {mag.get('path')}")
        print(f"    SHA-256: {mag.get('sha256')}")
        print(f"  - PresentMon v{pm.get('version')} [{pm.get('status')}]: {pm.get('path')}")
        print(f"    SHA-256: {pm.get('sha256')}")
        print(f"  - Manifest: {res.get('manifest_path')}")
    return 0 if res.get("ok") else 1


def _cmd_restore(args: argparse.Namespace, repo_root: Path) -> int:
    platform = create_platform_adapter(repo_root)
    state_dir = repo_root / "state"
    snap_path = state_dir / "session_snapshot.json"
    backend_name: str | None = None
    if snap_path.exists():
        try:
            snap_data = json.loads(snap_path.read_text(encoding="utf-8"))
            backend_name = snap_data.get("upscaler_backend")
        except Exception:
            backend_name = None

    upscaler = create_restore_upscaler_adapter(repo_root, backend_name=backend_name)
    tx = TransactionManager(state_dir, platform, upscaler)
    result = tx.restore(force=bool(args.force), quiet=bool(args.quiet))

    if not args.quiet:
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            status = result.get("status")
            elapsed = result.get("elapsed_ms", 0)
            if status == "ALREADY_CLEAN":
                print(f"Sistema ya limpio (sin sesion pendiente). [{elapsed} ms]")
            elif result.get("ok"):
                print(f"Restauracion completada limpiamente en {elapsed} ms (estado={status}).")
            else:
                print(f"[AVISO] Restauracion con errores ({elapsed} ms): {result.get('errors')}", file=sys.stderr)
    return 0 if result.get("ok") else 1


def _save_last_session_pointer(state_dir: Path, info: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(state_dir / "last_session.json", json.dumps(info, indent=2, ensure_ascii=False) + "\n")


def _write_live_metrics(state_dir: Path, payload: dict[str, Any]) -> None:
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            state_dir / "live_metrics.json",
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        )
    except Exception:
        pass


def _cmd_start(args: argparse.Namespace, repo_root: Path) -> int:
    from igpu_forge.core.telemetry_bus import TelemetryBus
    from igpu_forge.core.thermal_governor import ThermalGovernor

    platform = create_platform_adapter(repo_root)
    state_dir = repo_root / "state"
    telemetry_dir = repo_root / "telemetry"
    safe_mode = bool(args.safe)

    # 1. Dirty-check previo
    probe_tx = TransactionManager(state_dir, platform, create_restore_upscaler_adapter(repo_root))
    if probe_tx.is_dirty():
        print("[AVISO] Se detecto una sesion previa sin restaurar. Ejecutando recuperacion automatica...")
        rec = probe_tx.restore(force=True, quiet=False)
        print(f"        Recuperacion previa: {rec.get('status')} ({rec.get('elapsed_ms')} ms)")

    # 2. Deteccion de hardware y seleccion de perfil (con modo termico, preset y fps cap)
    hw = detect_hardware(platform)
    engine = ProfileEngine(repo_root / "profiles")
    profile = engine.resolve(
        hw,
        profile_id=args.profile,
        game_profile_id=args.game_profile,
        scale_mode_override=args.scale_mode,
        sharpness_override=args.sharpness,
        thermal_mode=args.thermal,
        fps_cap_override=args.fps_cap,
        preset=args.preset,
    )

    # 2.5 Preflight de RAM Flex Mode antes de abrir el juego
    _print_flex_mode_preflight(platform, profile)

    # 3. Auto-bootstrap si falta Magpie o PresentMon (salvo --safe o --no-bootstrap)
    if not safe_mode and not args.no_bootstrap and sys.platform == "win32":
        magpie_check = MagpieUpscalerAdapter(get_magpie_dir(repo_root))
        pm_missing = not get_presentmon_path(repo_root).exists()
        if not magpie_check.is_available() or pm_missing:
            print("Herramientas portables faltantes en vendor/. Ejecutando auto-bootstrap...")
            boot = platform.bootstrap_tools(force=False)
            if boot.get("ok"):
                print("Auto-bootstrap completado correctamente.")
            else:
                print(
                    f"[AVISO] Auto-bootstrap no pudo completarse ({boot.get('error')}). "
                    "Continuando con fallback seguro."
                )

    disable_upscaler = safe_mode or bool(getattr(args, "no_upscaler", False))
    upscaler = create_upscaler_adapter(repo_root, safe_mode=disable_upscaler)
    tx = TransactionManager(state_dir, platform, upscaler)
    session_id = _new_session_id()

    bus = TelemetryBus(
        session_id=session_id,
        telemetry_dir=telemetry_dir,
        dual_channel_ceiling_mb=profile.dual_channel_ceiling_mb,
    )
    collectors = create_telemetry_collectors(
        repo_root,
        dual_channel_ceiling_mb=profile.dual_channel_ceiling_mb,
    )

    def _on_thermal_step_down(payload: dict[str, Any]) -> dict[str, Any]:
        return tx.apply_thermal_step_down(
            cpu_boost_cap_pct=int(payload.get("cpu_boost_cap_pct", 75)),
            cpu_boost_cap1_pct=payload.get("cpu_boost_cap1_pct"),
            perf_boost_mode=int(payload.get("perf_boost_mode", 0)),
            cpu_freq_max_mhz=payload.get("cpu_freq_max_mhz"),
            cpu_freq_max1_mhz=payload.get("cpu_freq_max1_mhz"),
        )

    governor = ThermalGovernor(
        initial_boost_cap_pct=profile.cpu_boost_cap_pct,
        initial_perf_boost_mode=profile.perf_boost_mode,
        on_step_down=None if safe_mode else _on_thermal_step_down,
        events_path=telemetry_dir / f"{session_id}_events.jsonl",
        initial_freq_max_mhz=profile.cpu_freq_max_mhz,
        initial_freq_max1_mhz=profile.cpu_freq_max1_mhz,
        max_pkg_watts=profile.target_pkg_watts,
        preserve_efficient_boost=(profile.thermal_mode == "smart"),
    )

    started_collectors: list[Any] = []
    summary: dict[str, Any] | None = None
    summary_path: Path | None = None
    diagnosis: dict[str, Any] | None = None
    diagnosis_path: Path | None = None
    last_gov_event: dict[str, Any] | None = None
    bg_agent: Any | None = None
    bg_exclude_pids: set[int] = {os.getpid()}
    bg_exclude_names: set[str] = _build_bg_exclude_names(args.process)
    use_bg_agent = (not safe_mode) and (not bool(getattr(args, "no_bg_agent", False)))

    try:
        snapshot = tx.begin_session(
            session_id=session_id,
            profile=profile,
            safe_mode=safe_mode,
            target_process=args.process,
        )

        if snapshot.get("watchdog_pid"):
            try:
                bg_exclude_pids.add(int(snapshot["watchdog_pid"]))
            except (TypeError, ValueError):
                pass

        bg_apply_res: dict[str, Any] | None = None
        if use_bg_agent:
            try:
                from igpu_forge.core.background_agent import BackgroundHardwareAgent

                bg_agent = BackgroundHardwareAgent(cooldown_seconds=45.0)
                bg_apply_res = bg_agent.apply_background_eco(
                    exclude_pids=bg_exclude_pids,
                    exclude_names=bg_exclude_names,
                    trim_ram=True,
                )
            except Exception as exc:
                print(f"[AVISO] BackgroundHardwareAgent no pudo iniciarse: {exc}")
                bg_agent = None

        if args.resize_window and args.process and not safe_mode:
            resize_res = platform.resize_window(args.process, profile.render_width, profile.render_height)
            if resize_res.get("ok"):
                print(f"Ventana de {args.process} ajustada a {profile.render_width}x{profile.render_height}.")

        for col in collectors:
            try:
                col.start(args.process, bus.publish)
                started_collectors.append(col)
            except Exception as exc:
                print(f"[AVISO] Colector '{getattr(col, 'name', 'unknown')}' no pudo iniciar: {exc}")

        _print_header(f"Sesion activa: {session_id}")
        mode_desc = "SEGURO (--safe, solo telemetria)" if safe_mode else f"COMPLETO REVERSIBLE (termico={profile.thermal_mode.upper()})"
        print(f"Modo           : {mode_desc}")
        game_tag = f" | receta={profile.game_profile_id}" if profile.game_profile_id else ""
        print(f"Perfil         : {profile.id}{game_tag} | {profile.render_width}x{profile.render_height} -> {profile.target_width}x{profile.target_height}")
        print(
            f"Upscaler       : {upscaler.name} ({profile.scale_mode.upper()}, sharpness={profile.sharpness:.2f}, "
            f"FPS limiter={'ON' if profile.frame_rate_limiter_enabled else 'OFF'} @ {profile.fps_cap} FPS)"
        )
        overlay_tag = f" | Power Overlay={profile.power_overlay}" if profile.power_overlay else ""
        tdp_tag = f" | Techo PKG={profile.target_pkg_watts:.0f}W" if profile.target_pkg_watts is not None else ""
        print(
            f"Control hibrido: {_format_hybrid_power_summary(profile)} | "
            f"PERFBOOSTMODE={profile.perf_boost_mode} | E-cap={profile.cpu_boost_cap_pct}% | "
            f"P-cap={profile.cpu_boost_cap1_pct if profile.cpu_boost_cap1_pct is not None else '--'}%{overlay_tag}{tdp_tag}"
        )
        if bg_apply_res is not None:
            print(
                f"Agente fondo   : {int(bg_apply_res.get('throttled_count', 0))} procesos anclados a E-cores (EcoQoS) | "
                f"{float(bg_apply_res.get('reclaimed_mb', 0.0)):.1f} MB RAM Dual-Channel recuperados"
            )
        elif not safe_mode:
            print("Agente fondo   : DESACTIVADO (--no-bg-agent)")
        print(f"Telemetria     : {', '.join(getattr(c, 'name', '?') for c in started_collectors) or 'ninguna'}")
        print(f"Proceso target : {args.process or '(cualquier juego en primer plano)'}")
        if snapshot.get("watchdog_pid"):
            print(f"Watchdog PID   : {snapshot['watchdog_pid']} (restaura automaticamente si el proceso muere)")

        if not safe_mode:
            print("\nInstrucciones rapidas de prueba:")
            if disable_upscaler:
                print("  1. Magpie desactivado (--no-upscaler): activa FSR 3 / FSR 2 / XeSS nativo dentro del juego en Calidad o Equilibrado.")
                print("  2. Mantiene resolucion 1080p nativa, control termico reversible y monitoreo en tiempo real.")
                print("  3. Presiona Ctrl+C en esta consola cuando termines para revertir todo automaticamente.")
            else:
                print(f"  1. Configura tu juego en MODO VENTANA a {profile.render_width}x{profile.render_height} (o 1280x720).")
                print(f"  2. Enfoca la ventana del juego y presiona {profile.hotkey} para escalar con Magpie.")
                print("  3. Presiona Ctrl+C en esta consola cuando termines para revertir todo automaticamente.")
        else:
            print("\nModo seguro activo: no se modifico energia ni se lanzo Magpie. Presiona Ctrl+C para terminar.")

        use_live = not bool(args.no_live)
        is_tty = bool(sys.stdout.isatty())
        duration_s = float(args.duration or 0.0)
        deadline = (time.monotonic() + duration_s) if duration_s > 0 else None

        if deadline is not None:
            print(f"\nMonitoreando durante {duration_s:.0f}s (Ctrl+C para finalizar antes)...")
        else:
            print("\nSesion en curso... Presiona Ctrl+C para detener y restaurar el sistema.")

        stop_requested = False
        ctrl_handler_ref = None
        if sys.platform == "win32":
            try:
                import ctypes
                k32 = ctypes.windll.kernel32
                # Desactivar QuickEdit para evitar que un clic en la consola congele el monitor en vivo
                h_in = k32.GetStdHandle(-10)
                mode = ctypes.c_uint32(0)
                if h_in and k32.GetConsoleMode(h_in, ctypes.byref(mode)):
                    k32.SetConsoleMode(h_in, (mode.value & ~0x0040) | 0x0080)

                @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint32)
                def _win_ctrl_handler(ctrl_type: int) -> int:
                    nonlocal stop_requested
                    if ctrl_type in (0, 1, 2, 5, 6):  # CTRL_C, CTRL_BREAK, CTRL_CLOSE, LOGOFF, SHUTDOWN
                        stop_requested = True
                        return 1
                    return 0

                ctrl_handler_ref = _win_ctrl_handler
                k32.SetConsoleCtrlHandler(ctrl_handler_ref, True)
            except Exception:
                ctrl_handler_ref = None

        next_tick = time.monotonic() + 1.0
        while not stop_requested:
            now_m = time.monotonic()
            if deadline is not None and now_m >= deadline:
                break

            sleep_until = next_tick if deadline is None else min(next_tick, deadline)
            sleep_for = max(0.05, min(0.5, sleep_until - now_m))
            time.sleep(sleep_for)

            now_m = time.monotonic()
            if now_m < next_tick and (deadline is None or now_m < deadline):
                continue
            next_tick = now_m + 1.0

            live = bus.snapshot_live() if hasattr(bus, "snapshot_live") else {}
            gov_event = governor.evaluate(live)
            if gov_event is not None:
                last_gov_event = gov_event

            bg_trim_res: dict[str, Any] | None = None
            if bg_agent is not None and live.get("in_dual_channel_zone") is False:
                try:
                    dyn_exclude = _build_bg_exclude_names(args.process, live.get("primary_game"))
                    bg_trim_res = bg_agent.reclaim_background_ram(
                        exclude_pids=bg_exclude_pids,
                        exclude_names=dyn_exclude,
                    )
                except Exception:
                    bg_trim_res = None

            live_payload = {
                "session_id": session_id,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "thermal_mode": profile.thermal_mode,
                "safe_mode": safe_mode,
                "governor": {
                    "current_cpu_boost_cap_pct": governor.current_boost_cap_pct,
                    "current_perf_boost_mode": governor.current_perf_boost_mode,
                    "step_down_count": governor.step_down_count,
                    "last_event": last_gov_event,
                },
                "metrics": live,
            }
            _write_live_metrics(state_dir, live_payload)

            if use_live:
                line = _format_live_line(
                    live,
                    governor_cap_pct=governor.current_boost_cap_pct,
                    governor_steps=governor.step_down_count,
                    target_process=args.process,
                    show_magpie_status=(not safe_mode and not disable_upscaler),
                )
                if is_tty:
                    print(f"\r{line:<158}", end="", flush=True)
                else:
                    print(line, flush=True)

            if gov_event is not None:
                ev_type = gov_event.get("event", "EVENT")
                if is_tty and use_live:
                    print()
                if ev_type == "THERMAL_STEP_DOWN":
                    to_cfg = gov_event.get("to") or {}
                    p_note = ""
                    if to_cfg.get("cpu_freq_max1_mhz") is not None:
                        p_note += f", P-cores={to_cfg.get('cpu_freq_max1_mhz')}MHz"
                    if to_cfg.get("cpu_boost_cap1_pct") is not None:
                        p_note += f"/{to_cfg.get('cpu_boost_cap1_pct')}%"
                    print(
                        f"[GOBERNADOR] Carga termica sostenida ({gov_event.get('thermal_state')} "
                        f"{gov_event.get('thermal_load_index')}/100) -> "
                        f"CPU cap={to_cfg.get('cpu_boost_cap_pct')}%, PERFBOOSTMODE={to_cfg.get('perf_boost_mode')}{p_note}",
                        flush=True,
                    )
                elif ev_type == "FLEX_MODE_BREACH":
                    print(
                        f"[GOBERNADOR] ALERTA Flex Mode: RAM={gov_event.get('ram_used_mb')} MB "
                        f"supero techo {gov_event.get('dual_channel_ceiling_mb')} MB.",
                        flush=True,
                    )

            if (
                bg_trim_res is not None
                and bg_trim_res.get("ok")
                and not bg_trim_res.get("skipped")
            ):
                if is_tty and use_live:
                    print()
                print(
                    f"[BG-AGENT] Flex Mode RAM trim: {int(bg_trim_res.get('trimmed_count', 0))} procesos de fondo -> "
                    f"{float(bg_trim_res.get('reclaimed_mb', 0.0)):.1f} MB recuperados (juego intacto).",
                    flush=True,
                )

        if use_live and is_tty:
            print()

    except KeyboardInterrupt:
        print("\nDetencion solicitada por el usuario (Ctrl+C).")
    finally:
        for col in started_collectors:
            try:
                col.stop()
            except Exception:
                pass

        try:
            summary = bus.summarize()
            summary_path = bus.save_summary()
            diagnosis = governor.build_diagnosis(summary, profile.to_dict())
            diagnosis_path = governor.save_diagnosis(
                diagnosis,
                telemetry_dir / f"{session_id}_diagnosis.json",
            )
            _save_last_session_pointer(
                state_dir,
                {
                    "session_id": session_id,
                    "summary_path": str(summary_path),
                    "jsonl_path": str(bus.jsonl_path),
                    "diagnosis_path": str(diagnosis_path),
                    "profile": profile.to_dict(),
                    "target_process": args.process,
                },
            )
        except Exception as exc:
            print(f"[AVISO] No se pudo guardar el resumen o diagnostico de telemetria: {exc}")

        bg_restore_res: dict[str, Any] | None = None
        if bg_agent is not None:
            try:
                bg_restore_res = bg_agent.restore()
            except Exception as exc:
                bg_restore_res = {"ok": False, "restored_count": 0, "exited_count": 0, "errors": [str(exc)]}

        restore_res = tx.restore(force=False, quiet=False)
        _print_header("Cierre y rollback garantizado")
        print(
            f"Rollback   : {restore_res.get('status')} "
            f"(ok={restore_res.get('ok')}, tiempo={restore_res.get('elapsed_ms')} ms)"
        )
        if bg_restore_res is not None:
            restored_n = int(bg_restore_res.get("restored_count", 0))
            exited_n = int(bg_restore_res.get("exited_count", 0))
            err_list = bg_restore_res.get("errors") or []
            err_note = f", errores={len(err_list)}" if err_list else ""
            print(
                f"Agente BG  : {restored_n} procesos de fondo restaurados "
                f"(ya cerrados={exited_n}{err_note})"
            )
        if summary_path:
            print(f"Telemetria : {summary_path}")
        if summary:
            primary_game = summary.get("primary_game")
            fps_avg = summary.get("game_fps_avg") if summary.get("game_fps_avg") is not None else summary.get("fps_avg")
            fps_1p = summary.get("game_fps_1pct_low") if summary.get("game_fps_1pct_low") is not None else summary.get("fps_1pct_low")
            ft_p95 = summary.get("frametime_p95_ms")
            gpu_busy_avg = summary.get("game_gpu_busy_avg_ms")
            ram_peak = summary.get("ram_peak_mb")
            temp_peak = summary.get("temp_peak_c")
            thermal_state = summary.get("thermal_state")
            thermal_idx = summary.get("thermal_load_index")
            tool_ram = summary.get("tool_ram_avg_mb")
            tool_cpu = summary.get("tool_cpu_avg_pct")
            breaches = int(summary.get("flex_mode_breaches") or 0)
            game_lbl = f"juego={primary_game} | " if primary_game else ""
            print(
                f"Metricas   : {game_lbl}muestras={summary.get('sample_count', 0)} | "
                f"FPS avg={fps_avg if fps_avg is not None else 'N/A'} | "
                f"1% low={fps_1p if fps_1p is not None else 'N/A'} | "
                f"FT p95={ft_p95 if ft_p95 is not None else 'N/A'} ms | "
                f"GPU busy={gpu_busy_avg if gpu_busy_avg is not None else 'N/A'} ms"
            )
            print(
                f"Sistema    : RAM pico={ram_peak if ram_peak is not None else 'N/A'} MB | "
                f"Temp pico={temp_peak if temp_peak is not None else 'N/A'} C | "
                f"Termica={thermal_state or 'N/D'} ({thermal_idx if thermal_idx is not None else 'N/A'}) | "
                f"Flex breaches={breaches}"
            )
            power_line = _format_power_summary_line(summary)
            if power_line:
                print(power_line)
            if tool_ram is not None or tool_cpu is not None:
                print(
                    f"Overhead   : igpu-forge RAM avg={tool_ram if tool_ram is not None else 'N/A'} MB | "
                    f"CPU avg={tool_cpu if tool_cpu is not None else 'N/A'}%"
                )

        if diagnosis:
            _print_diagnosis_summary(diagnosis, diagnosis_path)

    return 0


def _resolve_session_source(repo_root: Path, session_arg: str | None) -> tuple[Path | None, dict[str, Any] | None]:
    """Localiza archivo .jsonl o _summary.json a diagnosticar y su perfil asociado si existe."""
    state_dir = repo_root / "state"
    telemetry_dir = repo_root / "telemetry"
    last_ptr = state_dir / "last_session.json"
    saved_profile: dict[str, Any] | None = None

    if last_ptr.exists():
        try:
            ptr_data = json.loads(last_ptr.read_text(encoding="utf-8"))
            saved_profile = ptr_data.get("profile")
        except Exception:
            ptr_data = {}
    else:
        ptr_data = {}

    arg = (session_arg or "latest").strip()
    if arg.lower() == "latest":
        for key in ("jsonl_path", "summary_path"):
            p_raw = ptr_data.get(key)
            if p_raw and Path(p_raw).exists():
                return Path(p_raw), saved_profile
        if telemetry_dir.exists():
            jsonl_files = [
                p for p in sorted(telemetry_dir.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
                if not p.name.endswith("_events.jsonl")
            ]
            if jsonl_files:
                return jsonl_files[0], saved_profile
            summary_files = sorted(
                telemetry_dir.glob("*summary*.json"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            if summary_files:
                return summary_files[0], saved_profile
        return None, saved_profile

    direct = Path(arg)
    if direct.exists():
        return direct, saved_profile

    rel_tel = telemetry_dir / arg
    if rel_tel.exists():
        return rel_tel, saved_profile

    for suffix in (".jsonl", "_summary.json"):
        cand = telemetry_dir / f"{arg}{suffix}"
        if cand.exists():
            return cand, saved_profile

    return None, saved_profile


def _cmd_diagnose(args: argparse.Namespace, repo_root: Path) -> int:
    from igpu_forge.core.telemetry_bus import analyze_jsonl_file
    from igpu_forge.core.thermal_governor import ThermalGovernor

    source_path, saved_profile = _resolve_session_source(repo_root, args.session)
    if source_path is None:
        print(
            f"[ERROR] No se encontro ninguna sesion de telemetria para '{args.session}'. "
            "Ejecuta primero `igpu-forge.cmd start` o indica la ruta a un .jsonl / _summary.json.",
            file=sys.stderr,
        )
        return 1

    profile_dict = saved_profile
    if profile_dict is None or args.profile:
        platform = create_platform_adapter(repo_root)
        hw = detect_hardware(platform)
        engine = ProfileEngine(repo_root / "profiles")
        profile_dict = engine.resolve(hw, profile_id=args.profile).to_dict()

    ceiling_mb = (profile_dict.get("system_tuning") or {}).get("dual_channel_ceiling_mb")
    if ceiling_mb is None:
        ceiling_mb = 16384.0

    suffix = source_path.suffix.lower()
    if suffix == ".jsonl":
        summary = analyze_jsonl_file(source_path, dual_channel_ceiling_mb=float(ceiling_mb))
    elif suffix == ".json":
        loaded = json.loads(source_path.read_text(encoding="utf-8"))
        if "bottleneck" in loaded and "findings" in loaded and "recommended_command" in loaded:
            if args.json:
                print(json.dumps(loaded, indent=2, ensure_ascii=False))
            else:
                _print_diagnosis_summary(loaded, source_path)
            return 0
        summary = loaded
    else:
        print(f"[ERROR] Extension no soportada para diagnostico: {source_path}", file=sys.stderr)
        return 1

    sys_tuning = profile_dict.get("system_tuning") or {}
    governor = ThermalGovernor(
        initial_boost_cap_pct=int(sys_tuning.get("cpu_boost_cap_pct", 80)),
        initial_perf_boost_mode=int(sys_tuning.get("perf_boost_mode", 0)),
        initial_freq_max_mhz=int(sys_tuning.get("cpu_freq_max_mhz", 0) or 0),
        initial_freq_max1_mhz=int(sys_tuning.get("cpu_freq_max1_mhz", 0) or 0),
        max_pkg_watts=sys_tuning.get("target_pkg_watts"),
    )
    diagnosis = governor.build_diagnosis(summary, profile_dict)

    if args.json:
        print(json.dumps({"source": str(source_path), "summary": summary, "diagnosis": diagnosis}, indent=2, ensure_ascii=False))
        return 0

    print(f"Fuente analizada: {source_path}")
    power_line = _format_power_summary_line(summary)
    if power_line:
        print(power_line)
    _print_diagnosis_summary(diagnosis)
    return 0


def _load_latest_session_context(repo_root: Path, profile_override: str | None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    state_dir = repo_root / "state"
    last_ptr = state_dir / "last_session.json"
    summary: dict[str, Any] | None = None
    current_profile: dict[str, Any] | None = None

    if last_ptr.exists():
        try:
            ptr_data = json.loads(last_ptr.read_text(encoding="utf-8"))
            current_profile = ptr_data.get("profile")
            s_path = ptr_data.get("summary_path")
            if s_path and Path(s_path).exists():
                summary = json.loads(Path(s_path).read_text(encoding="utf-8"))
        except Exception:
            pass

    if summary is None:
        telemetry_dir = repo_root / "telemetry"
        if telemetry_dir.exists():
            summaries = sorted(telemetry_dir.glob("*summary*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            if summaries:
                try:
                    summary = json.loads(summaries[0].read_text(encoding="utf-8"))
                except Exception:
                    summary = None

    if current_profile is None or profile_override:
        platform = create_platform_adapter(repo_root)
        hw = detect_hardware(platform)
        engine = ProfileEngine(repo_root / "profiles")
        resolved = engine.resolve(hw, profile_id=profile_override)
        current_profile = resolved.to_dict()

    return summary, current_profile


def _cmd_feedback(args: argparse.Namespace, repo_root: Path) -> int:
    from igpu_forge.core.feedback_engine import analyze_and_tune, parse_human_feedback

    if args.file:
        text = Path(args.file).read_text(encoding="utf-8").strip()
    elif args.text:
        text = args.text.strip()
    else:
        print("Describe tu percepcion de la sesion (ej. 'va fluido pero un poco borroso'): ", end="", flush=True)
        text = sys.stdin.readline().strip()

    if not text:
        print("[ERROR] Debes proporcionar texto de feedback con --text, --file o entrada estandar.", file=sys.stderr)
        return 1

    feedback_data = parse_human_feedback(text)
    session_summary, current_profile = _load_latest_session_context(repo_root, args.profile)
    feedback_dir = repo_root / "feedback"
    result = analyze_and_tune(feedback_data, session_summary, current_profile, feedback_dir)

    if args.json:
        print(json.dumps({"parsed": feedback_data, "tuning": result}, indent=2, ensure_ascii=False))
        return 0

    _print_header("Analisis de feedback humano y ajuste")
    print(f"Entrada      : {text}")
    print(
        f"Percepcion   : fluidez={feedback_data.get('fluency', 'unknown')} | "
        f"nitidez={feedback_data.get('clarity', 'unknown')} | "
        f"latencia={feedback_data.get('latency', 'unknown')} | "
        f"termica={feedback_data.get('thermal', 'unknown')}"
    )
    hypotheses = result.get("hypotheses") or []
    if hypotheses:
        print("Hipotesis tecnicas:")
        for hyp in hypotheses:
            print(f"  - {hyp}")
    adjustments = (
        result.get("recommended_adjustments")
        or result.get("adjustments")
        or result.get("recommended_changes")
    )
    if adjustments:
        print("Ajustes sugeridos para la proxima iteracion:")
        for adj in adjustments:
            if isinstance(adj, dict):
                print(
                    f"  - {adj.get('parameter')}: {adj.get('from')} -> {adj.get('to')} "
                    f"({adj.get('reason', '')})"
                )
            else:
                print(f"  - {adj}")
    saved_path = result.get("report_path") or result.get("saved_path")
    if saved_path:
        print(f"Guardado en  : {saved_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="igpu-forge",
        description="Orquestador externo y reversible de escalado, control termico y telemetria para iGPUs en Windows.",
    )
    parser.add_argument("--version", action="version", version=f"igpu-forge {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Muestra hardware detectado, Flex Mode, energia, perfil y backends.")
    p_status.add_argument("--profile", default=None, help="Simular seleccion con un perfil especifico.")
    p_status.add_argument("--thermal", choices=VALID_THERMAL_MODES, default="cool", help="Modo termico: screen-safe, cool, tdp-gpu, smart, balanced o perf (default: cool).")
    p_status.add_argument("--preset", choices=VALID_PRESETS, default=None, help="Preset rapido de juego (ej. heavy).")
    p_status.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    p_boot = sub.add_parser("bootstrap", help="Descarga y verifica Magpie portable y PresentMon en vendor/.")
    p_boot.add_argument("--force", action="store_true", help="Fuerza re-descarga aunque ya existan.")
    p_boot.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    p_start = sub.add_parser("start", aliases=["run"], help="Inicia sesion completa reversible + monitor en vivo + control termico.")
    p_start.add_argument("--process", default=None, help="Nombre del proceso del juego (ej. SonsOfTheForest.exe).")
    p_start.add_argument("--profile", default=None, help="Override del perfil de hardware.")
    p_start.add_argument("--game-profile", default=None, help="Receta de juego en profiles/games/.")
    p_start.add_argument("--preset", choices=VALID_PRESETS, default=None, help="Preset rapido de juego (heavy -> heavy-3d-cool, max -> max-visual-native).")
    p_start.add_argument("--thermal", choices=VALID_THERMAL_MODES, default="cool", help="Modo termico: screen-safe (ultra-frio + SGSR 1-pase), cool, tdp-gpu (cede TDP del CPU a la iGPU), smart, balanced o perf.")
    p_start.add_argument("--fps-cap", type=int, default=None, help="Tope de FPS para el limitador integrado de Magpie (15-240).")
    p_start.add_argument("--scale-mode", choices=VALID_SCALE_MODES, default=None, help="Modo de escalado Magpie: sgsr (Qualcomm 1-pase), fsr1, nis, cas o lanczos.")
    p_start.add_argument("--sharpness", type=float, default=None, help="Nitidez 0.0 - 1.0.")
    p_start.add_argument("--no-upscaler", action="store_true", help="No lanzar Magpie (ideal si el juego ya usa FSR 3 / XeSS nativo).")
    p_start.add_argument("--no-bg-agent", action="store_true", help="Desactiva el agente de fondo (EcoQoS en E-cores + trim de RAM Dual-Channel).")
    p_start.add_argument("--safe", action="store_true", help="Modo seguro: solo telemetria, sin tuning ni Magpie.")
    p_start.add_argument("--duration", type=float, default=0.0, help="Duracion en segundos (0 = hasta Ctrl+C).")
    p_start.add_argument("--no-bootstrap", action="store_true", help="No intentar descarga automatica si falta vendor/.")
    p_start.add_argument("--no-live", action="store_true", help="Oculta el monitor en vivo en consola (sigue guardando live_metrics.json).")
    p_start.add_argument("--resize-window", action="store_true", help="Ajustar ventana del proceso via Win32 SetWindowPos.")

    p_restore = sub.add_parser("restore", help="Revierte todos los cambios en un solo paso (idempotente).")
    p_restore.add_argument("--force", action="store_true", help="Forzar restauracion aunque el snapshot este CLEAN.")
    p_restore.add_argument("--quiet", action="store_true", help="Modo silencioso (usado por el watchdog).")
    p_restore.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    p_diag = sub.add_parser("diagnose", help="Analiza una sesion de telemetria (.jsonl o summary) y genera diagnostico tecnico.")
    p_diag.add_argument("--session", default="latest", help="'latest', session_id o ruta a un archivo .jsonl / _summary.json.")
    p_diag.add_argument("--profile", default=None, help="Perfil de hardware de referencia para evaluar.")
    p_diag.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    p_fb = sub.add_parser("feedback", help="Analiza feedback humano + telemetria y genera ajuste sugerido.")
    p_fb.add_argument("--text", default=None, help="Texto de feedback directo.")
    p_fb.add_argument("--file", default=None, help="Archivo de texto con feedback.")
    p_fb.add_argument("--profile", default=None, help="Perfil base a evaluar.")
    p_fb.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    sub.add_parser("gui", help="Abre la interfaz grafica de escritorio (1 clic, estilo Lossless Scaling, sin input lag).")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = resolve_repo_root()

    if args.command == "status":
        return _cmd_status(args, repo_root)
    if args.command == "bootstrap":
        return _cmd_bootstrap(args, repo_root)
    if args.command in ("start", "run"):
        return _cmd_start(args, repo_root)
    if args.command == "restore":
        return _cmd_restore(args, repo_root)
    if args.command == "diagnose":
        return _cmd_diagnose(args, repo_root)
    if args.command == "feedback":
        return _cmd_feedback(args, repo_root)
    if args.command == "gui":
        from igpu_forge.gui import launch_gui
        return launch_gui(repo_root)

    parser.print_help()
    return 2
