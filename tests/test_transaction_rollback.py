"""Pruebas unitarias de TransactionManager: snapshot atomico, 8 controles hibridos P/E-core + EPP y rollback."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from igpu_forge.core.profile_engine import ProfileEngine
from igpu_forge.core.transaction import TransactionManager
from tests.fakes import (
    FakePlatformAdapter,
    FakeUpscalerAdapter,
    make_high_apu_32gb_hw,
    make_mid_24gb_flex_hw,
)


class TestTransactionRollback(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.state_dir = self.tmp_path / "state"
        self.magpie_cfg = self.tmp_path / "vendor" / "magpie" / "config" / "config.json"
        self.magpie_cfg.parent.mkdir(parents=True, exist_ok=True)
        self.magpie_cfg.write_text('{"original": true, "scale_mode": "lanczos"}\n', encoding="utf-8")

        self.hw = make_mid_24gb_flex_hw()
        self.profile = ProfileEngine(REPO_ROOT / "profiles").resolve(self.hw, thermal_mode="cool")
        self.platform = FakePlatformAdapter(self.hw)
        self.upscaler = FakeUpscalerAdapter(config_path=self.magpie_cfg)
        self.tx = TransactionManager(self.state_dir, self.platform, self.upscaler)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_full_lifecycle_apply_eight_hybrid_power_controls_and_clean_restore(self) -> None:
        snap = self.tx.begin_session("sess-001", self.profile, safe_mode=False, target_process="Game.exe")
        self.assertEqual(snap["status"], "ACTIVE")
        self.assertEqual(snap["thermal_mode"], "cool")
        self.assertTrue(self.tx.is_dirty())
        # Verificar los 8 controles aplicados (cool hibrido)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 65)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 78)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 1400)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 2100)
        self.assertEqual(self.platform.current_power.perf_epp_ac, 85)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 70)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 1)
        self.assertEqual(len(self.platform.watchdog_launches), 1)
        self.assertEqual(json.loads(self.magpie_cfg.read_text(encoding="utf-8"))["scale_mode"], "nis")

        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "CLEAN")
        self.assertFalse(self.tx.is_dirty())
        # Verificar restauracion exacta bit a bit de los 8 controles (incl. AC/DC distintos en EPP)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 99)
        self.assertEqual(self.platform.current_power.procthrottlemax_dc, 99)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 100)
        self.assertEqual(self.platform.current_power.procthrottlemax1_dc, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.perf_boost_mode_dc, 3)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max_dc, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max1_dc, 0)
        self.assertEqual(self.platform.current_power.perf_epp_ac, 45)
        self.assertEqual(self.platform.current_power.perf_epp_dc, 50)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 45)
        self.assertEqual(self.platform.current_power.perf_epp1_dc, 50)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 1)
        self.assertEqual(self.platform.current_power.intel_gfx_power_dc, 1)
        self.assertEqual(json.loads(self.magpie_cfg.read_text(encoding="utf-8"))["scale_mode"], "lanczos")

        # Idempotencia: segunda llamada no falla ni vuelve a restaurar
        res2 = self.tx.restore()
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["status"], "ALREADY_CLEAN")

    def test_tdp_gpu_hybrid_apply_and_exact_rollback(self) -> None:
        tdp_profile = ProfileEngine(REPO_ROOT / "profiles").resolve(self.hw, thermal_mode="tdp-gpu")
        snap = self.tx.begin_session("sess-tdp", tdp_profile, safe_mode=False)
        self.assertEqual(snap["status"], "ACTIVE")

        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 70)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 85)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 1500)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 2500)
        self.assertEqual(self.platform.current_power.perf_epp_ac, 80)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 55)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 2)

        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 99)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 100)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 0)
        self.assertEqual(self.platform.current_power.perf_epp_ac, 45)
        self.assertEqual(self.platform.current_power.perf_epp_dc, 50)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 45)
        self.assertEqual(self.platform.current_power.perf_epp1_dc, 50)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 1)

    def test_non_hybrid_amd_hardware_leaves_hybrid_controls_none_without_error(self) -> None:
        amd_hw = make_high_apu_32gb_hw()
        amd_platform = FakePlatformAdapter(amd_hw)
        amd_profile = ProfileEngine(REPO_ROOT / "profiles").resolve(amd_hw, thermal_mode="tdp-gpu")
        amd_tx = TransactionManager(self.state_dir, amd_platform, self.upscaler)

        snap = amd_tx.begin_session("sess-amd", amd_profile, safe_mode=False)
        self.assertEqual(snap["status"], "ACTIVE")
        self.assertEqual(amd_platform.current_power.procthrottlemax_ac, 75)
        self.assertIsNone(amd_platform.current_power.procthrottlemax1_ac)
        self.assertIsNone(amd_platform.current_power.proc_freq_max1_ac)
        self.assertIsNone(amd_platform.current_power.perf_epp_ac)
        self.assertIsNone(amd_platform.current_power.perf_epp1_ac)
        self.assertIsNone(amd_platform.current_power.intel_gfx_power_ac)

        res = amd_tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(amd_platform.current_power.procthrottlemax_ac, 100)
        self.assertIsNone(amd_platform.current_power.perf_epp1_ac)

    def test_thermal_step_down_preserves_original_power_snapshot_for_rollback(self) -> None:
        perf_profile = ProfileEngine(REPO_ROOT / "profiles").resolve(self.hw, thermal_mode="perf")
        self.tx.begin_session("sess-step", perf_profile, safe_mode=False)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 95)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 25)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 2)

        step_res = self.tx.apply_thermal_step_down(
            cpu_boost_cap_pct=75,
            cpu_boost_cap1_pct=82,
            perf_boost_mode=0,
            cpu_freq_max_mhz=1500,
            cpu_freq_max1_mhz=2200,
            perf_epp1=65,
        )
        self.assertTrue(step_res["ok"])
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 75)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 82)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 1500)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 2200)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 65)

        snap = self.tx.load_snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap["previous_power"]["procthrottlemax_ac"], 99)
        self.assertEqual(snap["previous_power"]["procthrottlemax1_ac"], 100)
        self.assertEqual(snap["previous_power"]["perf_boost_mode_ac"], 3)
        self.assertEqual(snap["previous_power"]["proc_freq_max_ac"], 0)
        self.assertEqual(snap["previous_power"]["proc_freq_max1_ac"], 0)
        self.assertEqual(snap["previous_power"]["perf_epp1_ac"], 45)
        self.assertEqual(snap["previous_power"]["perf_epp1_dc"], 50)
        self.assertEqual(snap["previous_power"]["intel_gfx_power_ac"], 1)
        self.assertEqual(len(snap["thermal_step_downs"]), 1)
        self.assertEqual(snap["thermal_step_downs"][0]["cpu_boost_cap1_pct"], 82)
        self.assertEqual(snap["thermal_step_downs"][0]["cpu_freq_max1_mhz"], 2200)

        # Rollback debe restaurar el estado original previo a la sesion
        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 99)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 0)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 45)
        self.assertEqual(self.platform.current_power.perf_epp1_dc, 50)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 1)

    def test_rollback_triggered_automatically_on_upscaler_error(self) -> None:
        failing_upscaler = FakeUpscalerAdapter(config_path=self.magpie_cfg, fail_on_start=True)
        tx = TransactionManager(self.state_dir, self.platform, failing_upscaler)

        with self.assertRaises(RuntimeError):
            tx.begin_session("sess-fail", self.profile, safe_mode=False)

        self.assertFalse(tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 99)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 0)
        self.assertEqual(self.platform.current_power.perf_epp_ac, 45)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 45)
        snap = tx.load_snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap["status"], "CLEAN")

    def test_dirty_snapshot_recovered_before_new_session(self) -> None:
        self.tx.begin_session("sess-crashed", self.profile, safe_mode=False)
        self.assertTrue(self.tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 65)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 2100)

        # Nueva sesion debe restaurar el estado previo primero (99%/0MHz) y luego volver a aplicar (65%/2100MHz)
        self.tx.begin_session("sess-fresh", self.profile, safe_mode=False)
        self.assertGreaterEqual(len(self.platform.restored_states), 1)
        self.assertEqual(self.platform.restored_states[0].procthrottlemax_ac, 99)
        self.assertEqual(self.platform.restored_states[0].procthrottlemax1_ac, 100)
        self.assertEqual(self.platform.restored_states[0].perf_epp1_ac, 45)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 65)
        self.assertEqual(self.platform.current_power.proc_freq_max1_ac, 2100)

        self.tx.restore()
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 99)
        self.assertEqual(self.platform.current_power.procthrottlemax1_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.perf_epp1_ac, 45)

    def test_safe_mode_performs_no_system_or_upscaler_mutations(self) -> None:
        snap = self.tx.begin_session("sess-safe", self.profile, safe_mode=True)
        self.assertEqual(snap["status"], "ACTIVE")
        self.assertEqual(self.platform.applied_caps, [])
        self.assertEqual(self.platform.watchdog_launches, [])
        self.assertEqual(self.upscaler.started_count, 0)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 99)

        step_res = self.tx.apply_thermal_step_down(cpu_boost_cap_pct=70, perf_boost_mode=0)
        self.assertFalse(step_res["ok"])
        self.assertTrue(step_res.get("skipped"))
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 99)

        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "CLEAN")


if __name__ == "__main__":
    unittest.main()
