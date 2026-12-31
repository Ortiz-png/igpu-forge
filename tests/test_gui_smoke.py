"""Pruebas smoke de la interfaz grafica de escritorio iGPU-Forge."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from igpu_forge.gui import FPS_OPTIONS, PRESET_OPTIONS, SCALE_OPTIONS, THERMAL_OPTIONS


class TestGuiSmoke(unittest.TestCase):
    def test_gui_option_tables_are_valid(self) -> None:
        scale_vals = {val for _, val in SCALE_OPTIONS}
        self.assertIn("sgsr", scale_vals)
        self.assertIn("nis", scale_vals)
        self.assertIn("fsr1", scale_vals)
        self.assertIn("none", scale_vals)

        thermal_vals = {val for _, val in THERMAL_OPTIONS}
        self.assertIn("screen-safe", thermal_vals)
        self.assertIn("tdp-gpu", thermal_vals)
        self.assertIn("cool", thermal_vals)

        preset_vals = {val for _, val in PRESET_OPTIONS}
        self.assertIn("auto", preset_vals)
        self.assertIn("heavy", preset_vals)
        self.assertIn("max", preset_vals)

        fps_vals = {val for _, val in FPS_OPTIONS}
        self.assertIn(30, fps_vals)
        self.assertIn(60, fps_vals)
        self.assertIn(None, fps_vals)


if __name__ == "__main__":
    unittest.main()
