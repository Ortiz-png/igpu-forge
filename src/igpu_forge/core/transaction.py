"""Gestor transaccional de sesiones con snapshot atomico, watchdog y rollback garantizado."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from igpu_forge.core.config_patcher import ConfigPatcher, atomic_write_text
from igpu_forge.core.contracts import PlatformAdapter, UpscalerAdapter
from igpu_forge.core.models import ConfigBackupRecord, PowerState, ResolvedProfile

DIRTY_STATES = frozenset({"PREPARING", "ACTIVE", "RESTORING"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TransactionManager:
    """Coordina snapshot -> aplicacion reversible -> watchdog -> rollback en <2s."""

    def __init__(
        self,
        state_dir: Path,
        platform_adapter: PlatformAdapter,
        upscaler_adapter: UpscalerAdapter,
    ) -> None:
        self.state_dir = state_dir
        self.snapshot_path = state_dir / "session_snapshot.json"
        self.platform = platform_adapter
        self.upscaler = upscaler_adapter

    def load_snapshot(self) -> dict[str, Any] | None:
        if not self.snapshot_path.exists():
            return None
        try:
            return json.loads(self.snapshot_path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def is_dirty(self) -> bool:
        snap = self.load_snapshot()
        return bool(snap and snap.get("status") in DIRTY_STATES)

    def _write_snapshot(self, payload: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.snapshot_path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    def begin_session(
        self,
        session_id: str,
        profile: ResolvedProfile,
        safe_mode: bool = False,
        target_process: str | None = None,
        config_patches: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Inicia una sesion transaccional; si falla cualquier paso, revierte inmediatamente."""
        if self.is_dirty():
            self.restore(force=True, quiet=True)

        backup_dir = self.state_dir / "backups" / session_id
        previous_power = self.platform.get_power_state()

        snapshot: dict[str, Any] = {
            "session_id": session_id,
            "status": "PREPARING",
            "safe_mode": safe_mode,
            "orchestrator_pid": os.getpid(),
            "watchdog_pid": None,
            "target_process": target_process,
            "profile_id": profile.id,
            "game_profile_id": profile.game_profile_id,
            "thermal_mode": profile.thermal_mode,
            "scale_mode": profile.scale_mode,
            "fps_cap": profile.fps_cap,
            "started_at": _utc_now(),
            "previous_power": previous_power.to_dict(),
            "power_applied": False,
            "thermal_step_downs": [],
            "upscaler_backend": self.upscaler.name,
            "upscaler_started": False,
            "upscaler_backups": [],
            "config_backups": [],
        }
        self._write_snapshot(snapshot)

        try:
            if not safe_mode:
                wd_pid = self.platform.launch_watchdog(os.getpid(), self.snapshot_path)
                snapshot["watchdog_pid"] = wd_pid

                power_res = self.platform.apply_power_tuning(
                    profile.cpu_boost_cap_pct,
                    perf_boost_mode=profile.perf_boost_mode,
                    cpu_freq_max_mhz=profile.cpu_freq_max_mhz,
                    intel_gfx_power=profile.intel_gfx_power,
                    cpu_boost_cap1_pct=profile.cpu_boost_cap1_pct,
                    cpu_freq_max1_mhz=profile.cpu_freq_max1_mhz,
                    perf_epp=profile.perf_epp,
                    perf_epp1=profile.perf_epp1,
                    power_overlay=profile.power_overlay,
                )
                snapshot["power_applied"] = bool(power_res.get("ok", False))
                snapshot["power_apply_result"] = power_res

                if self.upscaler.is_available():
                    up_res = self.upscaler.apply_and_start(profile, backup_dir)
                    serialized_backups = [
                        b.to_dict() if isinstance(b, ConfigBackupRecord) else b
                        for b in (up_res.get("backups") or [])
                    ]
                    clean_up_res = dict(up_res)
                    clean_up_res["backups"] = serialized_backups
                    snapshot["upscaler_started"] = bool(up_res.get("started", False))
                    snapshot["upscaler_result"] = clean_up_res
                    snapshot["upscaler_backups"] = serialized_backups

                patch_records: list[dict[str, Any]] = []
                for patch in (config_patches or []):
                    target = Path(patch["path"])
                    fmt = str(patch.get("format", "json")).lower()
                    updates = patch.get("updates") or {}
                    if fmt == "json":
                        rec = ConfigPatcher.patch_json(target, updates, backup_dir)
                    elif fmt == "ini":
                        rec = ConfigPatcher.patch_ini(target, updates, backup_dir)
                    else:
                        raise ValueError(f"Formato de parche no soportado: {fmt}")
                    patch_records.append(rec.to_dict())
                snapshot["config_backups"] = patch_records

            snapshot["status"] = "ACTIVE"
            self._write_snapshot(snapshot)
            return snapshot
        except Exception:
            self._write_snapshot(snapshot)
            self.restore(force=True, quiet=True)
            raise

    def apply_thermal_step_down(
        self,
        cpu_boost_cap_pct: int,
        perf_boost_mode: int = 0,
        cpu_freq_max_mhz: int | None = None,
        cpu_boost_cap1_pct: int | None = None,
        cpu_freq_max1_mhz: int | None = None,
        perf_epp: int | None = None,
        perf_epp1: int | None = None,
    ) -> dict[str, Any]:
        """Aplica un escalon termico reversible en caliente sin alterar previous_power."""
        snap = self.load_snapshot()
        if not snap or snap.get("status") != "ACTIVE":
            return {"ok": False, "error": "No hay sesion activa para aplicar step-down termico."}
        if snap.get("safe_mode"):
            return {"ok": False, "skipped": True, "reason": "safe_mode"}

        clamped_cap = max(50, min(100, int(cpu_boost_cap_pct)))
        boost_val = max(0, min(6, int(perf_boost_mode)))
        freq_val = max(0, int(cpu_freq_max_mhz)) if cpu_freq_max_mhz is not None else None
        cap1_val = max(50, min(100, int(cpu_boost_cap1_pct))) if cpu_boost_cap1_pct is not None else None
        freq1_val = max(0, int(cpu_freq_max1_mhz)) if cpu_freq_max1_mhz is not None else None
        epp_val = max(0, min(100, int(perf_epp))) if perf_epp is not None else None
        epp1_val = max(0, min(100, int(perf_epp1))) if perf_epp1 is not None else None
        res = self.platform.apply_power_tuning(
            clamped_cap,
            perf_boost_mode=boost_val,
            cpu_freq_max_mhz=freq_val,
            cpu_boost_cap1_pct=cap1_val,
            cpu_freq_max1_mhz=freq1_val,
            perf_epp=epp_val,
            perf_epp1=epp1_val,
        )

        # Jamas sobreescribir previous_power; solo registrar el evento de step-down
        step_entry = {
            "timestamp": _utc_now(),
            "cpu_boost_cap_pct": clamped_cap,
            "cpu_boost_cap1_pct": cap1_val,
            "perf_boost_mode": boost_val,
            "cpu_freq_max_mhz": freq_val,
            "cpu_freq_max1_mhz": freq1_val,
            "perf_epp": epp_val,
            "perf_epp1": epp1_val,
            "ok": bool(res.get("ok", False)),
        }
        steps = list(snap.get("thermal_step_downs") or [])
        steps.append(step_entry)
        snap["thermal_step_downs"] = steps
        if res.get("ok", False):
            snap["power_applied"] = True
        self._write_snapshot(snap)
        return {
            "ok": bool(res.get("ok", False)),
            "cpu_boost_cap_pct": clamped_cap,
            "cpu_boost_cap1_pct": cap1_val,
            "perf_boost_mode": boost_val,
            "cpu_freq_max_mhz": freq_val,
            "cpu_freq_max1_mhz": freq1_val,
            "perf_epp": epp_val,
            "perf_epp1": epp1_val,
            "result": res,
        }

    def restore(self, force: bool = False, quiet: bool = False) -> dict[str, Any]:
        """Revierte todos los cambios de forma idempotente y limpia el snapshot."""
        t0 = time.perf_counter()
        snap = self.load_snapshot()
        if not snap:
            return {
                "ok": True,
                "status": "ALREADY_CLEAN",
                "actions": [],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        if snap.get("status") == "CLEAN" and not force:
            return {
                "ok": True,
                "status": "ALREADY_CLEAN",
                "session_id": snap.get("session_id"),
                "actions": [],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        snap["status"] = "RESTORING"
        self._write_snapshot(snap)

        actions: list[dict[str, Any]] = []
        errors: list[str] = []

        # 1. Detener upscaler y restaurar su config portable
        upscaler_backups = [
            ConfigBackupRecord.from_dict(item)
            for item in (snap.get("upscaler_backups") or [])
            if isinstance(item, dict)
        ]
        try:
            if snap.get("upscaler_started") or upscaler_backups or force:
                up_restore = self.upscaler.restore(upscaler_backups)
                actions.append({"step": "upscaler_restore", "result": up_restore})
        except Exception as exc:
            errors.append(f"upscaler_restore: {exc}")

        # 2. Restaurar parches externos de configuracion
        config_backups = [
            ConfigBackupRecord.from_dict(item)
            for item in (snap.get("config_backups") or [])
            if isinstance(item, dict)
        ]
        if config_backups:
            try:
                patch_restore = ConfigPatcher.restore_all(config_backups)
                actions.append({"step": "config_restore", "result": patch_restore})
                for item in patch_restore:
                    if not item.get("ok", False):
                        errors.append(f"config_restore failed: {item}")
            except Exception as exc:
                errors.append(f"config_restore: {exc}")

        # 3. Restaurar plan de energia y los 8 controles powercfg completos (P/E-cores + EPP + iGPU)
        if snap.get("power_applied") or (force and snap.get("previous_power")):
            try:
                prev_power = PowerState.from_dict(snap.get("previous_power"))
                pwr_restore = self.platform.restore_power_state(prev_power)
                actions.append({"step": "power_restore", "result": pwr_restore})
                if not pwr_restore.get("ok", True):
                    errors.append(f"power_restore: {pwr_restore}")
            except Exception as exc:
                errors.append(f"power_restore: {exc}")

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        final_status = "CLEAN" if not errors else "FAILED"
        snap["status"] = final_status
        snap["restored_at"] = _utc_now()
        snap["restore_elapsed_ms"] = elapsed_ms
        snap["restore_errors"] = errors
        self._write_snapshot(snap)

        return {
            "ok": len(errors) == 0,
            "status": final_status,
            "session_id": snap.get("session_id"),
            "actions": actions,
            "errors": errors,
            "elapsed_ms": elapsed_ms,
            "quiet": quiet,
        }
