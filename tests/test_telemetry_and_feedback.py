"""Unit and live-sensor tests for telemetry adapters, TelemetryBus, and feedback engine."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from igpu_forge.adapters.telemetry import (
    MangoHudCollector,
    NoopTelemetryCollector,
    PresentMonCollector,
    WinPerfCollector,
    parse_presentmon_row,
)
from igpu_forge.adapters.telemetry.intel_igcl import IntelIgclProbe
from igpu_forge.core.contracts import TelemetryCollector
from igpu_forge.core.feedback_engine import analyze_and_tune, parse_human_feedback
from igpu_forge.core.telemetry_bus import (
    TelemetryBus,
    analyze_jsonl_file,
    load_latest_summary,
)
from igpu_forge.core.thermal_governor import ThermalGovernor, compute_thermal_load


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

    def test_primary_game_isolation_and_enriched_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bus = TelemetryBus(
                session_id="sess_sotf",
                telemetry_dir=Path(tmpdir),
                dual_channel_ceiling_mb=16384.0,
            )
            base_ts = 1_798_250_000_000

            # Desktop noise: dwm.exe with huge idle frametimes + brave.exe + Magpie.exe
            for i in range(40):
                bus.publish(
                    {
                        "ts_ms": base_ts + i * 50,
                        "source": "presentmon",
                        "process_name": "dwm.exe",
                        "frametime_ms": 250.0,
                        "gpu_busy_ms": 1.2,
                        "display_latency_ms": 15.0,
                    }
                )
            for i in range(25):
                bus.publish(
                    {
                        "ts_ms": base_ts + i * 50,
                        "source": "presentmon",
                        "process_name": "brave.exe",
                        "frametime_ms": 180.0,
                        "gpu_busy_ms": 2.0,
                        "display_latency_ms": 18.0,
                    }
                )
            for i in range(15):
                bus.publish(
                    {
                        "ts_ms": base_ts + i * 50,
                        "source": "presentmon",
                        "process_name": "Magpie.exe",
                        "frametime_ms": 33.3,
                        "gpu_busy_ms": 4.0,
                        "display_latency_ms": 20.0,
                    }
                )

            # Actual game: SonsOfTheForest.exe at ~27 FPS (37 ms frametime)
            for i in range(60):
                bus.publish(
                    {
                        "ts_ms": base_ts + 2000 + i * 37,
                        "source": "presentmon",
                        "process_name": "SonsOfTheForest.exe",
                        "frametime_ms": 37.0 if i < 58 else 50.0,
                        "gpu_busy_ms": 35.5,
                        "cpu_busy_ms": 18.0,
                        "display_latency_ms": 46.0,
                    }
                )

            # WinPerf samples with frozen 27.85 C ACPI temp, high GPU/CPU, Flex Mode breach, self-overhead
            for i in range(6):
                bus.publish(
                    {
                        "ts_ms": base_ts + 2000 + i * 500,
                        "source": "win_perf",
                        "process_name": "SonsOfTheForest.exe",
                        "gpu_util_pct": 94.0 + (i % 4),
                        "cpu_util_pct": 62.0,
                        "cpu_freq_pct": 118.0 + i,
                        "ram_used_mb": 17500.0 + i * 100,
                        "temp_c": 27.85,
                        "thermal_sensor_static": True,
                        "tool_ram_mb": 22.5,
                        "tool_cpu_pct": 0.15,
                    }
                )

            summary = bus.summarize()
            self.assertEqual(summary["primary_game"], "SonsOfTheForest.exe")
            self.assertIsNotNone(summary["game_fps_avg"])
            self.assertGreater(summary["game_fps_avg"], 25.0)
            self.assertLess(summary["game_fps_avg"], 28.0)
            # Isolated game FPS must be used for fps_avg and must beat distorted all_processes_fps_avg
            self.assertEqual(summary["fps_avg"], summary["game_fps_avg"])
            self.assertEqual(summary["fps_1pct_low"], summary["game_fps_1pct_low"])
            self.assertLess(summary["all_processes_fps_avg"], summary["game_fps_avg"])
            self.assertIn("SonsOfTheForest.exe", summary["per_process"])
            self.assertIn("dwm.exe", summary["per_process"])
            self.assertIn("brave.exe", summary["per_process"])
            self.assertAlmostEqual(summary["game_gpu_busy_avg_ms"], 35.5, places=1)
            self.assertAlmostEqual(summary["game_display_latency_avg_ms"], 46.0, places=1)
            self.assertTrue(summary["thermal_sensor_static"])
            self.assertGreaterEqual(summary["thermal_load_index"], 85.0)
            self.assertEqual(summary["thermal_state"], "SATURADO")
            self.assertGreaterEqual(summary["gpu_util_p95_pct"], 96.0)
            self.assertAlmostEqual(summary["cpu_util_avg_pct"], 62.0, places=1)
            self.assertGreater(summary["cpu_freq_peak_pct"], 120.0)
            self.assertAlmostEqual(summary["tool_ram_avg_mb"], 22.5, places=1)
            self.assertAlmostEqual(summary["tool_cpu_avg_pct"], 0.15, places=2)

            # Verify analyze_jsonl_file matches summarize() on recorded file
            replayed = analyze_jsonl_file(bus.jsonl_path, dual_channel_ceiling_mb=16384.0)
            self.assertEqual(replayed["primary_game"], "SonsOfTheForest.exe")
            self.assertEqual(replayed["game_fps_avg"], summary["game_fps_avg"])
            self.assertEqual(replayed["fps_1pct_low"], summary["fps_1pct_low"])
            self.assertEqual(replayed["thermal_state"], summary["thermal_state"])
            self.assertTrue(replayed["thermal_sensor_static"])

    def test_snapshot_live_rolling_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bus = TelemetryBus("live_win", Path(tmpdir), dual_channel_ceiling_mb=16384.0)
            t0 = 1_798_260_000_000

            # Older frames at t0 (~20 FPS, 50 ms) — should fall outside 5 s window once t0 + 10s arrives
            for i in range(20):
                bus.publish(
                    {
                        "ts_ms": t0 + i * 50,
                        "source": "presentmon",
                        "process_name": "Hades.exe",
                        "frametime_ms": 50.0,
                        "gpu_busy_ms": 30.0,
                    }
                )

            # Recent frames at t0 + 10s (~60 FPS, 16.67 ms)
            t_recent = t0 + 10_000
            for i in range(30):
                bus.publish(
                    {
                        "ts_ms": t_recent + i * 16,
                        "source": "presentmon",
                        "process_name": "Hades.exe",
                        "frametime_ms": 16.67,
                        "gpu_busy_ms": 11.5,
                    }
                )
            bus.publish(
                {
                    "ts_ms": t_recent + 500,
                    "source": "win_perf",
                    "process_name": "Hades.exe",
                    "gpu_util_pct": 55.0,
                    "cpu_util_pct": 32.0,
                    "cpu_freq_pct": 92.0,
                    "ram_used_mb": 12400.0,
                    "temp_c": 27.85,
                    "thermal_sensor_static": True,
                    "tool_ram_mb": 21.0,
                    "tool_cpu_pct": 0.08,
                }
            )

            snap = bus.snapshot_live()
            self.assertEqual(snap["primary_game"], "Hades.exe")
            self.assertAlmostEqual(snap["game_fps_live"], 60.0, delta=0.5)
            self.assertAlmostEqual(snap["game_gpu_busy_ms"], 11.5, places=1)
            self.assertAlmostEqual(snap["gpu_util_pct"], 55.0, places=1)
            self.assertAlmostEqual(snap["cpu_util_pct"], 32.0, places=1)
            self.assertAlmostEqual(snap["cpu_freq_pct"], 92.0, places=1)
            self.assertAlmostEqual(snap["ram_used_mb"], 12400.0, places=1)
            self.assertTrue(snap["in_dual_channel_zone"])
            self.assertTrue(snap["thermal_sensor_static"])
            self.assertEqual(snap["thermal_state"], "TIBIO")
            self.assertAlmostEqual(snap["tool_ram_mb"], 21.0, places=1)
            self.assertEqual(snap["sample_count"], 51)

    def test_power_vram_magpie_and_gpu_clock_aggregation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bus = TelemetryBus("sess_v06", Path(tmpdir), dual_channel_ceiling_mb=16384.0)
            t0 = 1_798_270_000_000

            samples = [
                {
                    "ts_ms": t0,
                    "source": "win_perf",
                    "gpu_util_pct": 60.0,
                    "pkg_watts": 20.0,
                    "cpu_watts": 12.0,
                    "igpu_watts": 5.5,
                    "shared_vram_mb": 1024.5,
                    "magpie_scaling": False,
                    "gpu_clock_mhz": 900.0,
                },
                {
                    "ts_ms": t0 + 1000,
                    "source": "win_perf",
                    "gpu_util_pct": 85.0,
                    "pkg_watts": 30.0,
                    "cpu_watts": 16.0,
                    "igpu_watts": 9.5,
                    "shared_vram_mb": 2048.0,
                    "magpie_scaling": True,
                    "gpu_clock_mhz": 1150.0,
                },
                {
                    "ts_ms": t0 + 2000,
                    "source": "win_perf",
                    "gpu_util_pct": 92.0,
                    "pkg_watts": 34.0,
                    "cpu_watts": 18.0,
                    "igpu_watts": 11.0,
                    "shared_vram_mb": 1800.0,
                    "magpie_scaling": True,
                    "gpu_clock_mhz": 1250.0,
                },
                {
                    "ts_ms": t0 + 3000,
                    "source": "win_perf",
                    "gpu_util_pct": 70.0,
                    "pkg_watts": 24.0,
                    "cpu_watts": 14.0,
                    "igpu_watts": 6.0,
                    "shared_vram_mb": 1536.0,
                    "magpie_scaling": True,
                    "gpu_clock_mhz": 1100.0,
                },
            ]
            for s in samples:
                bus.publish(s)

            live = bus.snapshot_live()
            self.assertAlmostEqual(live["pkg_watts"], 27.0, places=2)
            self.assertAlmostEqual(live["cpu_watts"], 15.0, places=2)
            self.assertAlmostEqual(live["igpu_watts"], 8.0, places=2)
            self.assertAlmostEqual(live["shared_vram_mb"], 1536.0, places=1)
            self.assertTrue(live["magpie_scaling"])
            self.assertAlmostEqual(live["gpu_clock_mhz"], 1100.0, places=1)

            summary = bus.summarize()
            self.assertAlmostEqual(summary["pkg_watts_avg"], 27.0, places=2)
            self.assertAlmostEqual(summary["pkg_watts_peak"], 34.0, places=2)
            self.assertAlmostEqual(summary["cpu_watts_avg"], 15.0, places=2)
            self.assertAlmostEqual(summary["igpu_watts_avg"], 8.0, places=2)
            self.assertAlmostEqual(summary["shared_vram_peak_mb"], 2048.0, places=1)
            self.assertAlmostEqual(summary["magpie_scaling_pct"], 75.0, places=1)
            self.assertAlmostEqual(summary["gpu_clock_avg_mhz"], 1100.0, places=1)

            replayed = analyze_jsonl_file(bus.jsonl_path, dual_channel_ceiling_mb=16384.0)
            self.assertEqual(replayed["pkg_watts_avg"], summary["pkg_watts_avg"])
            self.assertEqual(replayed["pkg_watts_peak"], summary["pkg_watts_peak"])
            self.assertEqual(replayed["shared_vram_peak_mb"], summary["shared_vram_peak_mb"])
            self.assertEqual(replayed["magpie_scaling_pct"], summary["magpie_scaling_pct"])
            self.assertEqual(replayed["gpu_clock_avg_mhz"], summary["gpu_clock_avg_mhz"])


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

        try:
            # Verify zero-fork: subprocess.run / subprocess.Popen must NEVER be invoked
            with mock.patch.object(
                subprocess, "run", side_effect=AssertionError("WinPerfCollector must not fork subprocess.run")
            ), mock.patch.object(
                subprocess, "Popen", side_effect=AssertionError("WinPerfCollector must not fork subprocess.Popen")
            ):
                sample = collector.collect_once(force_cim=True)

            self.assertEqual(collector.pdh_error_count, 0, f"Unexpected PDH error: {collector.last_pdh_error}")
            self.assertEqual(sample["source"], "win_perf")
            self.assertIsNotNone(sample["ram_used_mb"])
            self.assertGreater(sample["ram_used_mb"], 256.0)
            self.assertIsInstance(sample["in_dual_channel_zone"], bool)
            self.assertIsNotNone(sample["gpu_util_pct"])
            self.assertGreaterEqual(sample["gpu_util_pct"], 0.0)
            self.assertLessEqual(sample["gpu_util_pct"], 100.0)
            self.assertIsNotNone(sample["cpu_util_pct"])
            self.assertGreaterEqual(sample["cpu_util_pct"], 0.0)
            self.assertLessEqual(sample["cpu_util_pct"], 100.0)
            self.assertIsNotNone(sample["cpu_freq_pct"])
            self.assertGreater(sample["cpu_freq_pct"], 0.0)
            self.assertIsNotNone(sample["tool_ram_mb"])
            self.assertGreater(sample["tool_ram_mb"], 5.0)
            self.assertIsNotNone(sample["tool_cpu_pct"])
            self.assertGreaterEqual(sample["tool_cpu_pct"], 0.0)
            self.assertIsInstance(sample["thermal_sensor_static"], bool)
            self.assertIsNotNone(sample["pkg_watts"], "Windows 11 EMI RAPL pkg_watts should be present")
            self.assertGreaterEqual(sample["pkg_watts"], 0.0)
            self.assertIn("cpu_watts", sample)
            self.assertIn("igpu_watts", sample)
            self.assertIsNotNone(sample["shared_vram_mb"], "GPU Adapter Memory shared_vram_mb should be present")
            self.assertGreaterEqual(sample["shared_vram_mb"], 0.0)
            self.assertIsInstance(sample["magpie_scaling"], bool)
            self.assertIn("gpu_clock_mhz", sample)
            if sample["temp_c"] is not None:
                self.assertGreater(sample["temp_c"], 5.0)
                self.assertLess(sample["temp_c"], 120.0)

            # Background thread start/stop
            received: list[dict] = []
            event = threading.Event()

            def on_sample(item: dict) -> None:
                received.append(item)
                event.set()

            collector.start(target_process=None, on_sample=on_sample)
            self.assertTrue(event.wait(timeout=5.0), "WinPerfCollector did not emit a live sample in time")
            self.assertEqual(collector.pdh_error_count, 0)
            self.assertGreaterEqual(len(received), 1)
            self.assertGreater(received[0]["ram_used_mb"], 256.0)
            self.assertIsNotNone(received[0]["tool_ram_mb"])
        finally:
            collector.stop()

    def test_intel_igcl_probe_init_read_and_idempotent_close(self) -> None:
        probe = IntelIgclProbe()
        try:
            self.assertIsInstance(probe.supported, bool)
            reading = probe.read()
            self.assertIn("temp_c", reading)
            self.assertIn("gpu_clock_mhz", reading)
            if reading["temp_c"] is not None:
                self.assertGreater(reading["temp_c"], -10.0)
                self.assertLess(reading["temp_c"], 140.0)
            if reading["gpu_clock_mhz"] is not None:
                self.assertGreater(reading["gpu_clock_mhz"], 0.0)
        finally:
            probe.close()
            # Idempotent second close must not raise
            probe.close()
        self.assertFalse(probe.supported)
        self.assertEqual(probe.read(), {"temp_c": None, "gpu_clock_mhz": None})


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

    def test_hot_feedback_with_static_acpi_recommends_cool_nis_and_heavy(self) -> None:
        profile = _make_reference_profile()
        feedback = parse_human_feedback(
            "Fluidez: con tirones\nImagen: nítida\nLatencia: normal\nTérmica: muy caliente y ventilador fuerte"
        )
        summary = {
            "primary_game": "SonsOfTheForest.exe",
            "game_fps_avg": 26.5,
            "game_fps_1pct_low": 14.0,
            "fps_avg": 26.5,
            "fps_1pct_low": 14.0,
            "stutter_frames": 30,
            "flex_mode_breaches": 120,
            "ram_peak_mb": 20500.0,
            "dual_channel_ceiling_mb": 16384.0,
            "gpu_util_avg_pct": 92.0,
            "gpu_util_p95_pct": 99.0,
            "temp_peak_c": 27.85,
            "thermal_sensor_static": True,
            "thermal_load_index": 91.5,
            "thermal_state": "SATURADO",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            result = analyze_and_tune(feedback, summary, profile, Path(tmpdir))
            tuned = result["next_profile_override"]
            self.assertEqual(tuned["upscaler"]["scale_mode"], "nis")
            self.assertEqual(tuned["system_tuning"]["cpu_boost_cap_pct"], 83)
            self.assertEqual(tuned["system_tuning"]["perf_boost_mode"], 0)
            self.assertIn("--thermal cool", result["recommended_command"])
            self.assertIn("--preset heavy", result["recommended_command"])


class TestThermalGovernor(unittest.TestCase):
    def test_compute_thermal_load_states_and_static_sensor(self) -> None:
        idx_cold, state_cold = compute_thermal_load(5.0, 2.0, 6.0, 55.0, 27.85, temp_static=True)
        self.assertLess(idx_cold, 35.0)
        self.assertEqual(state_cold, "FRIO")

        idx_warm, state_warm = compute_thermal_load(55.0, 15.0, 40.0, 90.0, 27.85, temp_static=True)
        self.assertGreaterEqual(idx_warm, 35.0)
        self.assertLess(idx_warm, 65.0)
        self.assertEqual(state_warm, "TIBIO")

        idx_hot, state_hot = compute_thermal_load(82.0, 24.0, 55.0, 105.0, 27.85, temp_static=True)
        self.assertGreaterEqual(idx_hot, 65.0)
        self.assertLess(idx_hot, 85.0)
        self.assertEqual(state_hot, "CALIENTE")

        # Static 27.85 C must NOT drag down saturated GPU/CPU load
        idx_sat, state_sat = compute_thermal_load(96.0, 38.0, 65.0, 118.0, 27.85, temp_static=True)
        self.assertGreaterEqual(idx_sat, 85.0)
        self.assertEqual(state_sat, "SATURADO")

        # Live high temp reinforces index when temp_static=False
        idx_live, state_live = compute_thermal_load(65.0, 18.0, 45.0, 95.0, 92.0, temp_static=False)
        self.assertGreaterEqual(idx_live, 85.0)
        self.assertEqual(state_live, "SATURADO")

    def test_governor_step_down_sustained_cooldown_max_and_floor(self) -> None:
        now = [100.0]
        applied: list[dict] = []

        def fake_clock() -> float:
            return now[0]

        def on_step_down(payload: dict) -> dict:
            applied.append(dict(payload))
            return {"ok": True, "applied": payload}

        with tempfile.TemporaryDirectory() as tmpdir:
            events_file = Path(tmpdir) / "governor_events.jsonl"
            gov = ThermalGovernor(
                initial_boost_cap_pct=78,
                initial_perf_boost_mode=1,
                on_step_down=on_step_down,
                events_path=events_file,
                sustained_seconds=20.0,
                cooldown_seconds=60.0,
                clock=fake_clock,
            )

            hot_snap = {"thermal_load_index": 84.0, "thermal_state": "CALIENTE", "in_dual_channel_zone": True}

            # At t=100 (0s sustained) and t=115 (15s sustained) -> no step-down yet
            self.assertIsNone(gov.evaluate(hot_snap))
            now[0] = 115.0
            self.assertIsNone(gov.evaluate(hot_snap))

            # At t=121 (21s sustained) -> Step-down #1: 78 -> 73, perf_boost_mode=0
            now[0] = 121.0
            ev1 = gov.evaluate(hot_snap)
            self.assertIsNotNone(ev1)
            assert ev1 is not None
            self.assertEqual(ev1["event"], "THERMAL_STEP_DOWN")
            self.assertEqual(ev1["to"], {"cpu_boost_cap_pct": 73, "perf_boost_mode": 0})
            self.assertEqual(len(applied), 1)

            # During cooldown (t=150, only 29s since step #1) -> blocked
            now[0] = 150.0
            self.assertIsNone(gov.evaluate(hot_snap))

            # After cooldown (t=185, 64s since step #1) -> Step-down #2: 73 -> 70 (clamped to floor 70!)
            now[0] = 185.0
            ev2 = gov.evaluate(hot_snap)
            self.assertIsNotNone(ev2)
            assert ev2 is not None
            self.assertEqual(ev2["event"], "THERMAL_STEP_DOWN")
            self.assertEqual(ev2["to"], {"cpu_boost_cap_pct": 70, "perf_boost_mode": 0})
            self.assertEqual(gov.current_boost_cap_pct, 70)
            self.assertEqual(gov.step_down_count, 2)

            # Max 2 step-downs reached -> t=300 must NOT step down again
            now[0] = 300.0
            self.assertIsNone(gov.evaluate(hot_snap))
            self.assertEqual(len(applied), 2)

            # Flex Mode breach event with cooldown
            breach_snap = {
                "thermal_load_index": 50.0,
                "thermal_state": "TIBIO",
                "in_dual_channel_zone": False,
                "ram_used_mb": 19200.0,
                "dual_channel_ceiling_mb": 16384.0,
                "primary_game": "SonsOfTheForest.exe",
            }
            ev_flex = gov.evaluate(breach_snap)
            self.assertIsNotNone(ev_flex)
            assert ev_flex is not None
            self.assertEqual(ev_flex["event"], "FLEX_MODE_BREACH")
            # Blocked during cooldown
            now[0] = 320.0
            self.assertIsNone(gov.evaluate(breach_snap))

            # Events persisted as JSONL
            lines = events_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 3)

    def test_build_and_save_diagnosis_heavy_aaa(self) -> None:
        gov = ThermalGovernor(initial_boost_cap_pct=88, initial_perf_boost_mode=1)
        summary = {
            "session_id": "sess-sotf",
            "primary_game": "SonsOfTheForest.exe",
            "game_fps_avg": 26.8,
            "game_fps_1pct_low": 15.2,
            "game_gpu_busy_avg_ms": 38.4,
            "gpu_util_avg_pct": 88.5,
            "gpu_util_p95_pct": 98.5,
            "cpu_util_avg_pct": 58.0,
            "cpu_freq_avg_pct": 112.0,
            "cpu_freq_peak_pct": 128.0,
            "ram_avg_mb": 18770.0,
            "ram_peak_mb": 20922.0,
            "dual_channel_ceiling_mb": 16384.0,
            "flex_mode_breaches": 627,
            "temp_peak_c": 27.85,
            "thermal_sensor_static": True,
            "thermal_load_index": 91.2,
            "thermal_state": "SATURADO",
            "tool_ram_avg_mb": 24.0,
            "tool_cpu_avg_pct": 0.12,
        }
        diagnosis = gov.build_diagnosis(summary, _make_reference_profile())
        self.assertEqual(diagnosis["bottleneck"], "FLEX_MODE_RAM_AND_GPU")
        self.assertEqual(diagnosis["recommended_command"], "igpu-forge.cmd start --thermal cool --preset heavy")
        self.assertTrue(diagnosis["thermal_sensor_static"])
        self.assertGreaterEqual(len(diagnosis["findings"]), 3)
        self.assertGreaterEqual(len(diagnosis["next_actions"]), 2)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = gov.save_diagnosis(diagnosis, Path(tmpdir) / "diagnosis.json")
            self.assertTrue(out_path.is_file())
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["bottleneck"], "FLEX_MODE_RAM_AND_GPU")

    def test_compute_thermal_load_anchored_by_pkg_watts(self) -> None:
        idx_tibio, state_tibio = compute_thermal_load(10.0, 4.0, 10.0, 50.0, pkg_watts=18.5)
        self.assertGreaterEqual(idx_tibio, 55.0)
        self.assertEqual(state_tibio, "TIBIO")

        idx_hot, state_hot = compute_thermal_load(15.0, 5.0, 15.0, 60.0, pkg_watts=25.0)
        self.assertGreaterEqual(idx_hot, 72.0)
        self.assertEqual(state_hot, "CALIENTE")

        idx_sat, state_sat = compute_thermal_load(20.0, 6.0, 20.0, 65.0, pkg_watts=33.0)
        self.assertGreaterEqual(idx_sat, 88.0)
        self.assertEqual(state_sat, "SATURADO")

    def test_governor_pcore_step_down_on_sustained_pkg_watts_and_diagnosis_power(self) -> None:
        now = [500.0]
        applied: list[dict] = []

        def fake_clock() -> float:
            return now[0]

        def on_step_down(payload: dict) -> dict:
            applied.append(dict(payload))
            return {"ok": True, "applied": payload}

        gov = ThermalGovernor(
            initial_boost_cap_pct=85,
            initial_perf_boost_mode=1,
            on_step_down=on_step_down,
            sustained_seconds=15.0,
            cooldown_seconds=45.0,
            initial_freq_max_mhz=3000,
            initial_freq_max1_mhz=2100,
            max_pkg_watts=26.0,
            preserve_efficient_boost=True,
            clock=fake_clock,
        )

        # Thermal index below 78, but pkg_watts > max_pkg_watts (29.5 W > 26.0 W)
        over_watts_snap = {
            "thermal_load_index": 70.0,
            "thermal_state": "CALIENTE",
            "pkg_watts": 29.5,
            "in_dual_channel_zone": True,
        }

        self.assertIsNone(gov.evaluate(over_watts_snap))
        now[0] = 510.0
        self.assertIsNone(gov.evaluate(over_watts_snap))

        # Sustained 16s >= 15s -> Step-down #1: P-core 2100 -> 1850 MHz, cap1 85 -> 80%, E-core unchanged (3000)
        now[0] = 516.0
        ev1 = gov.evaluate(over_watts_snap)
        self.assertIsNotNone(ev1)
        assert ev1 is not None
        self.assertEqual(ev1["event"], "THERMAL_STEP_DOWN")
        self.assertEqual(ev1["trigger_reason"], "pkg_watts")
        self.assertEqual(ev1["to"]["cpu_freq_max1_mhz"], 1850)
        self.assertEqual(ev1["to"]["cpu_boost_cap1_pct"], 80)
        self.assertEqual(ev1["to"]["cpu_freq_max_mhz"], 3000)
        self.assertEqual(ev1["to"]["perf_boost_mode"], 1)
        self.assertEqual(applied[0]["cpu_freq_max1_mhz"], 1850)
        self.assertEqual(applied[0]["cpu_boost_cap1_pct"], 80)

        # After cooldown (t=565, 49s >= 45s) -> Step-down #2: P-core 1850 -> 1700 MHz (floor!), cap1 80 -> 75%
        now[0] = 565.0
        ev2 = gov.evaluate(over_watts_snap)
        self.assertIsNotNone(ev2)
        assert ev2 is not None
        self.assertEqual(ev2["to"]["cpu_freq_max1_mhz"], 1700)
        self.assertEqual(ev2["to"]["cpu_boost_cap1_pct"], 75)
        self.assertEqual(gov.current_freq_max1_mhz, 1700)
        self.assertEqual(gov.current_boost_cap1_pct, 75)

        # Verify build_diagnosis includes real watts & shared VRAM peak findings
        diag = gov.build_diagnosis(
            {
                "session_id": "sess-watts",
                "gpu_util_avg_pct": 85.0,
                "pkg_watts_avg": 27.4,
                "pkg_watts_peak": 34.8,
                "cpu_watts_avg": 15.2,
                "igpu_watts_avg": 8.6,
                "shared_vram_peak_mb": 2450.5,
            },
            _make_reference_profile(),
        )
        findings_blob = "\n".join(diag["findings"])
        self.assertIn("27.4 W", findings_blob)
        self.assertIn("34.8 W", findings_blob)
        self.assertIn("15.2 W", findings_blob)
        self.assertIn("8.6 W", findings_blob)
        self.assertIn("2450.5 MB", findings_blob)


if __name__ == "__main__":
    unittest.main()
