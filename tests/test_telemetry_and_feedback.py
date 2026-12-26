"""Unit and live-sensor tests for telemetry adapters, TelemetryBus, and feedback engine."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from igpu_forge.adapters.telemetry import (
    MangoHudCollector,
    NoopTelemetryCollector,
    PresentMonCollector,
    WinPerfCollector,
    parse_presentmon_row,
)
from igpu_forge.core.contracts import TelemetryCollector
from igpu_forge.core.feedback_engine import analyze_and_tune, parse_human_feedback
from igpu_forge.core.telemetry_bus import TelemetryBus, load_latest_summary


def _make_reference_profile() -> dict:
    return {
        "id": "mid-24gb-flex",
        "name": "Mid iGPU / 24 GB Flex Mode",
        "game_profile_id": "generic-borderless-768p",
        "upscaler": {
            "scale_mode": "fsr1",
            "sharpness": 0.45,
            "hotkey": "Win+Shift+A",
            "vsync": True,
        },
        "render": {"width": 1366, "height": 768},
        "target_display": {"width": 1920, "height": 1080},
        "frame_pacing": {"fps_cap": 60},
        "system_tuning": {
            "cpu_boost_cap_pct": 88,
            "working_set_budget_mb": 14500,
            "flex_mode_aware": True,
            "dual_channel_ceiling_mb": 16384.0,
        },
        "notes": [],
    }


class TestPresentMonParser(unittest.TestCase):
    def test_parse_presentmon_v2_row(self) -> None:
        row = {
            "Application": "Hades.exe",
            "FrameTime": "16.667",
            "DisplayLatency": "22.5",
            "CPUBusy": "7.2",
            "GPUBusy": "12.4",
        }
        sample = parse_presentmon_row(row, dual_channel_ceiling_mb=16384.0)
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertEqual(sample["source"], "presentmon")
        self.assertEqual(sample["process_name"], "Hades.exe")
        self.assertAlmostEqual(sample["frametime_ms"], 16.667, places=3)
        self.assertAlmostEqual(sample["fps"], 60.0, places=1)
        self.assertAlmostEqual(sample["display_latency_ms"], 22.5, places=2)
        self.assertAlmostEqual(sample["cpu_busy_ms"], 7.2, places=2)
        self.assertAlmostEqual(sample["gpu_busy_ms"], 12.4, places=2)
        self.assertEqual(sample["ram_dual_channel_ceiling_mb"], 16384.0)

    def test_parse_presentmon_v1_row(self) -> None:
        row = {
            "Application": "HollowKnight.exe",
            "MsBetweenPresents": "20.0",
            "MsUntilDisplayed": "28.4",
            "MsCPUBusy": "6.1",
            "MsGPUBusy": "14.8",
        }
        sample = parse_presentmon_row(row)
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertEqual(sample["process_name"], "HollowKnight.exe")
        self.assertAlmostEqual(sample["frametime_ms"], 20.0, places=3)
        self.assertAlmostEqual(sample["fps"], 50.0, places=2)
        self.assertAlmostEqual(sample["display_latency_ms"], 28.4, places=2)
        self.assertAlmostEqual(sample["cpu_busy_ms"], 6.1, places=2)
        self.assertAlmostEqual(sample["gpu_busy_ms"], 14.8, places=2)

    def test_parse_invalid_rows_return_none(self) -> None:
        self.assertIsNone(parse_presentmon_row({"Application": "Game.exe", "FrameTime": "NA"}))
        self.assertIsNone(parse_presentmon_row({"Application": "Game.exe", "FrameTime": "0"}))
        self.assertIsNone(parse_presentmon_row({}))


class TestTelemetryBus(unittest.TestCase):
    def test_metrics_percentiles_stutter_flex_breaches_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            telemetry_dir = Path(tmpdir)
            bus = TelemetryBus(
                session_id="sess_001",
                telemetry_dir=telemetry_dir,
                dual_channel_ceiling_mb=16384.0,
            )

            # 989 normal frames at 16.0 ms (~62.5 FPS), 10 slow frames at 40.0 ms, 1 spike at 80.0 ms
            # Total 1000 frames:
            # - P99 index = 0.99 * 999 = 989.01 -> 40.0 ms -> 1% low = 25.0 FPS
            # - P99.9 index = 0.999 * 999 = 998.001 -> ~40.04 ms -> 0.1% low ~= 24.98 FPS
            # Let's use 1001 frames so index 990 = 40.0 ms (P99 exact) and index 1000 = 80.0 ms (P99.9 exact ~76ms)
            # Better yet: 990 normal (16.0 ms) + 10 slow (40.0 ms) + 1 severe spike (80.0 ms) = 1001 frames
            # rank(99.0) = 0.99 * 1000 = 990 -> sorted[990] = 40.0 -> fps_1pct_low = 25.0
            # rank(99.9) = 0.999 * 1000 = 999 -> sorted[999] = 40.0; make last 2 spikes 80.0 ms so sorted[999]=80.0!
            frametimes = [16.0] * 990 + [40.0] * 9 + [80.0] * 2
            for ft in frametimes:
                bus.publish(
                    {
                        "source": "presentmon",
                        "process_name": "TestGame.exe",
                        "frametime_ms": ft,
                        "display_latency_ms": 20.0,
                        "cpu_busy_ms": 6.0,
                        "gpu_busy_ms": 12.0,
                    }
                )

            # RAM & thermal samples (ceiling=16384 -> safe margin threshold=14848 MB)
            bus.publish({"source": "win_perf", "ram_used_mb": 13000.0, "gpu_util_pct": 80.0, "temp_c": 70.0})
            bus.publish({"source": "win_perf", "ram_used_mb": 15200.0, "gpu_util_pct": 96.0, "temp_c": 86.0})
            bus.publish({"source": "win_perf", "ram_used_mb": 16800.0, "gpu_util_pct": 98.0, "temp_c": 88.0})

            summary = bus.summarize()
            self.assertEqual(summary["session_id"], "sess_001")
            self.assertEqual(summary["sample_count"], 1004)
            self.assertEqual(summary["frame_sample_count"], 1001)

            expected_avg_ft = sum(frametimes) / len(frametimes)
            self.assertAlmostEqual(summary["frametime_avg_ms"], expected_avg_ft, places=2)
            self.assertAlmostEqual(summary["fps_avg"], 1000.0 / expected_avg_ft, places=1)
            self.assertAlmostEqual(summary["frametime_p99_ms"], 40.0, places=2)
            self.assertAlmostEqual(summary["fps_1pct_low"], 25.0, places=2)
            self.assertAlmostEqual(summary["fps_0_1pct_low"], 12.5, places=2)

            # Threshold = max(25.0, 2 * ~16.34) ~= 32.69 ms -> all 11 frames >= 40ms are stutter
            self.assertEqual(summary["stutter_frames"], 11)
            self.assertEqual(summary["flex_mode_breaches"], 2)
            self.assertAlmostEqual(summary["ram_peak_mb"], 16800.0, places=1)
            self.assertAlmostEqual(summary["temp_peak_c"], 88.0, places=1)
            self.assertEqual(summary["sources"], ["presentmon", "win_perf"])

            # Verify JSONL persistence
            jsonl_lines = bus.jsonl_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(jsonl_lines), 1004)
            first_record = json.loads(jsonl_lines[0])
            self.assertEqual(first_record["source"], "presentmon")

            # Verify summary save and load_latest_summary
            summary_path = bus.save_summary()
            self.assertTrue(summary_path.is_file())
            latest = load_latest_summary(telemetry_dir)
            self.assertIsNotNone(latest)
            assert latest is not None
            self.assertEqual(latest["session_id"], "sess_001")
            self.assertEqual(latest["stutter_frames"], 11)

    def test_thread_safe_concurrent_publish(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bus = TelemetryBus("concurrent", Path(tmpdir))

            def worker(worker_id: int) -> None:
                for _ in range(25):
                    bus.publish({"source": f"w{worker_id}", "frametime_ms": 16.67})

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            summary = bus.summarize()
            self.assertEqual(summary["sample_count"], 100)
            self.assertEqual(summary["frame_sample_count"], 100)


class TestCollectors(unittest.TestCase):
    def test_protocol_conformance_and_stubs(self) -> None:
        noop = NoopTelemetryCollector()
        mango = MangoHudCollector()
        pm = PresentMonCollector(Path("nonexistent_presentmon.exe"))
        wp = WinPerfCollector(dual_channel_ceiling_mb=16384.0)

        for collector in (noop, mango, pm, wp):
            self.assertIsInstance(collector, TelemetryCollector)

        self.assertTrue(noop.is_available())
        self.assertFalse(pm.is_available())
        if sys.platform == "win32":
            self.assertFalse(mango.is_available())
            self.assertTrue(wp.is_available())

    @unittest.skipUnless(sys.platform == "win32", "Windows-only live sensor test")
    def test_win_perf_live_sample_on_windows(self) -> None:
        collector = WinPerfCollector(dual_channel_ceiling_mb=16384.0, interval_s=0.3)
        self.assertTrue(collector.is_available())

        # Synchronous live capture
        sample = collector.collect_once(force_cim=True)
        self.assertEqual(sample["source"], "win_perf")
        self.assertIsNotNone(sample["ram_used_mb"])
        self.assertGreater(sample["ram_used_mb"], 256.0)
        self.assertIsInstance(sample["in_dual_channel_zone"], bool)
        if sample["temp_c"] is not None:
            self.assertGreater(sample["temp_c"], 5.0)
            self.assertLess(sample["temp_c"], 120.0)
        if sample["gpu_util_pct"] is not None:
            self.assertGreaterEqual(sample["gpu_util_pct"], 0.0)
            self.assertLessEqual(sample["gpu_util_pct"], 100.0)

        # Background thread start/stop
        received: list[dict] = []
        event = threading.Event()

        def on_sample(item: dict) -> None:
            received.append(item)
            event.set()

        collector.start(target_process=None, on_sample=on_sample)
        try:
            self.assertTrue(event.wait(timeout=5.0), "WinPerfCollector did not emit a live sample in time")
        finally:
            collector.stop()

        self.assertGreaterEqual(len(received), 1)
        self.assertGreater(received[0]["ram_used_mb"], 256.0)


class TestFeedbackEngine(unittest.TestCase):
    def test_parse_4line_template_and_free_text(self) -> None:
        text = (
            "Fluidez: con tirones al girar la cámara\n"
            "Imagen: algo borrosa a lo lejos\n"
            "Latencia: se siente pesada\n"
            "Térmica: caliente y ventilador fuerte\n"
        )
        parsed = parse_human_feedback(text)
        self.assertEqual(parsed["fluency"], "stutter")
        self.assertEqual(parsed["clarity"], "blurry")
        self.assertEqual(parsed["latency"], "sluggish")
        self.assertEqual(parsed["thermal"], "hot")

        halos_text = (
            "Fluidez: fluida\n"
            "Imagen: con halos artificiales\n"
            "Latencia: rápida\n"
            "Térmica: fresca\n"
        )
        parsed_halos = parse_human_feedback(halos_text)
        self.assertEqual(parsed_halos["fluency"], "smooth")
        self.assertEqual(parsed_halos["clarity"], "oversharpened")
        self.assertEqual(parsed_halos["latency"], "snappy")
        self.assertEqual(parsed_halos["thermal"], "cool")

    def test_flex_mode_stutter_scenario(self) -> None:
        profile = _make_reference_profile()
        feedback = parse_human_feedback(
            "Fluidez: tirones\nImagen: nítida\nLatencia: normal\nTérmica: tibia"
        )
        summary = {
            "fps_avg": 52.0,
            "fps_1pct_low": 21.0,
            "stutter_frames": 18,
            "flex_mode_breaches": 9,
            "ram_peak_mb": 16900.0,
            "dual_channel_ceiling_mb": 16384.0,
            "gpu_util_avg_pct": 89.0,
            "temp_peak_c": 76.0,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            result = analyze_and_tune(feedback, summary, profile, Path(tmpdir))
            self.assertTrue(Path(result["report_path"]).is_file())
            self.assertTrue(any("dual-channel" in h.lower() for h in result["hypotheses"]))

            tuned = result["next_profile_override"]
            self.assertLess(
                tuned["system_tuning"]["working_set_budget_mb"],
                profile["system_tuning"]["working_set_budget_mb"],
            )
            self.assertEqual(tuned["render"]["width"], 1280)
            self.assertEqual(tuned["render"]["height"], 720)
            # Original profile must remain untouched
            self.assertEqual(profile["render"]["width"], 1366)

    def test_blurry_and_oversharpened_scenarios(self) -> None:
        profile = _make_reference_profile()
        summary = {
            "fps_avg": 60.0,
            "fps_1pct_low": 55.0,
            "stutter_frames": 0,
            "flex_mode_breaches": 0,
            "gpu_util_avg_pct": 72.0,
            "temp_peak_c": 70.0,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            blurry_fb = parse_human_feedback(
                "Fluidez: fluida\nImagen: borrosa\nLatencia: rápida\nTérmica: fresca"
            )
            res_blur = analyze_and_tune(blurry_fb, summary, profile, Path(tmpdir))
            tuned_blur = res_blur["next_profile_override"]
            self.assertEqual(tuned_blur["render"]["width"], 1440)
            self.assertEqual(tuned_blur["render"]["height"], 810)
            self.assertAlmostEqual(tuned_blur["upscaler"]["sharpness"], 0.55, places=2)

            halos_fb = parse_human_feedback(
                "Fluidez: fluida\nImagen: con halos\nLatencia: rápida\nTérmica: fresca"
            )
            res_halos = analyze_and_tune(halos_fb, summary, profile, Path(tmpdir))
            tuned_halos = res_halos["next_profile_override"]
            self.assertAlmostEqual(tuned_halos["upscaler"]["sharpness"], 0.30, places=2)

    def test_high_latency_fsr1_switches_to_nis_and_caps_fps(self) -> None:
        profile = _make_reference_profile()
        feedback = parse_human_feedback(
            "Fluidez: fluida\nImagen: nítida\nLatencia: pesada y lenta\nTérmica: tibia"
        )
        summary = {
            "fps_avg": 58.0,
            "fps_1pct_low": 50.0,
            "stutter_frames": 0,
            "display_latency_avg_ms": 48.0,
            "gpu_util_avg_pct": 99.0,
            "flex_mode_breaches": 0,
            "temp_peak_c": 78.0,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            result = analyze_and_tune(feedback, summary, profile, Path(tmpdir))
            tuned = result["next_profile_override"]
            self.assertEqual(tuned["upscaler"]["scale_mode"], "nis")
            self.assertFalse(tuned["upscaler"]["vsync"])
            self.assertLess(tuned["frame_pacing"]["fps_cap"], 60)
            self.assertTrue(any("nis" in h.lower() for h in result["hypotheses"]))

    def test_overheating_reduces_cpu_boost_cap(self) -> None:
        profile = _make_reference_profile()
        feedback = parse_human_feedback(
            "Fluidez: fluida\nImagen: nítida\nLatencia: normal\nTérmica: caliente, ventilador fuerte"
        )
        summary = {
            "fps_avg": 59.0,
            "fps_1pct_low": 54.0,
            "stutter_frames": 0,
            "flex_mode_breaches": 0,
            "gpu_util_avg_pct": 84.0,
            "temp_peak_c": 91.0,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            result = analyze_and_tune(feedback, summary, profile, Path(tmpdir))
            tuned = result["next_profile_override"]
            self.assertEqual(tuned["system_tuning"]["cpu_boost_cap_pct"], 83)
            saved = json.loads(Path(result["report_path"]).read_text(encoding="utf-8"))
            self.assertEqual(saved["next_profile_override"]["system_tuning"]["cpu_boost_cap_pct"], 83)


if __name__ == "__main__":
    unittest.main()
