"""Stub limpio de Gamescope para futura extension en Linux."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from igpu_forge.core.models import ConfigBackupRecord, ResolvedProfile


class GamescopeUpscalerAdapter:
    name = "gamescope"

    def is_available(self) -> bool:
        return sys.platform.startswith("linux") and shutil.which("gamescope") is not None

    def apply_and_start(self, profile: ResolvedProfile, backup_dir: Path) -> dict[str, Any]:
        return {
            "ok": False,
            "backend": self.name,
            "started": False,
            "backups": [],
            "message": "GamescopeUpscalerAdapter es un stub Linux en el MVP Windows.",
        }

    def stop(self) -> dict[str, Any]:
        return {"ok": True, "backend": self.name, "stopped": False}

    def restore(self, backups: list[ConfigBackupRecord] | None = None) -> dict[str, Any]:
        return {"ok": True, "backend": self.name, "restored": True}
