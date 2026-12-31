"""Interfaz grafica de escritorio para iGPU-Forge (estilo Lossless Scaling, 100% open-source, cero input lag)."""

from __future__ import annotations

import os
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

from igpu_forge import __version__
from igpu_forge.adapters.factory import (
    create_platform_adapter,
    create_restore_upscaler_adapter,
    create_telemetry_collectors,
    create_upscaler_adapter,
    get_magpie_dir,
    get_presentmon_path,
)
from igpu_forge.adapters.upscaler.magpie import MagpieUpscalerAdapter
from igpu_forge.core.background_agent import BackgroundHardwareAgent
from igpu_forge.core.probe import detect_hardware
from igpu_forge.core.profile_engine import ProfileEngine
from igpu_forge.core.telemetry_bus import TelemetryBus
from igpu_forge.core.thermal_governor import ThermalGovernor
from igpu_forge.core.transaction import TransactionManager, atomic_write_text

# Paleta oscura limpia (alto contraste, cero fatiga visual)
BG_MAIN = "#0F141B"
BG_CARD = "#161E29"
BG_INPUT = "#1E2937"
FG_TEXT = "#E6EDF3"
FG_MUTED = "#8B98A8"
ACCENT_CYAN = "#38BDF8"
ACCENT_GREEN = "#22C55E"
ACCENT_AMBER = "#F59E0B"
ACCENT_RED = "#EF4444"
BORDER_SUBTLE = "#263244"

SCALE_OPTIONS: list[tuple[str, str]] = [
    ("SGSR (1-Pase Ultra-Frio)", "sgsr"),
    ("NIS (1-Pase Nitido / Baja Latencia)", "nis"),
    ("FSR 1.0 (EASU + RCAS)", "fsr1"),
    ("CAS (Solo Nitidez 1080p)", "cas"),
    ("Lanczos (Clasico)", "lanczos"),
    ("Sin escalador (FSR 3 / XeSS nativo)", "none"),
]

THERMAL_OPTIONS: list[tuple[str, str]] = [
    ("Pantalla Segura (18W + Intel IPF)", "screen-safe"),
    ("Frio (22W + E/P-cores suaves)", "cool"),
    ("Reparto TDP -> iGPU (26W)", "tdp-gpu"),
    ("Hibrido Smart (P-cores 3100MHz)", "smart"),
    ("Equilibrado", "balanced"),
    ("Maximo Rendimiento", "perf"),
]

PRESET_OPTIONS: list[tuple[str, str]] = [
    ("Automatico (segun tu hardware)", "auto"),
    ("Juego 3D Pesado (648p/720p @ 30 FPS)", "heavy"),
    ("Maxima Calidad (1080p nativo)", "max"),
]

FPS_OPTIONS: list[tuple[str, int | None]] = [
    ("30 FPS (Mas fresco / estable)", 30),
    ("45 FPS (Intermedio)", 45),
    ("60 FPS (Fluidez 60 Hz)", 60),
    ("Sin limite en Magpie", None),
]


class ActiveGuiSession:
    """Encapsula los recursos vivos de una sesion lanzada desde la GUI para rollback garantizado."""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root
        self.active = False
        self.session_id: str | None = None
        self.platform: Any = None
        self.tx: TransactionManager | None = None
        self.bus: TelemetryBus | None = None
        self.governor: ThermalGovernor | None = None
        self.bg_agent: BackgroundHardwareAgent | None = None
        self.collectors: list[Any] = []
        self.profile: Any = None
        self.safe_mode: bool = False
        self.disable_upscaler: bool = False
        self.bg_exclude_pids: set[int] = {os.getpid()}
        self.bg_exclude_names: set[str] = set()
        self.last_gov_event: dict[str, Any] | None = None


class IgpuForgeApp:
    """Aplicacion de escritorio 1-clic de iGPU-Forge."""

    def __init__(self, root: tk.Tk, repo_root: Path | None = None) -> None:
        self.root = root
        self.repo_root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
        self.session = ActiveGuiSession(self.repo_root)
        self._busy = False
        self._poll_job: str | None = None

        self.root.title(f"iGPU-Forge v{__version__} — Optimizador y Escalador iGPU (Sin Input Lag)")
        self.root.geometry("960x640")
        self.root.minsize(880, 580)
        self.root.configure(bg=BG_MAIN)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._configure_styles()
        self._build_ui()
        self._load_hardware_async()

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=BG_MAIN)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("TLabel", background=BG_MAIN, foreground=FG_TEXT, font=("Segoe UI", 10))
        style.configure("Card.TLabel", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=BG_CARD, foreground=FG_MUTED, font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=BG_MAIN, foreground=FG_TEXT, font=("Segoe UI", 15, "bold"))
        style.configure("Section.TLabel", background=BG_CARD, foreground=ACCENT_CYAN, font=("Segoe UI", 10, "bold"))
        style.configure("KpiVal.TLabel", background=BG_INPUT, foreground=FG_TEXT, font=("Segoe UI", 13, "bold"))
        style.configure("KpiLbl.TLabel", background=BG_INPUT, foreground=FG_MUTED, font=("Segoe UI", 8))
        style.configure(
            "TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_INPUT,
            foreground=FG_TEXT,
            arrowcolor=ACCENT_CYAN,
            borderwidth=0,
        )
        style.configure(
            "Card.TCheckbutton",
            background=BG_CARD,
            foreground=FG_TEXT,
            font=("Segoe UI", 9),
        )
        style.map("Card.TCheckbutton", background=[("active", BG_CARD)])
        style.configure(
            "Ram.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=ACCENT_GREEN,
            borderwidth=0,
            thickness=10,
        )

    def _build_ui(self) -> None:
        # Header
        header = tk.Frame(self.root, bg=BG_MAIN, padx=16, pady=12)
        header.pack(fill="x")

        left_hdr = tk.Frame(header, bg=BG_MAIN)
        left_hdr.pack(side="left", fill="x", expand=True)
        ttk.Label(left_hdr, text=f"iGPU-Forge v{__version__}", style="Title.TLabel").pack(anchor="w")
        self.hw_label_var = tk.StringVar(value="Detectando hardware (CPU, iGPU, RAM Flex Mode)...")
        tk.Label(
            left_hdr,
            textvariable=self.hw_label_var,
            bg=BG_MAIN,
            fg=FG_MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 0))

        self.status_badge = tk.Label(
            header,
            text="LISTO",
            bg=BG_INPUT,
            fg=ACCENT_CYAN,
            font=("Segoe UI", 10, "bold"),
            padx=14,
            pady=6,
        )
        self.status_badge.pack(side="right")

        # Main two-column body
        body = tk.Frame(self.root, bg=BG_MAIN, padx=16, pady=4)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=5)
        body.columnconfigure(1, weight=6)
        body.rowconfigure(0, weight=1)

        # LEFT COLUMN: Controls
        left_card = tk.Frame(body, bg=BG_CARD, padx=14, pady=14, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        ttk.Label(left_card, text="1. ESCALADO VISUAL (0% FRAME GEN / MINIMO INPUT LAG)", style="Section.TLabel").pack(anchor="w")

        tk.Label(left_card, text="Algoritmo de escalado:", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(8, 2))
        self.scale_var = tk.StringVar(value=SCALE_OPTIONS[0][0])
        self.scale_combo = ttk.Combobox(
            left_card,
            textvariable=self.scale_var,
            values=[lbl for lbl, _ in SCALE_OPTIONS],
            state="readonly",
        )
        self.scale_combo.pack(fill="x")

        sharp_row = tk.Frame(left_card, bg=BG_CARD)
        sharp_row.pack(fill="x", pady=(10, 2))
        tk.Label(sharp_row, text="Nitidez (Sharpness):", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(side="left")
        self.sharp_val_lbl = tk.Label(sharp_row, text="0.35", bg=BG_CARD, fg=ACCENT_CYAN, font=("Segoe UI", 9, "bold"))
        self.sharp_val_lbl.pack(side="right")
        self.sharp_var = tk.DoubleVar(value=0.35)
        tk.Scale(
            left_card,
            from_=0.0,
            to=1.0,
            resolution=0.05,
            orient="horizontal",
            variable=self.sharp_var,
            showvalue=False,
            bg=BG_CARD,
            fg=FG_TEXT,
            troughcolor=BG_INPUT,
            activebackground=ACCENT_CYAN,
            highlightthickness=0,
            command=lambda v: self.sharp_val_lbl.config(text=f"{float(v):.2f}"),
        ).pack(fill="x")

        tk.Label(left_card, text="Limite de FPS (pacing estable sin calor extra):", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(8, 2))
        self.fps_var = tk.StringVar(value=FPS_OPTIONS[0][0])
        self.fps_combo = ttk.Combobox(
            left_card,
            textvariable=self.fps_var,
            values=[lbl for lbl, _ in FPS_OPTIONS],
            state="readonly",
        )
        self.fps_combo.pack(fill="x")

        ttk.Label(left_card, text="2. CONTROL TERMICO Y REPARTO CPU <-> iGPU", style="Section.TLabel").pack(anchor="w", pady=(16, 0))

        tk.Label(left_card, text="Modo termico:", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(8, 2))
        self.thermal_var = tk.StringVar(value=THERMAL_OPTIONS[0][0])
        self.thermal_combo = ttk.Combobox(
            left_card,
            textvariable=self.thermal_var,
            values=[lbl for lbl, _ in THERMAL_OPTIONS],
            state="readonly",
        )
        self.thermal_combo.pack(fill="x")

        tk.Label(left_card, text="Preset de juego:", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(8, 2))
        self.preset_var = tk.StringVar(value=PRESET_OPTIONS[0][0])
        self.preset_combo = ttk.Combobox(
            left_card,
            textvariable=self.preset_var,
            values=[lbl for lbl, _ in PRESET_OPTIONS],
            state="readonly",
        )
        self.preset_combo.pack(fill="x")

        self.bg_agent_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            left_card,
            text="Agente EcoQoS + RAM Dual-Channel (ancla apps de fondo a E-cores)",
            variable=self.bg_agent_var,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(12, 2))

        self.safe_mode_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            left_card,
            text="Modo Seguro (solo monitoreo, sin tocar energia ni Magpie)",
            variable=self.safe_mode_var,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(2, 6))

        tk.Label(
            left_card,
            text="Uso rapido: pon el juego en Modo Ventana (720p/768p), haz clic en el juego y pulsa Alt + Shift + A para escalar a 1080p sin bordes.",
            bg=BG_INPUT,
            fg=FG_MUTED,
            font=("Segoe UI", 8),
            wraplength=360,
            justify="left",
            padx=8,
            pady=6,
        ).pack(fill="x", pady=(8, 0))

        # RIGHT COLUMN: Live Telemetry Dashboard
        right_card = tk.Frame(body, bg=BG_CARD, padx=14, pady=14, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        right_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

        ttk.Label(right_card, text="MONITOR EN TIEMPO REAL (CERO-OVERHEAD)", style="Section.TLabel").pack(anchor="w")

        self.game_name_var = tk.StringVar(value="Juego activo: Esperando sesion...")
        tk.Label(
            right_card,
            textvariable=self.game_name_var,
            bg=BG_CARD,
            fg=FG_TEXT,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(6, 8))

        # KPI Grid (2x3)
        kpi_grid = tk.Frame(right_card, bg=BG_CARD)
        kpi_grid.pack(fill="x")
        for c in range(3):
            kpi_grid.columnconfigure(c, weight=1)

        self.kpi_fps = self._make_kpi(kpi_grid, 0, 0, "FPS / 1% LOW", "-- / --")
        self.kpi_gpu = self._make_kpi(kpi_grid, 0, 1, "iGPU / VRAM", "--% / --G")
        self.kpi_watts = self._make_kpi(kpi_grid, 0, 2, "POTENCIA (PKG)", "-- W")
        self.kpi_watts_split = self._make_kpi(kpi_grid, 1, 0, "CPU W / iGPU W", "-- / -- W")
        self.kpi_magpie = self._make_kpi(kpi_grid, 1, 1, "ESCALADO MAGPIE", "INACTIVO")
        self.kpi_thermal = self._make_kpi(kpi_grid, 1, 2, "ESTADO TERMICO", "FRIO")

        # RAM Flex-Mode Bar
        ram_frame = tk.Frame(right_card, bg=BG_CARD)
        ram_frame.pack(fill="x", pady=(12, 4))
        self.ram_text_var = tk.StringVar(value="RAM Dual-Channel: -- / 16.0 GB")
        tk.Label(ram_frame, textvariable=self.ram_text_var, bg=BG_CARD, fg=FG_TEXT, font=("Segoe UI", 9)).pack(anchor="w")
        self.ram_bar = ttk.Progressbar(ram_frame, style="Ram.Horizontal.TProgressbar", maximum=100, value=0)
        self.ram_bar.pack(fill="x", pady=(4, 0))

        self.overhead_var = tk.StringVar(value="Gasto propio iGPU-Forge: -- MB RAM | --% CPU")
        tk.Label(right_card, textvariable=self.overhead_var, bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(6, 6))

        # Event Log
        tk.Label(right_card, text="Registro de eventos y seguridad:", bg=BG_CARD, fg=FG_MUTED, font=("Segoe UI", 8)).pack(anchor="w")
        self.log_box = tk.Text(
            right_card,
            height=9,
            bg=BG_INPUT,
            fg=FG_TEXT,
            font=("Consolas", 8),
            relief="flat",
            state="disabled",
            wrap="word",
            padx=8,
            pady=6,
        )
        self.log_box.pack(fill="both", expand=True, pady=(2, 0))

        # Footer Action Bar
        footer = tk.Frame(self.root, bg=BG_MAIN, padx=16, pady=12)
        footer.pack(fill="x")

        self.toggle_btn = tk.Button(
            footer,
            text="▶  ACTIVAR OPTIMIZACION Y MONITOR",
            command=self._on_toggle_session,
            bg=ACCENT_GREEN,
            fg="#08120B",
            activebackground="#16A34A",
            activeforeground="#08120B",
            font=("Segoe UI", 11, "bold"),
            relief="flat",
            padx=20,
            pady=10,
            cursor="hand2",
        )
        self.toggle_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.restore_btn = tk.Button(
            footer,
            text="↺  RESTAURAR WINDOWS (1 CLIC)",
            command=self._on_force_restore,
            bg=BG_INPUT,
            fg=FG_TEXT,
            activebackground="#334155",
            activeforeground=FG_TEXT,
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=16,
            pady=10,
            cursor="hand2",
        )
        self.restore_btn.pack(side="right")

    def _make_kpi(self, parent: tk.Frame, row: int, col: int, label: str, initial: str) -> tk.StringVar:
        box = tk.Frame(parent, bg=BG_INPUT, padx=10, pady=8)
        box.grid(row=row, column=col, sticky="nsew", padx=3, pady=3)
        ttk.Label(box, text=label, style="KpiLbl.TLabel").pack(anchor="w")
        var = tk.StringVar(value=initial)
        ttk.Label(box, textvariable=var, style="KpiVal.TLabel").pack(anchor="w", pady=(2, 0))
        return var

    def _append_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"

        def _do() -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.root.after(0, _do)

    def _set_badge(self, text: str, fg: str) -> None:
        self.root.after(0, lambda: self.status_badge.config(text=text, fg=fg))

    def _load_hardware_async(self) -> None:
        def _worker() -> None:
            try:
                platform = create_platform_adapter(self.repo_root)
                hw = detect_hardware(platform)
                ram_gb = hw.total_ram_mb / 1024.0 if hw.total_ram_mb else 0.0
                flex_txt = f"Flex {int(hw.dual_channel_ceiling_mb / 1024)}GB Dual-Ch" if hw.flex_mode and hw.dual_channel_ceiling_mb else hw.memory_topology
                summary = f"{hw.cpu_name}  ·  {hw.igpu.name}  ·  {ram_gb:.0f} GB RAM ({flex_txt})  ·  {hw.monitor.width}x{hw.monitor.height}@{hw.monitor.refresh_rate_hz}Hz"
                self.root.after(0, lambda: self.hw_label_var.set(summary))
                self._append_log(f"Hardware detectado: {hw.igpu.name} | {ram_gb:.1f} GB RAM ({flex_txt}).")
            except Exception as exc:
                self.root.after(0, lambda: self.hw_label_var.set(f"Error detectando hardware: {exc}"))
                self._append_log(f"[AVISO] No se pudo sondear hardware: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _selected_value(self, options: list[tuple[str, Any]], label: str, default: Any) -> Any:
        for lbl, val in options:
            if lbl == label:
                return val
        return default

    def _on_toggle_session(self) -> None:
        if self._busy:
            return
        if self.session.active:
            self._stop_session_async()
        else:
            self._start_session_async()

    def _start_session_async(self) -> None:
        self._busy = True
        self._set_badge("INICIANDO...", ACCENT_AMBER)
        self.toggle_btn.config(state="disabled")

        scale_mode = self._selected_value(SCALE_OPTIONS, self.scale_var.get(), "sgsr")
        thermal_mode = self._selected_value(THERMAL_OPTIONS, self.thermal_var.get(), "screen-safe")
        preset_val = self._selected_value(PRESET_OPTIONS, self.preset_var.get(), "auto")
        fps_cap = self._selected_value(FPS_OPTIONS, self.fps_var.get(), 30)
        sharpness = round(float(self.sharp_var.get()), 2)
        safe_mode = bool(self.safe_mode_var.get())
        use_bg_agent = bool(self.bg_agent_var.get()) and not safe_mode
        disable_upscaler = safe_mode or (scale_mode == "none")

        def _worker() -> None:
            try:
                platform = create_platform_adapter(self.repo_root)
                state_dir = self.repo_root / "state"
                telemetry_dir = self.repo_root / "telemetry"

                # Dirty check previo
                probe_tx = TransactionManager(state_dir, platform, create_restore_upscaler_adapter(self.repo_root))
                if probe_tx.is_dirty():
                    self._append_log("Sesion previa pendiente detectada; restaurando antes de iniciar...")
                    probe_tx.restore(force=True, quiet=True)

                hw = detect_hardware(platform)
                engine = ProfileEngine(self.repo_root / "profiles")
                profile = engine.resolve(
                    hw,
                    thermal_mode=thermal_mode,
                    preset=None if preset_val == "auto" else preset_val,
                    scale_mode_override=None if scale_mode == "none" else scale_mode,
                    sharpness_override=sharpness,
                    fps_cap_override=fps_cap,
                )

                if not safe_mode and sys.platform == "win32":
                    magpie_check = MagpieUpscalerAdapter(get_magpie_dir(self.repo_root))
                    if not magpie_check.is_available() or not get_presentmon_path(self.repo_root).exists():
                        self._append_log("Descargando binarios portables (Magpie + PresentMon)...")
                        platform.bootstrap_tools(force=False)

                upscaler = create_upscaler_adapter(self.repo_root, safe_mode=disable_upscaler)
                tx = TransactionManager(state_dir, platform, upscaler)
                session_id = datetime.now(timezone.utc).strftime("sess-%Y%m%d-%H%M%S")

                bus = TelemetryBus(
                    session_id=session_id,
                    telemetry_dir=telemetry_dir,
                    dual_channel_ceiling_mb=profile.dual_channel_ceiling_mb,
                )
                collectors = create_telemetry_collectors(
                    self.repo_root,
                    dual_channel_ceiling_mb=profile.dual_channel_ceiling_mb,
                )

                def _on_step(payload: dict[str, Any]) -> dict[str, Any]:
                    return tx.apply_thermal_step_down(
                        cpu_boost_cap_pct=int(payload.get("cpu_boost_cap_pct", 70)),
                        perf_boost_mode=int(payload.get("perf_boost_mode", 0)),
                        cpu_freq_max_mhz=payload.get("cpu_freq_max_mhz"),
                        cpu_boost_cap1_pct=payload.get("cpu_boost_cap1_pct"),
                        cpu_freq_max1_mhz=payload.get("cpu_freq_max1_mhz"),
                    )

                governor = ThermalGovernor(
                    initial_boost_cap_pct=profile.cpu_boost_cap_pct,
                    initial_perf_boost_mode=profile.perf_boost_mode,
                    on_step_down=None if safe_mode else _on_step,
                    events_path=telemetry_dir / f"{session_id}_events.jsonl",
                    initial_freq_max_mhz=profile.cpu_freq_max_mhz,
                    initial_freq_max1_mhz=profile.cpu_freq_max1_mhz,
                    max_pkg_watts=profile.target_pkg_watts,
                    preserve_efficient_boost=(profile.thermal_mode in ("smart", "tdp-gpu")),
                )

                snapshot = tx.begin_session(
                    session_id=session_id,
                    profile=profile,
                    safe_mode=safe_mode,
                    target_process=None,
                )

                exclude_pids = {os.getpid()}
                if snapshot.get("watchdog_pid"):
                    try:
                        exclude_pids.add(int(snapshot["watchdog_pid"]))
                    except (TypeError, ValueError):
                        pass

                bg_agent: BackgroundHardwareAgent | None = None
                if use_bg_agent:
                    bg_agent = BackgroundHardwareAgent(cooldown_seconds=45.0)
                    bg_res = bg_agent.apply_background_eco(exclude_pids=exclude_pids, trim_ram=True)
                    self._append_log(
                        f"Agente EcoQoS: {bg_res.get('throttled_count', 0)} apps a E-cores | "
                        f"{bg_res.get('reclaimed_mb', 0.0):.1f} MB RAM Dual-Channel recuperados."
                    )

                started_cols: list[Any] = []
                for col in collectors:
                    try:
                        col.start(None, bus.publish)
                        started_cols.append(col)
                    except Exception as exc:
                        self._append_log(f"[AVISO] Colector {getattr(col, 'name', '?')}: {exc}")

                self.session.active = True
                self.session.session_id = session_id
                self.session.platform = platform
                self.session.tx = tx
                self.session.bus = bus
                self.session.governor = governor
                self.session.bg_agent = bg_agent
                self.session.collectors = started_cols
                self.session.profile = profile
                self.session.safe_mode = safe_mode
                self.session.disable_upscaler = disable_upscaler
                self.session.bg_exclude_pids = exclude_pids

                up_label = "Desactivado" if disable_upscaler else f"Magpie {profile.scale_mode.upper()} (Alt+Shift+A)"
                self._append_log(f"Sesion {session_id} ACTIVA | Termico={profile.thermal_mode.upper()} | {up_label}")

                def _ui_started() -> None:
                    self._busy = False
                    self.status_badge.config(text="ACTIVO", fg=ACCENT_GREEN)
                    self.toggle_btn.config(
                        state="normal",
                        text="■  DETENER Y RESTAURAR WINDOWS",
                        bg=ACCENT_RED,
                        fg="#FFFFFF",
                        activebackground="#DC2626",
                        activeforeground="#FFFFFF",
                    )
                    self._schedule_poll()

                self.root.after(0, _ui_started)
            except Exception as exc:
                self._append_log(f"[ERROR] No se pudo iniciar sesion: {exc}")

                def _ui_fail() -> None:
                    self._busy = False
                    self.status_badge.config(text="ERROR", fg=ACCENT_RED)
                    self.toggle_btn.config(state="normal")
                    messagebox.showerror("iGPU-Forge", f"No se pudo iniciar la sesion:\n{exc}")

                self.root.after(0, _ui_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _schedule_poll(self) -> None:
        if not self.session.active:
            return
        self._poll_once()
        self._poll_job = self.root.after(1000, self._schedule_poll)

    def _poll_once(self) -> None:
        bus = self.session.bus
        gov = self.session.governor
        if not bus or not gov:
            return

        live = bus.snapshot_live()
        gov_ev = gov.evaluate(live)
        if gov_ev is not None:
            self.session.last_gov_event = gov_ev
            ev_name = gov_ev.get("event")
            if ev_name == "THERMAL_STEP_DOWN":
                self._append_log(f"[Gobernador] Escalado termico aplicado ({gov_ev.get('trigger_reason', 'carga')}).")
            elif ev_name == "FLEX_MODE_BREACH":
                self._append_log("[Flex Mode] RAM sobre 16 GB Dual-Channel; intentando liberar apps de fondo...")

        if self.session.bg_agent is not None and live.get("in_dual_channel_zone") is False:
            excl_names = set(self.session.bg_exclude_names)
            if live.get("primary_game"):
                excl_names.add(str(live["primary_game"]).lower())
            r_res = self.session.bg_agent.reclaim_background_ram(
                exclude_pids=self.session.bg_exclude_pids,
                exclude_names=excl_names,
            )
            if not r_res.get("skipped") and float(r_res.get("reclaimed_mb") or 0.0) > 10.0:
                self._append_log(f"[Flex Mode] Recuperados {r_res['reclaimed_mb']:.0f} MB de RAM en apps de fondo.")

        # Actualizar UI
        game = live.get("primary_game") or "Esperando juego en primer plano..."
        self.game_name_var.set(f"Juego activo: {game}")

        fps = live.get("game_fps_live")
        p1 = live.get("game_fps_1pct_low")
        self.kpi_fps.set(f"{fps:.1f} / {p1:.1f}" if fps is not None and p1 is not None else "-- / --")

        gpu_u = live.get("gpu_util_pct")
        vram_mb = live.get("shared_vram_mb")
        gpu_txt = f"{gpu_u:.0f}%" if gpu_u is not None else "--%"
        vram_txt = f"{vram_mb / 1024.0:.1f}G" if vram_mb is not None else "--G"
        self.kpi_gpu.set(f"{gpu_txt} / {vram_txt}")

        pkg_w = live.get("pkg_watts")
        cpu_w = live.get("cpu_watts")
        igpu_w = live.get("igpu_watts")
        self.kpi_watts.set(f"{pkg_w:.1f} W" if pkg_w is not None else "-- W")
        c_txt = f"{cpu_w:.1f}" if cpu_w is not None else "--"
        g_txt = f"{igpu_w:.1f}" if igpu_w is not None else "--"
        self.kpi_watts_split.set(f"{c_txt} / {g_txt} W")

        if self.session.disable_upscaler:
            self.kpi_magpie.set("NATIVO")
        else:
            self.kpi_magpie.set("ESCALANDO" if live.get("magpie_scaling") else "EN ESPERA")

        t_state = live.get("thermal_state") or "FRIO"
        self.kpi_thermal.set(f"{t_state} (-{gov.step_down_count})")

        ram_mb = live.get("ram_used_mb")
        ceil_mb = live.get("dual_channel_ceiling_mb") or 16384.0
        if ram_mb is not None:
            pct = min(100.0, (ram_mb / ceil_mb) * 100.0) if ceil_mb > 0 else 0.0
            status = "OK" if ram_mb <= ceil_mb else "FLEX BREACH!"
            self.ram_text_var.set(f"RAM Dual-Channel: {ram_mb / 1024.0:.1f} / {ceil_mb / 1024.0:.1f} GB ({status})")
            self.ram_bar["value"] = pct

        t_ram = live.get("tool_ram_mb")
        t_cpu = live.get("tool_cpu_pct")
        if t_ram is not None and t_cpu is not None:
            self.overhead_var.set(f"Gasto propio iGPU-Forge: {t_ram:.1f} MB RAM | {t_cpu:.2f}% CPU (cero-fork)")

    def _stop_session_async(self, close_after: bool = False) -> None:
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None

        self._busy = True
        self._set_badge("RESTAURANDO...", ACCENT_AMBER)
        self.toggle_btn.config(state="disabled")

        def _worker() -> None:
            try:
                for col in self.session.collectors:
                    try:
                        col.stop()
                    except Exception:
                        pass
                self.session.collectors = []

                if self.session.bg_agent is not None:
                    bg_r = self.session.bg_agent.restore()
                    self._append_log(f"Agente EcoQoS: {bg_r.get('restored_count', 0)} procesos restaurados.")
                    self.session.bg_agent = None

                if self.session.bus is not None:
                    self.session.bus.save_summary()

                if self.session.tx is not None:
                    res = self.session.tx.restore(force=False, quiet=True)
                    self._append_log(f"Rollback Windows: {res.get('status')} ({res.get('elapsed_ms', 0)} ms).")
                    self.session.tx = None

                self.session.active = False
            except Exception as exc:
                self._append_log(f"[AVISO] Error al restaurar: {exc}")
            finally:
                def _ui_stopped() -> None:
                    self._busy = False
                    self.status_badge.config(text="LISTO", fg=ACCENT_CYAN)
                    self.toggle_btn.config(
                        state="normal",
                        text="▶  ACTIVAR OPTIMIZACION Y MONITOR",
                        bg=ACCENT_GREEN,
                        fg="#08120B",
                        activebackground="#16A34A",
                        activeforeground="#08120B",
                    )
                    if close_after:
                        self.root.destroy()

                self.root.after(0, _ui_stopped)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_force_restore(self) -> None:
        if self._busy:
            return
        if self.session.active:
            self._stop_session_async(close_after=False)
            return

        self._busy = True
        self._set_badge("RESTAURANDO...", ACCENT_AMBER)

        def _worker() -> None:
            try:
                platform = create_platform_adapter(self.repo_root)
                state_dir = self.repo_root / "state"
                tx = TransactionManager(state_dir, platform, create_restore_upscaler_adapter(self.repo_root))
                res = tx.restore(force=True, quiet=True)
                self._append_log(f"Restauracion manual: {res.get('status')} ({res.get('elapsed_ms', 0)} ms).")
            except Exception as exc:
                self._append_log(f"[ERROR] Restauracion manual fallo: {exc}")
            finally:
                self.root.after(0, lambda: (setattr(self, "_busy", False), self.status_badge.config(text="LISTO", fg=ACCENT_CYAN)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_close(self) -> None:
        if self.session.active:
            self._stop_session_async(close_after=True)
        else:
            self.root.destroy()


def launch_gui(repo_root: Path | None = None) -> int:
    root = tk.Tk()
    IgpuForgeApp(root, repo_root=repo_root)
    root.mainloop()
    return 0
