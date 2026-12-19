"""Offline checks. No Codex processes or model calls."""

import io
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "codex-plugins/scheduler"
sys.path.insert(0, str(PLUGIN / "skills/schedule/scripts"))
import schedule


THREAD = "00000000-0000-4000-8000-000000000001"
MESSAGE = "--resume $(do-not-run) 'private'\nline two"


class Calendar(unittest.TestCase):
    def test_calendar(self):
        for cron, start, expected in [
            ("*/15 8,14 * * 1", "2026-12-28T14:45:00+01:00", "2027-01-04T08:00:00+01:00"),
            ("0 0 29 2 *", "2096-03-01T00:00:00+01:00", "2104-02-29T00:00:00+01:00"),
            ("30 2 * * *", "2026-03-28T03:00:00+01:00", "2026-03-30T02:30:00+02:00"),
            ("30 2 * * *", "2026-10-25T02:30:00+02:00", "2026-10-26T02:30:00+01:00"),
        ]:
            with self.subTest(cron=cron, start=start):
                plan = schedule.Schedule(cron, "Europe/Madrid")
                when = plan.next_after(datetime.fromisoformat(start).timestamp())
                self.assertEqual(datetime.fromtimestamp(when, plan.zone).isoformat(), expected)

    def test_sunday_and_either_day_field(self):
        for sunday in (0, 7):
            plan = schedule.Schedule(f"0 0 2 * {sunday}", "UTC")
            self.assertEqual(plan.next_after(0), 86400)
            self.assertEqual(plan.next_after(86400), 3 * 86400)

    def test_invalid(self):
        for text in ("0m", "-2m", "15s", "1.5h"):
            with self.assertRaises(ValueError):
                schedule.Interval(text, "UTC")
        for expr in ["* *", "60 * * * *", "* */0 * * *", "* * 2 * 8",
                     "* 24 * * *", "* * 31 2 *", "* * * * 9", "* * * * Mon"]:
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                schedule.Schedule(expr, "UTC").next_after(0)
        with self.assertRaises(ZoneInfoNotFoundError):
            schedule.Schedule("* * * * *", "Not/AZone")

    def test_no_burst_or_duplicate_after_clock_changes(self):
        class Clock:
            now = 0

            def time(self):
                return self.now

            def sleep(self, seconds):
                self.now = 185 if not self.now else self.now + seconds

        clock = Clock()
        sent = []

        def send(_remaining):
            sent.append(clock.now)
            clock.now -= 90

        with redirect_stdout(io.StringIO()):
            schedule.run(schedule.Schedule("* * * * *", "UTC"), 3, send, clock)
        self.assertEqual(sent, [240, 300])


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, HOME=temp.name, CODEX_THREAD_ID=THREAD))
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))
        self.cli = self.enterContext(patch("schedule.subprocess.run"))
        self.cli.return_value = subprocess.CompletedProcess([], 0, b"queued", b"")

    def invoke(self, *args):
        with patch("sys.argv", ["schedule", *args, "--zone", "UTC", "--cron", "* * * * *"]):
            schedule.main()

    def test_preview_and_validation_never_call_cli(self):
        self.invoke("preview", "--count", "3")
        self.assertEqual(len(self.output.getvalue().splitlines()), 3)
        for args in [("--count", "0"), ("--count", "25"), ("--thread", "orchestrator"),
                     ("--message", "  ")]:
            with self.assertRaises(SystemExit):
                self.invoke("run", "--message=x", *args)
        self.cli.assert_not_called()

    def test_create_limits(self):
        for args in [("create", "--message=x", "--duration", "0h"),
                     ("create", "--message=x", "--count", "-1"),
                     ("create", "--message=x", "--count", "1", "--duration", "8h"),
                     ("run", "--message=x", "--duration", "8h"),
                     ("preview", "--duration", "8h"), ("preview", "--count", "25")]:
            with self.assertRaises(SystemExit):
                self.invoke(*args)
        self.cli.assert_not_called()
        self.cli.return_value.stdout = b"--message --thread --resume"
        with patch("schedule.detach") as detach:
            for args, count, duration in [((), None, None), (("--count", "1"), 1, None),
                                          (("--count", "32"), 32, None),
                                          (("--duration", "8h"), None, 28800)]:
                self.invoke("create", "--message=x", *args)
                self.assertEqual(detach.call_args.args[3:], (count, THREAD, "x", duration))

    def test_preflight(self):
        with self.assertRaises(SystemExit):
            self.invoke("run", "--message=x")
        self.cli.assert_called_once_with(["codex", "queue", "--help"],
                                         capture_output=True, timeout=15)

    def test_argv_and_one_default_tick(self):
        self.cli.return_value.stdout = b"--message --thread --resume"
        with patch("schedule.time.time", side_effect=[59, 60, 60, 60]):
            self.invoke("run", "--message=" + MESSAGE)
        self.assertEqual(self.cli.call_count, 2)
        self.assertEqual(self.cli.call_args.args[0],
                         ["codex", "queue", "--thread", THREAD, "--message=" + MESSAGE, "--resume"])
        self.assertNotIn(MESSAGE, self.output.getvalue())

    def test_uncertain_delivery_stops_without_retry_or_message_output(self):
        for status, out, err in [(0, b"", b"warning"), (0, b"resume failed", b""), (1, b"", b"")]:
            self.cli.reset_mock()
            self.cli.return_value = subprocess.CompletedProcess([], status, out + MESSAGE.encode(), err)
            with self.assertRaises(RuntimeError):
                schedule.queue(THREAD, MESSAGE)
            self.cli.assert_called_once()
            self.assertNotIn(MESSAGE, self.output.getvalue())

    def test_interrupt_releases_exclusive_lock(self):
        self.cli.return_value.stdout = b"--message --thread --resume"
        with patch("schedule.time.sleep", side_effect=KeyboardInterrupt), self.assertRaises(SystemExit) as stopped:
            self.invoke("run", "--message=x")
        self.assertEqual(stopped.exception.code, 130)
        self.cli.assert_called_once()
        with schedule.thread_lock(THREAD), self.assertRaises(RuntimeError), schedule.thread_lock(THREAD):
            self.fail("duplicate lock succeeded")


class Recurrence(unittest.TestCase):
    now = 0

    def sleep(self, seconds):
        self.now += seconds

    def time(self):
        return self.now

    monotonic = time

    def test_deadline_and_long_recurrence(self):
        for plan in (schedule.Interval("1m", "UTC"), schedule.Schedule("* * * * *", "UTC")):
            self.now = 0
            sent = []
            schedule.run(plan, None, sent.append, self, update=lambda _: None,
                         deadline=1560, probe=lambda: "idle")
            self.assertEqual(sent, [None] * 25)
            self.assertEqual(self.now, 1560)

    def test_stop_during_probe(self):
        for cancel in (True, False):
            self.now = 0

            def probe():
                self.now = 61
                return "idle"

            try:
                schedule.run(schedule.Interval("1m", "UTC"), None, self.fail, self,
                             update=lambda _: None, probe=probe, deadline=61,
                             cancelled=lambda: cancel and self.now == 61)
            except schedule.Cancelled:
                self.assertTrue(cancel)
            else:
                self.assertFalse(cancel)

    def test_proxy(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cli = root / "codex"
        cli.write_text(f"#!{sys.executable} -u\n" + (ROOT / "tests/fake_proxy.py").read_text())
        cli.chmod(0o700)
        for mode in ("active", "idle", "error", "oversize", "hang", "unloaded", "wrong-thread"):
            with self.subTest(mode=mode), patch.dict(os.environ, PATH=str(root), HOME=str(root),
                                                    MODE=mode, CODEX_THREAD_ID=THREAD):
                self.assertEqual(schedule.thread_status(THREAD, timeout=1),
                                 mode if mode in ("active", "idle") else "unknown")


class Detached(unittest.TestCase):
    def test_fake_cli_and_chat_lifecycle(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cli = root / "codex"
        proxy = ROOT / "tests/fake_proxy.py"
        cli.write_text(f"""#!/bin/sh
if [ "$1" = "app-server" ]; then
    read MODE < "$HOME/mode"
    export MODE
    exec "{sys.executable}" -u "{proxy}" "$@"
fi
if [ "$2" = "--help" ]; then
    echo '--thread --message --resume'
else
    printf '%s' "$4" > "$HOME/args"
    echo sent >> "$HOME/sent"
fi
""")
        cli.chmod(0o700)
        env = dict(HOME=str(root), CODEX_HOME=str(root / "profile"), PATH=str(root), CODEX_THREAD_ID=THREAD)
        entry = root / "installed plugin's files" / "schedule.py"
        entry.parent.mkdir()
        shutil.copy(schedule.__file__, entry)
        env["ENTRY"] = str(entry)
        other = root / "other repo"
        other.mkdir()
        program = """
import os, runpy, time
from pathlib import Path
clock = Path.home() / 'clock'
sleep = time.sleep
time.time = lambda: float(clock.read_text())
time.sleep = lambda seconds: sleep(0.01)
runpy.run_path(os.environ["ENTRY"], run_name='__main__')
"""

        def call(*args, expected=0):
            result = subprocess.run([sys.executable, "-B", "-c", program, *args],
                                    cwd=root, env=env, input=MESSAGE,
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, expected, result.stderr)
            self.assertNotIn(MESSAGE, result.stdout + result.stderr)
            return result.stdout

        def tick(value):
            tmp = root / "temp"
            tmp.write_text(str(value))
            tmp.replace(root / "clock")

        def wait_for(text):
            for _ in range(40):
                status = call("list")
                if text in status:
                    return status
                time.sleep(0.02)
            self.fail(status)

        tick(0)
        create = ("create", "--zone", "UTC", "--every", "15m", "--count", "4", "--stdin")
        job = call(*create).split()[1]
        try:
            self.assertIn(job, wait_for("00:15:00"))
            call(*create, expected=2)
            call("cancel", "wrong", expected=2)
            tick(900)
            wait_for("00:30:00")
            raw = (root / "args").read_text()
            self.assertTrue(raw.endswith(MESSAGE))
            nonce = raw.split("ack ")[1].split()[0]
            tick(1800)
            wait_for("00:45:00")
            self.assertEqual((root / "sent").read_text(), "sent\n")
            call("ack", "wrong", expected=2)
            command = shlex.split(raw.splitlines()[1])
            self.assertEqual(command, [sys.executable, "-I", str(entry), "ack", nonce])
            result = subprocess.run(command, cwd=other, env=env, capture_output=True, text=True, check=True)
            self.assertIn("Receipt confirmed", result.stdout)
            tick(2700)
            wait_for("01:00:00")
            self.assertEqual((root / "sent").read_text(), "sent\nsent\n")
        finally:
            call("cancel", job)
            wait_for("Inactive.")
        tick(0)
        call(*create[:-2], "2", "--stdin")
        wait_for("00:15:00")
        tick(900)
        wait_for("00:30:00")
        nonce = (root / "args").read_text().split("ack ")[1].split()[0]
        call("ack", nonce)
        tick(1800)
        wait_for("Inactive.")
        self.assertEqual((root / "args").read_text(), "--message=" + MESSAGE)
        tick(0)
        mode = root / "mode"
        mode.write_text("idle")
        job = call(*create[:5], "--stdin").split()[1]
        try:
            self.assertIn(job, wait_for("indefinite"))
            tick(900)
            self.assertIn("Waiting for receipt", wait_for("00:30:00"))
            tick(1800)
            wait_for("Skipped awaiting receipt")
            call("ack", (root / "args").read_text().split("ack ")[1].split()[0])
            for value, status, reason in [(2700, "active", "busy"), (3600, "error", "unknown")]:
                mode.write_text(status)
                tick(value)
                wait_for("Skipped " + reason)
            self.assertEqual((root / "sent").read_text().count("sent"), 5)
            mode.write_text("idle")
            tick(4500)
            self.assertIn("Waiting for receipt", wait_for("01:30:00"))
            self.assertEqual((root / "sent").read_text().count("sent"), 6)
        finally:
            call("cancel", job)
            wait_for("Inactive.")
        for path in (root / ".cache" / "codex-schedule").iterdir():
            self.assertNotIn("private", path.read_text())


if __name__ == "__main__":
    unittest.main()
