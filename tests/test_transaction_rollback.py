"""Pruebas unitarias de TransactionManager: snapshot atomico, step-down termico, rollback y recuperacion dirty."""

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
from tests.fakes import FakePlatformAdapter, FakeUpscalerAdapter, make_mid_24gb_flex_hw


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

    def test_full_lifecycle_apply_four_power_controls_and_clean_restore(self) -> None:
        snap = self.tx.begin_session("sess-001", self.profile, safe_mode=False, target_process="Game.exe")
        self.assertEqual(snap["status"], "ACTIVE")
        self.assertEqual(snap["thermal_mode"], "cool")
        self.assertTrue(self.tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 80)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 0)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 2300)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 1)
        self.assertEqual(len(self.platform.watchdog_launches), 1)
        self.assertEqual(json.loads(self.magpie_cfg.read_text(encoding="utf-8"))["scale_mode"], "nis")

        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "CLEAN")
        self.assertFalse(self.tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 0)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 1)
        self.assertEqual(json.loads(self.magpie_cfg.read_text(encoding="utf-8"))["scale_mode"], "lanczos")

        # Idempotencia: segunda llamada no falla ni vuelve a restaurar
        res2 = self.tx.restore()
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["status"], "ALREADY_CLEAN")

    def test_thermal_step_down_preserves_original_power_snapshot_for_rollback(self) -> None:
        perf_profile = ProfileEngine(REPO_ROOT / "profiles").resolve(self.hw, thermal_mode="perf")
        self.tx.begin_session("sess-step", perf_profile, safe_mode=False)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 95)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 2)

        step_res = self.tx.apply_thermal_step_down(cpu_boost_cap_pct=75, perf_boost_mode=0)
        self.assertTrue(step_res["ok"])
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 75)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 0)

        snap = self.tx.load_snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap["previous_power"]["procthrottlemax_ac"], 100)
        self.assertEqual(snap["previous_power"]["perf_boost_mode_ac"], 3)
        self.assertEqual(snap["previous_power"]["intel_gfx_power_ac"], 1)
        self.assertEqual(len(snap["thermal_step_downs"]), 1)

        # Rollback debe restaurar el estado original previo a la sesion (100%, boost=3, gfx=1)
        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.intel_gfx_power_ac, 1)

    def test_rollback_triggered_automatically_on_upscaler_error(self) -> None:
        failing_upscaler = FakeUpscalerAdapter(config_path=self.magpie_cfg, fail_on_start=True)
        tx = TransactionManager(self.state_dir, self.platform, failing_upscaler)

        with self.assertRaises(RuntimeError):
            tx.begin_session("sess-fail", self.profile, safe_mode=False)

        self.assertFalse(tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.proc_freq_max_ac, 0)
        snap = tx.load_snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap["status"], "CLEAN")

    def test_dirty_snapshot_recovered_before_new_session(self) -> None:
        self.tx.begin_session("sess-crashed", self.profile, safe_mode=False)
        self.assertTrue(self.tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 80)

        # Nueva sesion debe restaurar el estado previo primero (100%) y luego volver a aplicar (80%)
        self.tx.begin_session("sess-fresh", self.profile, safe_mode=False)
        self.assertGreaterEqual(len(self.platform.restored_states), 1)
        self.assertEqual(self.platform.restored_states[0].procthrottlemax_ac, 100)
        self.assertEqual(self.platform.restored_states[0].perf_boost_mode_ac, 3)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 80)

        self.tx.restore()
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)
        self.assertEqual(self.platform.current_power.perf_boost_mode_ac, 3)

    def test_safe_mode_performs_no_system_or_upscaler_mutations(self) -> None:
        snap = self.tx.begin_session("sess-safe", self.profile, safe_mode=True)
        self.assertEqual(snap["status"], "ACTIVE")
        self.assertEqual(self.platform.applied_caps, [])
        self.assertEqual(self.platform.watchdog_launches, [])
        self.assertEqual(self.upscaler.started_count, 0)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)

        step_res = self.tx.apply_thermal_step_down(cpu_boost_cap_pct=70, perf_boost_mode=0)
        self.assertFalse(step_res["ok"])
        self.assertTrue(step_res.get("skipped"))
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)

        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "CLEAN")


if __name__ == "__main__":
    unittest.main()
