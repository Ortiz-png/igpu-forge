"""Interfaz de linea de comandos (CLI) de igpu-forge."""

from __future__ import annotations

import argparse
import json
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
from igpu_forge.core.profile_engine import ProfileEngine, VALID_SCALE_MODES
from igpu_forge.core.transaction import TransactionManager


def resolve_repo_root() -> Path:
    """Ubica la raiz del proyecto (contiene profiles/ y scripts/)."""
    # src/igpu_forge/cli.py -> parents[2] es la raiz del repositorio
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "profiles").exists():
        return candidate
    return Path.cwd().resolve()


def _new_session_id() -> str:
    return datetime.now(timezone.utc).strftime("sess-%Y%m%d-%H%M%S")


def _print_header(title: str) -> None:
    print(f"\n=== {title} ===")


def _cmd_status(args: argparse.Namespace, repo_root: Path) -> int:
    platform = create_platform_adapter(repo_root)
    hw = detect_hardware(platform)
    engine = ProfileEngine(repo_root / "profiles")
    profile = engine.resolve(hw, profile_id=args.profile)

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
        print(f"          Techo Dual-Channel: {int(hw.dual_channel_ceiling_mb)} MB ({hw.dual_channel_ceiling_mb / 1024:.1f} GB)")
    print(f"Monitor : {hw.monitor.width}x{hw.monitor.height} @ {hw.monitor.refresh_rate_hz} Hz")
    print(
        f"Energia : {hw.power.scheme_name or 'N/A'} ({hw.power.scheme_guid or 'N/A'}) "
        f"| PROCTHROTTLEMAX AC={hw.power.procthrottlemax_ac}% DC={hw.power.procthrottlemax_dc}%"
    )

    _print_header("Perfil recomendado")
    print(f"Perfil  : {profile.id} ({profile.name})")
    print(f"Escalado: {profile.render_width}x{profile.render_height} -> {profile.target_width}x{profile.target_height}")
    print(f"Upscaler: {profile.scale_mode.upper()} | sharpness={profile.sharpness:.2f} | hotkey={profile.hotkey}")
    print(f"Tuning  : FPS cap={profile.fps_cap} | CPU boost cap={profile.cpu_boost_cap_pct}% | working-set budget={profile.working_set_budget_mb} MB")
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


def _cmd_start(args: argparse.Namespace, repo_root: Path) -> int:
    from igpu_forge.core.telemetry_bus import TelemetryBus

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

    # 2. Deteccion de hardware y seleccion de perfil
    hw = detect_hardware(platform)
    engine = ProfileEngine(repo_root / "profiles")
    profile = engine.resolve(
        hw,
        profile_id=args.profile,
        game_profile_id=args.game_profile,
        scale_mode_override=args.scale_mode,
        sharpness_override=args.sharpness,
    )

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

    upscaler = create_upscaler_adapter(repo_root, safe_mode=safe_mode)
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
    started_collectors: list[Any] = []
    summary: dict[str, Any] | None = None
    summary_path: Path | None = None

    try:
        snapshot = tx.begin_session(
            session_id=session_id,
            profile=profile,
            safe_mode=safe_mode,
            target_process=args.process,
        )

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
        print(f"Modo           : {'SEGURO (--safe, solo telemetria)' if safe_mode else 'COMPLETO REVERSIBLE'}")
        print(f"Perfil         : {profile.id} | {profile.render_width}x{profile.render_height} -> {profile.target_width}x{profile.target_height}")
        print(f"Upscaler       : {upscaler.name} ({profile.scale_mode.upper()}, sharpness={profile.sharpness:.2f})")
        print(f"Telemetria     : {', '.join(getattr(c, 'name', '?') for c in started_collectors) or 'ninguna'}")
        print(f"Proceso target : {args.process or '(cualquier juego en primer plano)'}")
        if snapshot.get("watchdog_pid"):
            print(f"Watchdog PID   : {snapshot['watchdog_pid']} (restaura automaticamente si el proceso muere)")

        if not safe_mode:
            print("\nInstrucciones rapidas de prueba:")
            print(f"  1. Configura tu juego en MODO VENTANA a {profile.render_width}x{profile.render_height} (o 1280x720).")
            print(f"  2. Enfoca la ventana del juego y presiona {profile.hotkey} para escalar con Magpie.")
            print("  3. Presiona Ctrl+C en esta consola cuando termines para revertir todo automaticamente.")
        else:
            print("\nModo seguro activo: no se modifico energia ni se lanzo Magpie. Presiona Ctrl+C para terminar.")

        if args.duration and args.duration > 0:
            print(f"\nEsperando {args.duration}s (o Ctrl+C para finalizar antes)...")
            deadline = time.monotonic() + float(args.duration)
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                time.sleep(min(0.5, max(0.05, remaining)))
        else:
            print("\nSesion en curso... Presiona Ctrl+C para detener y restaurar el sistema.")
            while True:
                time.sleep(0.5)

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
            _save_last_session_pointer(
                state_dir,
                {
                    "session_id": session_id,
                    "summary_path": str(summary_path),
                    "profile": profile.to_dict(),
                    "target_process": args.process,
                },
            )
        except Exception as exc:
            print(f"[AVISO] No se pudo guardar el resumen de telemetria: {exc}")

        restore_res = tx.restore(force=False, quiet=False)
        _print_header("Cierre y rollback garantizado")
        print(
            f"Rollback   : {restore_res.get('status')} "
            f"(ok={restore_res.get('ok')}, tiempo={restore_res.get('elapsed_ms')} ms)"
        )
        if summary_path:
            print(f"Telemetria : {summary_path}")
        if summary:
            fps_avg = summary.get("fps_avg")
            fps_1p = summary.get("fps_1pct_low")
            ft_p95 = summary.get("frametime_p95_ms")
            ram_peak = summary.get("ram_peak_mb")
            temp_peak = summary.get("temp_peak_c")
            breaches = int(summary.get("flex_mode_breaches") or 0)
            print(
                f"Metricas   : muestras={summary.get('sample_count', 0)} | "
                f"FPS avg={fps_avg if fps_avg is not None else 'N/A'} | "
                f"1% low={fps_1p if fps_1p is not None else 'N/A'} | "
                f"FT p95={ft_p95 if ft_p95 is not None else 'N/A'} ms"
            )
            print(
                f"Sistema    : RAM pico={ram_peak if ram_peak is not None else 'N/A'} MB | "
                f"Temp pico={temp_peak if temp_peak is not None else 'N/A'} C | "
                f"Flex breaches={breaches}"
            )
            if breaches > 0:
                print("[ALERTA] Se detecto cruce del techo Dual-Channel (Flex Mode) durante la sesion.")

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
        description="Orquestador externo y reversible de escalado y telemetria para iGPUs en Windows.",
    )
    parser.add_argument("--version", action="version", version=f"igpu-forge {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Muestra hardware detectado, Flex Mode, perfil y backends.")
    p_status.add_argument("--profile", default=None, help="Simular seleccion con un perfil especifico.")
    p_status.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    p_boot = sub.add_parser("bootstrap", help="Descarga y verifica Magpie portable y PresentMon en vendor/.")
    p_boot.add_argument("--force", action="store_true", help="Fuerza re-descarga aunque ya existan.")
    p_boot.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    p_start = sub.add_parser("start", aliases=["run"], help="Inicia sesion completa reversible + telemetria.")
    p_start.add_argument("--process", default=None, help="Nombre del proceso del juego (ej. Hades.exe).")
    p_start.add_argument("--profile", default=None, help="Override del perfil de hardware.")
    p_start.add_argument("--game-profile", default=None, help="Receta de juego en profiles/games/.")
    p_start.add_argument("--scale-mode", choices=VALID_SCALE_MODES, default=None, help="Modo de escalado Magpie.")
    p_start.add_argument("--sharpness", type=float, default=None, help="Nitidez 0.0 - 1.0.")
    p_start.add_argument("--safe", action="store_true", help="Modo seguro: solo telemetria, sin tuning ni Magpie.")
    p_start.add_argument("--duration", type=float, default=0.0, help="Duracion en segundos (0 = hasta Ctrl+C).")
    p_start.add_argument("--no-bootstrap", action="store_true", help="No intentar descarga automatica si falta vendor/.")
    p_start.add_argument("--resize-window", action="store_true", help="Ajustar ventana del proceso via Win32 SetWindowPos.")

    p_restore = sub.add_parser("restore", help="Revierte todos los cambios en un solo paso (idempotente).")
    p_restore.add_argument("--force", action="store_true", help="Forzar restauracion aunque el snapshot este CLEAN.")
    p_restore.add_argument("--quiet", action="store_true", help="Modo silencioso (usado por el watchdog).")
    p_restore.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

    p_fb = sub.add_parser("feedback", help="Analiza feedback humano + telemetria y genera ajuste sugerido.")
    p_fb.add_argument("--text", default=None, help="Texto de feedback directo.")
    p_fb.add_argument("--file", default=None, help="Archivo de texto con feedback.")
    p_fb.add_argument("--profile", default=None, help="Perfil base a evaluar.")
    p_fb.add_argument("--json", action="store_true", help="Imprimir salida en formato JSON.")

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
    if args.command == "feedback":
        return _cmd_feedback(args, repo_root)

    parser.print_help()
    return 2
