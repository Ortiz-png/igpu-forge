"""Pruebas unitarias de ConfigPatcher y generacion de configuracion portable de Magpie."""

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

from igpu_forge.adapters.upscaler.magpie import build_magpie_portable_config
from igpu_forge.core.config_patcher import ConfigPatcher, UnsafePathError, sha256_file
from igpu_forge.core.profile_engine import ProfileEngine
from tests.fakes import make_mid_24gb_flex_hw


class TestConfigPatcher(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.backup_dir = self.tmp_path / "backups"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_blocks_protected_executables_dlls_and_savegames(self) -> None:
        for bad_name in ("game.exe", "d3d11.dll", "driver.sys", "slot01.sav", "archive.pak"):
            with self.assertRaises(UnsafePathError):
                ConfigPatcher.patch_json(self.tmp_path / bad_name, {"a": 1}, self.backup_dir)

    def test_patch_json_and_restore_preserves_exact_sha256(self) -> None:
        target = self.tmp_path / "settings.json"
        original_content = '{\n  "audio": {"volume": 80},\n  "graphics": {"width": 1920}\n}\n'
        target.write_text(original_content, encoding="utf-8")
        orig_hash = sha256_file(target)

        rec = ConfigPatcher.patch_json(
            target,
            {"graphics": {"width": 1366, "height": 768}},
            self.backup_dir,
            merge=True,
        )
        patched = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(patched["audio"]["volume"], 80)
        self.assertEqual(patched["graphics"]["width"], 1366)
        self.assertEqual(patched["graphics"]["height"], 768)
        self.assertNotEqual(rec.original_sha256, rec.patched_sha256)

        restore_res = ConfigPatcher.restore_backup(rec)
        self.assertTrue(restore_res["ok"])
        self.assertEqual(sha256_file(target), orig_hash)

    def test_patch_nonexistent_json_removes_file_on_restore(self) -> None:
        target = self.tmp_path / "new_config.json"
        self.assertFalse(target.exists())

        rec = ConfigPatcher.patch_json(target, {"isPortableMode": True}, self.backup_dir)
        self.assertTrue(target.exists())
        self.assertFalse(rec.existed_before)

        res = ConfigPatcher.restore_backup(rec)
        self.assertTrue(res["ok"])
        self.assertFalse(target.exists())

    def test_patch_ini_preserves_case_and_restores_cleanly(self) -> None:
        target = self.tmp_path / "GameUserSettings.ini"
        target.write_text("[Scalability]\nResolutionSizeX=1920\nResolutionSizeY=1080\n", encoding="utf-8")
        orig_hash = sha256_file(target)

        rec = ConfigPatcher.patch_ini(
            target,
            {"Scalability": {"ResolutionSizeX": 1366, "ResolutionSizeY": 768}},
            self.backup_dir,
        )
        text = target.read_text(encoding="utf-8")
        self.assertIn("ResolutionSizeX = 1366", text)
        self.assertIn("ResolutionSizeY = 768", text)

        res = ConfigPatcher.restore_backup(rec)
        self.assertTrue(res["ok"])
        self.assertEqual(sha256_file(target), orig_hash)

    def test_magpie_portable_config_generates_valid_effects_and_frame_limiter(self) -> None:
        hw = make_mid_24gb_flex_hw()
        engine = ProfileEngine(REPO_ROOT / "profiles")
        expected_first_effect = {
            "sgsr": "SGSR",
            "fsr1": "FSR\\FSR_EASU",
            "nis": "NIS\\NIS",
            "cas": "CAS\\CAS_Scaling",
            "lanczos": "Lanczos",
        }
        for mode, expected_name in expected_first_effect.items():
            profile = engine.resolve(hw, scale_mode_override=mode)
            cfg = build_magpie_portable_config(profile)
            self.assertEqual(cfg["shortcuts"]["scale"], 3137)
            self.assertEqual(cfg["scalingModes"][0]["effects"][0]["name"], expected_name)
            self.assertEqual(cfg["profiles"][0]["scalingMode"], 0)
            self.assertTrue(cfg["profiles"][0]["3DGameMode"])
            self.assertFalse(cfg["profiles"][0]["disableDirectFlip"])
            self.assertTrue(cfg["profiles"][0]["frameRateLimiterEnabled"])
            self.assertEqual(cfg["profiles"][0]["maxFrameRate"], float(profile.fps_cap))

        sgsr_profile = engine.resolve(hw, scale_mode_override="sgsr", sharpness_override=0.35)
        sgsr_cfg = build_magpie_portable_config(sgsr_profile)
        sgsr_effect = sgsr_cfg["scalingModes"][0]["effects"][0]
        self.assertEqual(sgsr_effect["name"], "SGSR")
        self.assertEqual(sgsr_effect["scalingType"], 1)
        self.assertEqual(sgsr_effect["scale"], {"x": 1.0, "y": 1.0})
        self.assertEqual(sgsr_effect["parameters"]["EdgeSharpness"], 2.1)
        self.assertEqual(sgsr_effect["parameters"]["EdgeThreshold"], 8.0)
        mode_names = [m["name"] for m in sgsr_cfg["scalingModes"]]
        self.assertIn("igpu-forge SGSR (Ultra-Frio 1-Pase)", mode_names)

        # Clamping de EdgeSharpness en SGSR: min 0.5, max 6.0
        sgsr_low = build_magpie_portable_config(
            engine.resolve(hw, scale_mode_override="sgsr", sharpness_override=0.0)
        )
        self.assertEqual(sgsr_low["scalingModes"][0]["effects"][0]["parameters"]["EdgeSharpness"], 0.5)
        sgsr_high = build_magpie_portable_config(
            engine.resolve(hw, scale_mode_override="sgsr", sharpness_override=1.0)
        )
        self.assertEqual(sgsr_high["scalingModes"][0]["effects"][0]["parameters"]["EdgeSharpness"], 6.0)

        heavy_profile = engine.resolve(hw, thermal_mode="cool", preset="heavy")
        heavy_cfg = build_magpie_portable_config(heavy_profile)
        self.assertTrue(heavy_cfg["profiles"][0]["frameRateLimiterEnabled"])
        self.assertEqual(heavy_cfg["profiles"][0]["maxFrameRate"], 30.0)
        self.assertEqual(heavy_cfg["scalingModes"][0]["effects"][0]["name"], "NIS\\NIS")

        balanced_profile = engine.resolve(hw, thermal_mode="balanced")
        balanced_cfg = build_magpie_portable_config(balanced_profile)
        self.assertFalse(balanced_cfg["profiles"][0]["frameRateLimiterEnabled"])


if __name__ == "__main__":
    unittest.main()
