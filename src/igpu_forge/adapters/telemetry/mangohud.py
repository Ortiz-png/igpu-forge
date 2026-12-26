"""Clean Linux MangoHud telemetry adapter stub."""

from __future__ import annotations

import shutil
import sys
from typing import Any, Callable


class MangoHudCollector:
    """Stub collector for Linux MangoHud CSV log streaming (inactive on Windows)."""

    name = "mangohud"

    def __init__(self, dual_channel_ceiling_mb: float | None = None) -> None:
        self.dual_channel_ceiling_mb = dual_channel_ceiling_mb
        self._running = False

    def is_available(self) -> bool:
        if sys.platform != "linux":
            return False
        return shutil.which("mangohud") is not None

    def start(
        self,
        target_process: str | None,
        on_sample: Callable[[dict[str, Any]], None],
    ) -> None:
        _ = (target_process, on_sample)
        if not self.is_available():
            return
        self._running = True

    def stop(self) -> None:
        self._running = False
