"""Preview or queue a series of messages to an existing Codex thread."""

import argparse
import base64
import fcntl
import hashlib
import json
import socket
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


class Proxy:
    """One short WebSocket exchange over the local Codex proxy's stdio."""

    def __init__(self, stream, deadline):
        self.stream = stream
        self.deadline = deadline
        self.budget = 1024 * 1024

    def limit(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.stream.settimeout(remaining)

    def read(self, size):
        if size > self.budget:
            raise ValueError
        self.budget -= size
        data = bytearray()
        while len(data) < size:
            self.limit()
            chunk = self.stream.recv(size - len(data))
            if not chunk:
                raise EOFError
            data.extend(chunk)
        return bytes(data)

    def write(self, data):
        self.limit()
        self.stream.sendall(data)

    def connect(self):
        key = base64.b64encode(os.urandom(16))
        self.write(b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                   b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                   b"Sec-WebSocket-Key: " + key + b"\r\n\r\n")
        header = bytearray()
        while not header.endswith(b"\r\n\r\n"):
            if len(header) >= 8192:
                raise ValueError
            header.extend(self.read(1))
        status, *lines = bytes(header).splitlines()
        fields = {k.lower(): v.strip() for k, _, v in (line.partition(b":") for line in lines)}
        guid = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        # RFC 6455 §4.2.2 requires SHA-1 for protocol negotiation only.
        # nosemgrep: python.lang.security.insecure-hash-algorithm-sha1
        accept = base64.b64encode(hashlib.sha1(key + guid, usedforsecurity=False).digest())
        if (status.split()[:2] != [b"HTTP/1.1", b"101"]
                or fields.get(b"upgrade", b"").lower() != b"websocket"
                or fields.get(b"connection", b"").lower() != b"upgrade"
                or fields.get(b"sec-websocket-accept") != accept):
            raise ValueError

    def send(self, payload, opcode=1):
        mask = os.urandom(4)
        size = len(payload)
        length = bytes([128 + size]) if size < 126 else b"\xfe" + size.to_bytes(2)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.write(bytes([128 + opcode]) + length + mask + masked)

    def call(self, identifier, method, params):
        request = {"method": method, "params": params}
        if identifier is not None:
            request["id"] = identifier
        self.send(json.dumps(request).encode())
        if identifier is None:
            return
        while True:
            frame, size = self.read(2)
            if frame == 0x89 and size < 126:
                self.send(self.read(size), 10)
                continue
            if frame != 0x81 or size >= 128:
                raise ValueError
            if size >= 126:
                size = int.from_bytes(self.read(2 if size == 126 else 8))
            reply = json.loads(self.read(size).decode())
            if "id" not in reply and "method" in reply:
                continue
            if reply["id"] != identifier or "error" in reply or "method" in reply:
                raise ValueError
            return reply["result"]


def thread_status(thread, timeout=5):
    try:
        deadline = time.monotonic() + timeout
        client, child = socket.socketpair()
        with client, child:
            with subprocess.Popen(["codex", "app-server", "proxy"], stdin=child,
                                  stdout=child, stderr=subprocess.DEVNULL) as process:
                try:
                    child.close()
                    proxy = Proxy(client, deadline)
                    proxy.connect()
                    info = {"name": "scheduler", "version": "0.2.0"}
                    if not isinstance(proxy.call(1, "initialize", {"clientInfo": info}), dict):
                        return "unknown"
                    proxy.call(None, "initialized", {})
                    result = proxy.call(2, "thread/read", {"threadId": thread, "includeTurns": False})
                    target = result["thread"]
                    status = target["status"]["type"]
                    if target["id"] == thread and status in ("active", "idle"):
                        return status
                finally:
                    process.kill()
    except (OSError, EOFError, ValueError, KeyError, TypeError, RecursionError, subprocess.SubprocessError):
        pass
    return "unknown"


def run(schedule, count, deliver, clock=time, update=print, cancelled=lambda: False,
        pending=lambda: False, probe=None, deadline=None, due=None):
    if due is None:
        due = schedule.next_after(clock.time())
    skipped = ""

    def check_stop():
        if cancelled():
            raise Cancelled
        return deadline is not None and clock.monotonic() >= deadline

    while count is None or count:
        local = datetime.fromtimestamp(due, schedule.zone).isoformat()
        limit = f"{count} remaining" if count is not None else "indefinite"
        if deadline is not None:
            limit = f"duration limited, {max(0, deadline - clock.monotonic()):.0f}s left at update"
        update(f"Next {local}, {limit}.{skipped}")
        while (remaining := due - clock.time()) > 0:
            if check_stop():
                return
            clock.sleep(min(remaining, 1))
        if check_stop():
            return
        if clock.time() >= due + 60:
            skipped = " Skipped late tick."
        elif pending():
            skipped = " Skipped awaiting receipt."
        else:
            status = probe() if count is None else "idle"
            if count is None and check_stop():
                return
            if status != "idle":
                skipped = " Skipped busy thread." if status == "active" else " Skipped unknown status."
            elif count is None and clock.time() >= due + 60:
                skipped = " Skipped late tick."
            else:
                deliver(count)
                skipped = ""
        if count is not None:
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


def detach(handle, state, schedule, count, thread, message, duration):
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
        if remaining is None or remaining > 1:
            nonce = uuid4().hex
            receipt.write_text(nonce)
            command = shlex.join([sys.executable, "-I", str(Path(__file__).resolve()), "ack", nonce])
            text = (f"Scheduled turn. First acknowledge receipt with this command:\n{command}\n"
                    f"Then perform this task:\n{message}")
        queue(thread, text)

    deadline = time.monotonic() + duration if duration else None
    due = schedule.next_after(time.time())
    first = datetime.fromtimestamp(due, schedule.zone)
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
                cancelled=flag.exists, pending=receipt.exists,
                probe=lambda: thread_status(thread), deadline=deadline, due=due)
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
            if name == "create":
                limit = sub.add_mutually_exclusive_group()
                limit.add_argument("--count", type=int, help="positive tick count, default indefinite")
                limit.add_argument("--duration", help="elapsed limit such as 8h")
            else:
                sub.add_argument("--count", type=int, default=1, help="default 1, preview up to 24")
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
        if args.action == "create":
            if args.count is not None and args.count < 1:
                parser.error("--count must be positive")
            duration = Interval(args.duration, "UTC").seconds if args.duration is not None else None
        elif not 1 <= args.count <= 24:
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
                detach(handle, state, schedule, args.count, thread, args.message, duration)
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
