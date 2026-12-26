"""Adaptador de upscaler no-op (modo seguro o cuando no hay compositor disponible)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from igpu_forge.core.models import ConfigBackupRecord, ResolvedProfile


class NoopUpscalerAdapter:
    name = "noop"

    def is_available(self) -> bool:
        return True

    def apply_and_start(self, profile: ResolvedProfile, backup_dir: Path) -> dict[str, Any]:
        return {
            "ok": True,
            "backend": self.name,
            "started": False,
            "backups": [],
            "message": f"Upscaler noop activo (modo={profile.scale_mode}).",
        }

    def stop(self) -> dict[str, Any]:
        return {"ok": True, "backend": self.name, "stopped": False}

    def restore(self, backups: list[ConfigBackupRecord] | None = None) -> dict[str, Any]:
        return {"ok": True, "backend": self.name, "restored": True}
