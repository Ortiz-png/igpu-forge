"""Pruebas unitarias del motor de perfiles y deteccion Flex Mode."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from igpu_forge.core.profile_engine import ProfileEngine, select_hardware_profile_id
from tests.fakes import make_entry_8gb_hw, make_high_apu_32gb_hw, make_mid_24gb_flex_hw


class TestProfileEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = ProfileEngine(REPO_ROOT / "profiles")

    def test_selects_mid_24gb_flex_and_computes_dual_channel_ceiling(self) -> None:
        hw = make_mid_24gb_flex_hw(refresh_hz=60)
        self.assertEqual(select_hardware_profile_id(hw), "mid-24gb-flex")

        resolved = self.engine.resolve(hw)
        self.assertEqual(resolved.id, "mid-24gb-flex")
        self.assertEqual(resolved.scale_mode, "fsr1")
        self.assertAlmostEqual(resolved.sharpness, 0.45)
        self.assertEqual(resolved.cpu_boost_cap_pct, 88)
        self.assertEqual(resolved.dual_channel_ceiling_mb, 16384.0)
        self.assertLessEqual(resolved.working_set_budget_mb, 14500)
        self.assertEqual(resolved.fps_cap, 60)

    def test_40fps_allowed_only_on_120hz_or_vrr(self) -> None:
        hw_60 = make_mid_24gb_flex_hw(refresh_hz=60, vrr=False)
        res_60 = self.engine.resolve(hw_60)
        self.assertNotEqual(res_60.fps_cap, 40)

        hw_120 = make_mid_24gb_flex_hw(refresh_hz=120, vrr=False)
        res_120 = self.engine.resolve(hw_120)
        self.assertEqual(res_120.fps_cap, 40)

    def test_selects_entry_low_vram_for_8gb_single_channel(self) -> None:
        hw = make_entry_8gb_hw()
        resolved = self.engine.resolve(hw)
        self.assertEqual(resolved.id, "entry-low-vram")
        self.assertEqual(resolved.scale_mode, "nis")
        self.assertAlmostEqual(resolved.sharpness, 0.30)
        self.assertEqual(resolved.cpu_boost_cap_pct, 85)
        self.assertEqual(resolved.working_set_budget_mb, 6144)

    def test_selects_high_modern_apu_for_780m_32gb(self) -> None:
        hw = make_high_apu_32gb_hw()
        resolved = self.engine.resolve(hw)
        self.assertEqual(resolved.id, "high-modern-apu")
        self.assertEqual(resolved.scale_mode, "fsr1")
        self.assertEqual(resolved.render_width, 1600)
        self.assertEqual(resolved.render_height, 900)
        self.assertEqual(resolved.cpu_boost_cap_pct, 98)

    def test_scale_mode_override_applies_mode_preset_and_game_profile(self) -> None:
        hw = make_mid_24gb_flex_hw()
        resolved = self.engine.resolve(
            hw,
            game_profile_id="generic-borderless-768p",
            scale_mode_override="nis",
        )
        self.assertEqual(resolved.game_profile_id, "generic-borderless-768p")
        self.assertEqual(resolved.scale_mode, "nis")
        self.assertAlmostEqual(resolved.sharpness, 0.35)
        self.assertEqual(resolved.render_width, 1366)
        self.assertEqual(resolved.render_height, 768)

    def test_invalid_scale_mode_raises(self) -> None:
        hw = make_mid_24gb_flex_hw()
        with self.assertRaises(ValueError):
            self.engine.resolve(hw, scale_mode_override="dlss-fake")


if __name__ == "__main__":
    unittest.main()
