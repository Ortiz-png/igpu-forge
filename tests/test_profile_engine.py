"""Pruebas unitarias del motor de perfiles, modos termicos hibridos P/E-core + EPP, presets y Flex Mode."""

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

    def test_selects_mid_24gb_flex_with_cool_hybrid_default_and_dual_channel_ceiling(self) -> None:
        hw = make_mid_24gb_flex_hw(refresh_hz=60)
        self.assertEqual(select_hardware_profile_id(hw), "mid-24gb-flex")

        resolved = self.engine.resolve(hw)
        self.assertEqual(resolved.id, "mid-24gb-flex")
        self.assertEqual(resolved.thermal_mode, "cool")
        self.assertEqual(resolved.perf_boost_mode, 0)
        # E-cores (Class 0)
        self.assertEqual(resolved.cpu_boost_cap_pct, 65)
        self.assertEqual(resolved.cpu_freq_max_mhz, 1400)
        self.assertEqual(resolved.perf_epp, 85)
        # P-cores (Class 1)
        self.assertEqual(resolved.cpu_boost_cap1_pct, 78)
        self.assertEqual(resolved.cpu_freq_max1_mhz, 2100)
        self.assertEqual(resolved.perf_epp1, 70)
        # iGPU y escalado
        self.assertEqual(resolved.intel_gfx_power, 1)
        self.assertEqual(resolved.scale_mode, "nis")
        self.assertAlmostEqual(resolved.sharpness, 0.35)
        self.assertTrue(resolved.frame_rate_limiter_enabled)
        self.assertEqual(resolved.dual_channel_ceiling_mb, 16384.0)
        self.assertLessEqual(resolved.working_set_budget_mb, 14500)
        self.assertEqual(resolved.fps_cap, 60)

        as_dict = resolved.to_dict()["system_tuning"]
        self.assertEqual(as_dict["cpu_freq_max1_mhz"], 2100)
        self.assertEqual(as_dict["cpu_boost_cap1_pct"], 78)
        self.assertEqual(as_dict["perf_epp"], 85)
        self.assertEqual(as_dict["perf_epp1"], 70)

    def test_thermal_modes_balanced_and_perf_hybrid_fields(self) -> None:
        hw = make_mid_24gb_flex_hw(refresh_hz=60)

        balanced = self.engine.resolve(hw, thermal_mode="balanced")
        self.assertEqual(balanced.thermal_mode, "balanced")
        self.assertEqual(balanced.perf_boost_mode, 3)
        self.assertEqual(balanced.cpu_boost_cap_pct, 88)
        self.assertEqual(balanced.cpu_boost_cap1_pct, 92)
        self.assertEqual(balanced.cpu_freq_max_mhz, 0)
        self.assertEqual(balanced.cpu_freq_max1_mhz, 0)
        self.assertEqual(balanced.perf_epp, 60)
        self.assertEqual(balanced.perf_epp1, 45)
        self.assertEqual(balanced.intel_gfx_power, 1)
        self.assertEqual(balanced.scale_mode, "fsr1")
        self.assertAlmostEqual(balanced.sharpness, 0.45)
        self.assertFalse(balanced.frame_rate_limiter_enabled)

        perf = self.engine.resolve(hw, thermal_mode="perf")
        self.assertEqual(perf.thermal_mode, "perf")
        self.assertEqual(perf.perf_boost_mode, 3)
        self.assertEqual(perf.cpu_boost_cap_pct, 95)
        self.assertEqual(perf.cpu_boost_cap1_pct, 100)
        self.assertEqual(perf.cpu_freq_max_mhz, 0)
        self.assertEqual(perf.cpu_freq_max1_mhz, 0)
        self.assertEqual(perf.perf_epp, 50)
        self.assertEqual(perf.perf_epp1, 25)
        self.assertEqual(perf.intel_gfx_power, 2)
        self.assertEqual(perf.scale_mode, "fsr1")
        self.assertFalse(perf.frame_rate_limiter_enabled)

    def test_preset_heavy_loads_heavy_3d_cool_recipe(self) -> None:
        hw = make_mid_24gb_flex_hw(refresh_hz=60)
        resolved = self.engine.resolve(hw, thermal_mode="cool", preset="heavy")
        self.assertEqual(resolved.game_profile_id, "heavy-3d-cool")
        self.assertEqual(resolved.render_width, 1152)
        self.assertEqual(resolved.render_height, 648)
        self.assertEqual(resolved.scale_mode, "nis")
        self.assertAlmostEqual(resolved.sharpness, 0.35)
        self.assertEqual(resolved.fps_cap, 30)
        self.assertTrue(resolved.frame_rate_limiter_enabled)
        self.assertEqual(resolved.thermal_mode, "cool")
        self.assertEqual(resolved.perf_boost_mode, 0)
        self.assertEqual(resolved.cpu_freq_max_mhz, 1400)
        self.assertEqual(resolved.cpu_freq_max1_mhz, 2100)

    def test_fps_cap_override_updates_cap_and_enables_limiter(self) -> None:
        hw = make_mid_24gb_flex_hw(refresh_hz=60)
        resolved = self.engine.resolve(hw, thermal_mode="balanced", fps_cap_override=36)
        self.assertEqual(resolved.fps_cap, 36)
        self.assertTrue(resolved.frame_rate_limiter_enabled)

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
        self.assertEqual(resolved.thermal_mode, "cool")
        self.assertEqual(resolved.scale_mode, "nis")
        self.assertAlmostEqual(resolved.sharpness, 0.30)
        self.assertEqual(resolved.cpu_boost_cap_pct, 65)
        self.assertEqual(resolved.cpu_boost_cap1_pct, 75)
        self.assertEqual(resolved.cpu_freq_max_mhz, 1400)
        self.assertEqual(resolved.cpu_freq_max1_mhz, 2000)
        self.assertEqual(resolved.perf_epp, 85)
        self.assertEqual(resolved.perf_epp1, 72)
        self.assertEqual(resolved.working_set_budget_mb, 6144)

    def test_selects_high_modern_apu_for_780m_32gb(self) -> None:
        hw = make_high_apu_32gb_hw()
        resolved = self.engine.resolve(hw, thermal_mode="perf")
        self.assertEqual(resolved.id, "high-modern-apu")
        self.assertEqual(resolved.scale_mode, "fsr1")
        self.assertEqual(resolved.render_width, 1600)
        self.assertEqual(resolved.render_height, 900)
        self.assertEqual(resolved.cpu_boost_cap_pct, 95)
        self.assertEqual(resolved.cpu_boost_cap1_pct, 100)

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

    def test_smart_thermal_hybrid_and_max_visual_preset(self) -> None:
        hw = make_mid_24gb_flex_hw()
        resolved = self.engine.resolve(hw, thermal_mode="smart", preset="max")
        self.assertEqual(resolved.game_profile_id, "max-visual-native")
        self.assertEqual(resolved.thermal_mode, "smart")
        self.assertEqual(resolved.perf_boost_mode, 3)
        self.assertEqual(resolved.cpu_freq_max_mhz, 1800)
        self.assertEqual(resolved.cpu_freq_max1_mhz, 3100)
        self.assertEqual(resolved.cpu_boost_cap1_pct, 92)
        self.assertEqual(resolved.perf_epp, 70)
        self.assertEqual(resolved.perf_epp1, 45)
        self.assertEqual(resolved.intel_gfx_power, 2)
        self.assertEqual(resolved.render_width, 1920)
        self.assertEqual(resolved.render_height, 1080)
        self.assertFalse(resolved.frame_rate_limiter_enabled)

    def test_tdp_gpu_mode_shifts_hybrid_power_budget_to_igpu(self) -> None:
        hw = make_mid_24gb_flex_hw()
        resolved = self.engine.resolve(hw, thermal_mode="tdp-gpu")
        self.assertEqual(resolved.thermal_mode, "tdp-gpu")
        # E-cores (Class 0)
        self.assertEqual(resolved.cpu_freq_max_mhz, 1500)
        self.assertEqual(resolved.cpu_boost_cap_pct, 70)
        self.assertEqual(resolved.perf_epp, 80)
        # P-cores (Class 1)
        self.assertEqual(resolved.cpu_freq_max1_mhz, 2500)
        self.assertEqual(resolved.cpu_boost_cap1_pct, 85)
        self.assertEqual(resolved.perf_epp1, 55)
        self.assertEqual(resolved.perf_boost_mode, 3)
        # iGPU
        self.assertEqual(resolved.intel_gfx_power, 2)
        self.assertEqual(resolved.scale_mode, "nis")
        self.assertAlmostEqual(resolved.sharpness, 0.35)
        self.assertTrue(resolved.frame_rate_limiter_enabled)

    def test_screen_safe_mode_enables_efficiency_overlay_and_low_voltage_igpu(self) -> None:
        hw = make_mid_24gb_flex_hw()
        resolved = self.engine.resolve(hw, thermal_mode="screen-safe")
        self.assertEqual(resolved.thermal_mode, "screen-safe")
        self.assertEqual(resolved.power_overlay, "efficiency")
        self.assertEqual(resolved.intel_gfx_power, 0)
        self.assertEqual(resolved.perf_boost_mode, 0)
        self.assertEqual(resolved.cpu_freq_max_mhz, 1300)
        self.assertEqual(resolved.cpu_freq_max1_mhz, 2000)
        self.assertEqual(resolved.perf_epp, 90)
        self.assertEqual(resolved.perf_epp1, 75)
        self.assertTrue(resolved.frame_rate_limiter_enabled)

    def test_invalid_arguments_raise_value_error(self) -> None:
        hw = make_mid_24gb_flex_hw()
        with self.assertRaises(ValueError):
            self.engine.resolve(hw, scale_mode_override="dlss-fake")
        with self.assertRaises(ValueError):
            self.engine.resolve(hw, thermal_mode="nuclear")
        with self.assertRaises(ValueError):
            self.engine.resolve(hw, preset="ultra-fake")
        with self.assertRaises(ValueError):
            self.engine.resolve(hw, fps_cap_override=5)


if __name__ == "__main__":
    unittest.main()
