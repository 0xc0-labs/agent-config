"""Preview or queue a bounded series of messages to an existing Codex thread."""

import argparse
import fcntl
import os
import resource
import re
import shlex
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def field(text, low, high):
    if text == "*":
        return range(low, high + 1)
    if re.fullmatch(r"\*/[1-9][0-9]?", text):
        return range(low, high + 1, int(text[2:]))
    if re.fullmatch(r"[0-9]{1,2}(,[0-9]{1,2})*", text):
        values = sorted(set(map(int, text.split(","))))
        if low <= values[0] and values[-1] <= high:
            return values
    if re.fullmatch(r"[0-9]{1,2}-[0-9]{1,2}", text):
        start, end = map(int, text.split("-"))
        if low <= start <= end <= high:
            return range(start, end + 1)
    raise ValueError(f"expected *, */step, range or comma-separated numbers from {low} to {high}")


class Schedule:
    def __init__(self, cron, zone):
        fields = cron.split()
        if len(fields) != 5:
            raise ValueError("expected minute hour day month weekday")
        self.match_either = "*" not in (fields[2], fields[4])
        self.zone = ZoneInfo(zone)
        limits = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
        self.minutes, self.hours, self.days, self.months, self.weekdays = [
            field(value, *bounds) for value, bounds in zip(fields, limits)
        ]

    def next_after(self, timestamp):
        day = datetime.fromtimestamp(timestamp, self.zone).date()
        # Eight years covers the leap-day gap across a non-leap century.
        for _ in range(366 * 8):
            dom = day.day in self.days
            dow = day.isoweekday() in self.weekdays or day.isoweekday() % 7 in self.weekdays
            matches = (dom or dow) if self.match_either else (dom and dow)
            if day.month in self.months and matches:
                for hour in self.hours:
                    for minute in self.minutes:
                        local = datetime(day.year, day.month, day.day, hour, minute,
                                         tzinfo=self.zone, fold=0)
                        when = local.timestamp()
                        # Skip nonexistent times and use only the first repeated minute.
                        if when > timestamp and datetime.fromtimestamp(when, self.zone) == local:
                            return when
            day += timedelta(days=1)
        raise ValueError("no matching date in the next eight years")


class Interval:
    def __init__(self, value, zone):
        if not re.fullmatch(r"[1-9][0-9]{0,3}[mhd]", value):
            raise ValueError("expected a positive interval such as 15m, 2h or 1d")
        self.seconds = int(value[:-1]) * {"m": 60, "h": 3600, "d": 86400}[value[-1]]
        self.zone = ZoneInfo(zone)

    def next_after(self, timestamp):
        return timestamp + self.seconds


class Busy(RuntimeError):
    pass


def cache():
    folder = Path.home() / ".cache" / "codex-schedule"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise RuntimeError("scheduler directory must be private and owned by this user")
    return folder


@contextmanager
def thread_lock(thread):
    with (cache() / f"{thread}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Busy("another schedule owns this thread") from error
        yield handle


def check_cli():
    result = subprocess.run(["codex", "queue", "--help"], capture_output=True, timeout=15)
    if result.returncode or not all(flag in result.stdout for flag in
                                    (b"--thread", b"--message", b"--resume")):
        raise RuntimeError("Codex CLI lacks queue with --thread, --message and --resume")


def queue(thread, message):
    # A resume warning may accompany exit zero. Never echo CLI output or retry.
    result = subprocess.run(["codex", "queue", "--thread", thread,
                             "--message=" + message, "--resume"],
                            capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    if result.returncode or result.stderr.strip() or re.search(
            rb"warn|fail|error|unable|could not", result.stdout, re.I):
        raise RuntimeError("queue or resume uncertain. Check the thread before retrying")
    print("Queue command succeeded. Turn execution unconfirmed.", flush=True)


class Cancelled(Exception):
    pass


def run(schedule, count, deliver, clock=time, update=print, cancelled=lambda: False,
        pending=lambda: False):
    due = schedule.next_after(clock.time())
    while count:
        local = datetime.fromtimestamp(due, schedule.zone).isoformat()
        update(f"Next {local}, {count} remaining")
        while (remaining := due - clock.time()) > 0:
            if cancelled():
                raise Cancelled
            clock.sleep(min(remaining, 1))
        if cancelled():
            raise Cancelled
        if clock.time() < due + 60 and not pending():
            deliver(count)
        else:
            update("Missed or unacknowledged tick skipped.")
        count -= 1
        now = max(due, clock.time())
        if isinstance(schedule, Interval):
            due += (1 + (now - due) // schedule.seconds) * schedule.seconds
        else:
            due = schedule.next_after(now)


def inspect_timer(thread, action, identifier):
    try:
        with thread_lock(thread):
            running = False
    except Busy:
        running = True
    state = cache() / thread
    status = state.read_text().strip() if state.exists() else ""
    if not running:
        print("Inactive.", status if status.startswith("Stopped") else "No live timer.")
    elif not status or status.startswith("Stopped"):
        print("Timer changing state. Check again.")
    elif status == "Foreground":
        print("Foreground timer. Stop with Ctrl-C in its terminal.")
    else:
        token, _, detail = status.partition(" ")
        job = UUID(token).hex[:8]
        flag = cache() / f"{token}.cancel"
        receipt = cache() / f"{token}.pending"
        if action == "cancel":
            if identifier != job:
                raise ValueError("job ID does not match this thread")
            flag.touch(mode=0o600)
        elif action == "ack":
            if not receipt.exists() or receipt.read_text() != identifier:
                raise ValueError("no matching delivery on this thread")
            receipt.unlink()
            print("Receipt confirmed.")
            return
        if flag.exists():
            print("Cancellation requested. An in-flight message may still run.")
        else:
            print(job, "active.", detail, "Waiting for receipt." if receipt.exists() else "")


def detach(handle, state, schedule, count, thread, message):
    # The child retains the same flock. No PID or message is written to disk.
    token = uuid4().hex
    flag = state.with_name(token + ".cancel")
    receipt = state.with_name(token + ".pending")

    def update(text):
        temp = state.with_suffix(".tmp")
        temp.write_text(text)
        temp.replace(state)

    def deliver(remaining):
        text = message
        if remaining > 1:
            nonce = uuid4().hex
            receipt.write_text(nonce)
            command = shlex.join([sys.executable, "-I", str(Path(__file__).resolve()), "ack", nonce])
            text = (f"Scheduled turn. First acknowledge receipt with this command:\n{command}\n"
                    f"Then perform this task:\n{message}")
        queue(thread, text)

    first = datetime.fromtimestamp(schedule.next_after(time.time()), schedule.zone)
    update(f"{token} Starting for {first.isoformat()}")
    sys.stdout.flush()
    if os.fork():
        print(f"Timer {token[:8]} requested for {first.isoformat()}. Verify with list.")
        return
    try:
        os.setsid()
        null = os.open(os.devnull, os.O_RDWR)
        for fd in range(3):
            os.dup2(null, fd)
        os.closerange(3, handle.fileno())
        os.closerange(handle.fileno() + 1, resource.getrlimit(resource.RLIMIT_NOFILE)[0])
        try:
            run(schedule, count, deliver, update=lambda text: update(token + " " + text),
                cancelled=flag.exists, pending=receipt.exists)
        except Cancelled:
            update("Stopped on request. Check the thread for earlier submissions.")
        except Exception:
            update("Stopped. Queue or resume uncertain. Check the thread before retrying.")
        else:
            update("Stopped. Schedule ended. Turn execution unconfirmed.")
        finally:
            flag.unlink(missing_ok=True)
            receipt.unlink(missing_ok=True)
    finally:
        os._exit(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("preview", "run", "create", "list", "cancel", "ack"):
        sub = actions.add_parser(name, allow_abbrev=False)
        if name != "preview":
            sub.add_argument("--thread", default=os.environ.get("CODEX_THREAD_ID"))
        if name in ("preview", "run", "create"):
            when = sub.add_mutually_exclusive_group(required=True)
            when.add_argument("--every", help="interval such as 15m, 2h or 1d")
            when.add_argument("--cron", help="minute hour day month weekday (Sunday 0)")
            sub.add_argument("--zone", required=True, help="IANA time zone")
            sub.add_argument("--count", type=int, default=1, help="1 to 24, default 1")
        if name in ("cancel", "ack"):
            sub.add_argument("id")
        if name in ("run", "create"):
            message = sub.add_mutually_exclusive_group(required=True)
            message.add_argument("--message")
            message.add_argument("--stdin", action="store_true", help="read the message from stdin")
    args = parser.parse_args()
    try:
        if args.action != "preview":
            if not args.thread:
                parser.error("supply a thread UUID or set CODEX_THREAD_ID")
            thread = str(UUID(args.thread))
            if args.action in ("list", "cancel", "ack"):
                inspect_timer(thread, args.action, getattr(args, "id", None))
                return
        if args.action == "run" and args.count != 1:
            parser.error("foreground run accepts one tick. Use create for recurring delivery")
        if not 1 <= args.count <= 24:
            parser.error("--count must be 1 to 24")
        schedule = Schedule(args.cron, args.zone) if args.cron is not None else Interval(args.every, args.zone)
        if args.action == "preview":
            when = time.time()
            for _ in range(args.count):
                when = schedule.next_after(when)
                print(datetime.fromtimestamp(when, schedule.zone).isoformat())
            return
        if args.stdin:
            args.message = sys.stdin.read()
        if not args.message.strip() or "\0" in args.message:
            parser.error("supply a nonempty message")
        with thread_lock(thread) as handle:
            check_cli()
            state = cache() / thread
            def deliver(_remaining):
                queue(thread, args.message)

            if args.action == "create":
                detach(handle, state, schedule, args.count, thread, args.message)
            else:
                state.write_text("Foreground")
                run(schedule, args.count, deliver)
    except (ValueError, ZoneInfoNotFoundError, RuntimeError) as error:
        parser.error(str(error))
    except (OSError, subprocess.TimeoutExpired):
        parser.exit(1, "Local command failed or timed out. Check the thread before retrying.\n")
    except KeyboardInterrupt:
        parser.exit(130, "Stopped. Already submitted messages may still run.\n")


if __name__ == "__main__":
    main()
