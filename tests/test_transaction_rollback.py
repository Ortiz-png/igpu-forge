"""Pruebas unitarias de TransactionManager: snapshot atomico, rollback y recuperacion dirty."""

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
        self.profile = ProfileEngine(REPO_ROOT / "profiles").resolve(self.hw)
        self.platform = FakePlatformAdapter(self.hw)
        self.upscaler = FakeUpscalerAdapter(config_path=self.magpie_cfg)
        self.tx = TransactionManager(self.state_dir, self.platform, self.upscaler)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_full_lifecycle_apply_and_clean_restore(self) -> None:
        snap = self.tx.begin_session("sess-001", self.profile, safe_mode=False, target_process="Game.exe")
        self.assertEqual(snap["status"], "ACTIVE")
        self.assertTrue(self.tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 88)
        self.assertEqual(len(self.platform.watchdog_launches), 1)
        self.assertEqual(json.loads(self.magpie_cfg.read_text(encoding="utf-8"))["scale_mode"], "fsr1")

        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "CLEAN")
        self.assertFalse(self.tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)
        self.assertEqual(json.loads(self.magpie_cfg.read_text(encoding="utf-8"))["scale_mode"], "lanczos")

        # Idempotencia: segunda llamada no falla ni vuelve a restaurar
        res2 = self.tx.restore()
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["status"], "ALREADY_CLEAN")

    def test_rollback_triggered_automatically_on_upscaler_error(self) -> None:
        failing_upscaler = FakeUpscalerAdapter(config_path=self.magpie_cfg, fail_on_start=True)
        tx = TransactionManager(self.state_dir, self.platform, failing_upscaler)

        with self.assertRaises(RuntimeError):
            tx.begin_session("sess-fail", self.profile, safe_mode=False)

        self.assertFalse(tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)
        snap = tx.load_snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap["status"], "CLEAN")

    def test_dirty_snapshot_recovered_before_new_session(self) -> None:
        # Simular crash previo dejando energia en 88% y snapshot ACTIVE
        self.tx.begin_session("sess-crashed", self.profile, safe_mode=False)
        self.assertTrue(self.tx.is_dirty())
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 88)

        # Nueva sesion debe restaurar el estado previo primero (100%) y luego volver a aplicar (88%)
        self.tx.begin_session("sess-fresh", self.profile, safe_mode=False)
        self.assertGreaterEqual(len(self.platform.restored_states), 1)
        self.assertEqual(self.platform.restored_states[0].procthrottlemax_ac, 100)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 88)

        self.tx.restore()
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)

    def test_safe_mode_performs_no_system_or_upscaler_mutations(self) -> None:
        snap = self.tx.begin_session("sess-safe", self.profile, safe_mode=True)
        self.assertEqual(snap["status"], "ACTIVE")
        self.assertEqual(self.platform.applied_caps, [])
        self.assertEqual(self.platform.watchdog_launches, [])
        self.assertEqual(self.upscaler.started_count, 0)
        self.assertEqual(self.platform.current_power.procthrottlemax_ac, 100)

        res = self.tx.restore()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "CLEAN")


if __name__ == "__main__":
    unittest.main()
