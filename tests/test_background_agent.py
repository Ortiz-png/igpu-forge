"""Unit and live Windows tests for BackgroundHardwareAgent."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from igpu_forge.core.background_agent import (
    BELOW_NORMAL_PRIORITY_CLASS,
    NORMAL_PRIORITY_CLASS,
    SAFE_BACKGROUND_TARGETS,
    BackgroundHardwareAgent,
    is_eligible_background_process,
)


def _spawn_harmless_worker(alloc_mb: int = 8) -> subprocess.Popen[str]:
    """Spawn a short-lived harmless Python worker that holds memory and sleeps."""
    script = (
        "import sys, time\n"
        f"buf = bytearray({alloc_mb} * 1024 * 1024)\n"
        "for i in range(0, len(buf), 4096):\n"
        "    buf[i] = 1\n"
        "sys.stdout.write('READY\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    ready = proc.stdout.readline().strip()
    if ready != "READY":
        proc.terminate()
        proc.wait(timeout=5)
        raise RuntimeError(f"Worker failed to start cleanly: {ready!r}")
    return proc


def _terminate_worker(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    if proc.stdout is not None:
        proc.stdout.close()
    if proc.stderr is not None:
        proc.stderr.close()


class TestEligibilitySafetyFilter(unittest.TestCase):
    """Strict allowlist + denylist + foreground protection checks."""

    def test_accepts_safe_background_targets_when_not_foreground(self) -> None:
        for name in (
            "brave.exe",
            "Brave.exe",
            "discord.exe",
            "steamwebhelper.exe",
            "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
            "Antigravity IDE.exe",
            "msedgewebview2.exe",
            "Docker Desktop.exe",
        ):
            self.assertTrue(
                is_eligible_background_process(
                    pid=42000,
                    name=name,
                    exclude_pids=set(),
                    exclude_names=set(),
                    foreground_pid=55555,
                ),
                msg=f"Expected {name!r} to be eligible",
            )

    def test_rejects_foreground_process_even_if_allowlisted(self) -> None:
        self.assertFalse(
            is_eligible_background_process(
                pid=42000,
                name="brave.exe",
                exclude_pids=set(),
                exclude_names=set(),
                foreground_pid=42000,
            )
        )

    def test_rejects_current_pid_parent_pid_and_system_pids(self) -> None:
        self.assertFalse(
            is_eligible_background_process(
                pid=os.getpid(),
                name="brave.exe",
                exclude_pids=set(),
                exclude_names=set(),
                foreground_pid=None,
            )
        )
        self.assertFalse(
            is_eligible_background_process(
                pid=os.getppid(),
                name="brave.exe",
                exclude_pids=set(),
                exclude_names=set(),
                foreground_pid=None,
            )
        )
        for sys_pid in (0, 4, -1):
            self.assertFalse(
                is_eligible_background_process(
                    pid=sys_pid,
                    name="brave.exe",
                    exclude_pids=set(),
                    exclude_names=set(),
                    foreground_pid=None,
                )
            )

    def test_rejects_explicit_exclude_pids_and_names(self) -> None:
        self.assertFalse(
            is_eligible_background_process(
                pid=42001,
                name="discord.exe",
                exclude_pids={42001},
                exclude_names=set(),
                foreground_pid=None,
            )
        )
        self.assertFalse(
            is_eligible_background_process(
                pid=42002,
                name="Discord.EXE",
                exclude_pids=set(),
                exclude_names={"discord.exe"},
                foreground_pid=None,
            )
        )

    def test_rejects_system_tools_anticheat_and_games(self) -> None:
        blocked = (
            "dwm.exe",
            "csrss.exe",
            "explorer.exe",
            "audiodg.exe",
            "svchost.exe",
            "Magpie.exe",
            "PresentMon.exe",
            "PresentMon_x64.exe",
            "python.exe",
            "EasyAntiCheat_EOS.exe",
            "EasyAntiCheat.exe",
            "vgc.exe",
            "vgtray.exe",
            "BEService.exe",
            "BEDaisy.sys",
            "faceitservice.exe",
            "ricochet_ac.exe",
            "pncrt_svc.exe",
            "steam.exe",
            "Cyberpunk2077.exe",
            "VALORANT-Win64-Shipping.exe",
        )
        for name in blocked:
            self.assertFalse(
                is_eligible_background_process(
                    pid=42100,
                    name=name,
                    exclude_pids=set(),
                    exclude_names=set(),
                    foreground_pid=None,
                ),
                msg=f"Expected {name!r} to be rejected",
            )

    def test_safe_targets_are_all_lowercase(self) -> None:
        for name in SAFE_BACKGROUND_TARGETS:
            self.assertEqual(name, name.lower())


@unittest.skipUnless(sys.platform == "win32", "Live Win32 tests require Windows")
class TestBackgroundHardwareAgentLiveWin32(unittest.TestCase):
    """Live Win32 verification on harmless temporary Python subprocesses."""

    def test_toolhelp32_enumeration_finds_current_process_fast(self) -> None:
        agent = BackgroundHardwareAgent()
        self.assertTrue(agent.is_supported())

        t0 = time.perf_counter()
        procs = agent._enumerate_processes()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        pids = {pid for pid, _ in procs}
        self.assertIn(os.getpid(), pids)
        self.assertLess(elapsed_ms, 500.0)

    def test_live_eco_priority_trim_and_full_restore(self) -> None:
        proc = _spawn_harmless_worker(alloc_mb=12)
        agent = BackgroundHardwareAgent()
        try:
            initial_prio = agent._get_process_priority(proc.pid)
            self.assertEqual(initial_prio, NORMAL_PRIORITY_CLASS)

            applied = agent._apply_eco_to_pid(proc.pid, name="brave.exe", trim_ram=True)
            self.assertTrue(applied["ok"], msg=f"Unexpected failure: {applied}")
            self.assertTrue(applied["throttled"])
            self.assertTrue(applied["priority_changed"])
            self.assertTrue(applied["eco_applied"])
            self.assertTrue(applied["trimmed"])
            self.assertGreaterEqual(applied["reclaimed_mb"], 0.0)
            self.assertIsNone(applied["error"])

            throttled_prio = agent._get_process_priority(proc.pid)
            self.assertEqual(throttled_prio, BELOW_NORMAL_PRIORITY_CLASS)

            # Re-applying must preserve original_priority (NORMAL_PRIORITY_CLASS).
            reapplied = agent._apply_eco_to_pid(proc.pid, name="brave.exe", trim_ram=False)
            self.assertTrue(reapplied["ok"])
            self.assertEqual(agent._tracked[proc.pid].original_priority, NORMAL_PRIORITY_CLASS)

            # Restore must bring back NORMAL_PRIORITY_CLASS and disable EcoQoS cleanly.
            restored = agent.restore()
            self.assertTrue(restored["ok"], msg=f"Restore errors: {restored}")
            self.assertEqual(restored["restored_count"], 1)
            self.assertEqual(restored["exited_count"], 0)
            self.assertEqual(restored["errors"], [])

            final_prio = agent._get_process_priority(proc.pid)
            self.assertEqual(final_prio, NORMAL_PRIORITY_CLASS)

            # Second restore call must be an idempotent no-op.
            restored_again = agent.restore()
            self.assertEqual(
                restored_again,
                {"ok": True, "restored_count": 0, "exited_count": 0, "errors": []},
            )
        finally:
            agent.restore()
            _terminate_worker(proc)

    def test_restore_handles_already_exited_process_cleanly(self) -> None:
        proc = _spawn_harmless_worker(alloc_mb=2)
        agent = BackgroundHardwareAgent()
        try:
            applied = agent._apply_eco_to_pid(proc.pid, name="discord.exe", trim_ram=False)
            self.assertTrue(applied["ok"])

            _terminate_worker(proc)

            restored = agent.restore()
            self.assertTrue(restored["ok"])
            self.assertEqual(restored["restored_count"], 0)
            self.assertEqual(restored["exited_count"], 1)
            self.assertEqual(restored["errors"], [])
        finally:
            _terminate_worker(proc)

    def test_apply_background_eco_respects_filters_on_controlled_snapshot(self) -> None:
        proc = _spawn_harmless_worker(alloc_mb=8)
        agent = BackgroundHardwareAgent()
        fake_snapshot = [
            (os.getpid(), "brave.exe"),
            (55555, "brave.exe"),  # simulated foreground pid
            (66666, "EasyAntiCheat_EOS.exe"),
            (proc.pid, "steamwebhelper.exe"),
        ]
        try:
            with (
                mock.patch.object(agent, "_enumerate_processes", return_value=fake_snapshot),
                mock.patch.object(agent, "_get_foreground_pid", return_value=55555),
            ):
                result = agent.apply_background_eco(trim_ram=True)

            self.assertTrue(result["ok"])
            self.assertEqual(result["throttled_count"], 1)
            self.assertEqual(result["processes"], ["steamwebhelper.exe"])
            self.assertEqual(result["errors"], [])
            self.assertGreaterEqual(result["reclaimed_mb"], 0.0)
            self.assertEqual(agent._get_process_priority(proc.pid), BELOW_NORMAL_PRIORITY_CLASS)

            restored = agent.restore()
            self.assertEqual(restored["restored_count"], 1)
            self.assertEqual(agent._get_process_priority(proc.pid), NORMAL_PRIORITY_CLASS)
        finally:
            agent.restore()
            _terminate_worker(proc)

    def test_reclaim_background_ram_cooldown(self) -> None:
        proc = _spawn_harmless_worker(alloc_mb=10)
        now = [100.0]
        agent = BackgroundHardwareAgent(cooldown_seconds=45.0, clock=lambda: now[0])
        fake_snapshot = [(proc.pid, "brave.exe")]
        try:
            with (
                mock.patch.object(agent, "_enumerate_processes", return_value=fake_snapshot),
                mock.patch.object(agent, "_get_foreground_pid", return_value=None),
            ):
                first = agent.reclaim_background_ram()
                self.assertTrue(first["ok"])
                self.assertFalse(first["skipped"])
                self.assertEqual(first["trimmed_count"], 1)
                self.assertGreaterEqual(first["reclaimed_mb"], 0.0)

                # Within cooldown window -> skipped.
                now[0] = 120.0
                second = agent.reclaim_background_ram()
                self.assertEqual(
                    second,
                    {"ok": True, "skipped": True, "trimmed_count": 0, "reclaimed_mb": 0.0},
                )

                # After cooldown expires -> executes again.
                now[0] = 145.0
                third = agent.reclaim_background_ram()
                self.assertTrue(third["ok"])
                self.assertFalse(third["skipped"])
                self.assertEqual(third["trimmed_count"], 1)
        finally:
            _terminate_worker(proc)


if __name__ == "__main__":
    unittest.main()
