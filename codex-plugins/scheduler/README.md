# Scheduler for Codex

Queue prompts for the current thread on Linux or macOS. Use Python 3.11+
with IANA time zone data and a signed-in local Codex CLI (tested with
0.178.0). Both `python3` and `codex` must be on PATH. The session needs
`CODEX_THREAD_ID`, write access to `~/.cache/codex-schedule` and a launcher
that lets detached processes survive. Installation grants no permissions,
starts no timers and adds no hooks, services, system cron or startup tasks.

## Install and verify

From a checkout of this repository, register the local marketplace by
absolute path. Keep that checkout for updates.

```sh
codex plugin marketplace add "$PWD"
codex plugin add scheduler@0xc0-labs
codex plugin list
codex queue --help
```

Check for `--thread`, `--message` and `--resume`. Alternatively register
the Git source with `codex plugin marketplace add 0xc0-labs/agent-config --ref main`
before adding the plugin. Open a fresh Codex session in any repository.
Select the explicit skill by its full name. Preview prints times without
starting a timer.

```text
$scheduler:schedule preview the next 3 weekdays at 09:00 Europe/Madrid
$scheduler:schedule list
$scheduler:schedule in 15 minutes remind me once to review CI
$scheduler:schedule cancel 1234abcd
$scheduler:schedule create "0 9 * * 1-5" Europe/Madrid for 5 ticks, summarize open issues
$scheduler:loop 15m check the build until cancelled
$scheduler:loop 15m for 8 hours, check the build
$scheduler:loop 15m for 4 ticks, report whether this pull request passed CI
```

Use the ID from creation or list. Only one timer per user and thread can
run on a host. Check list after two seconds to verify creation or cancellation.
Cancellation cannot retract an in-flight or queued message. Cancel existing
timers before updating or uninstalling because receipts use the installed
script. Removing the plugin does not stop a running process.

## Limits

In 0.2.0, `create` with either `--every` or `--cron` repeats until cancelled
by default. Use `--count 1` for a one-off or a positive count for a fixed
number of slots, including skipped slots. Alternatively `--duration 8h`
ends recurrence at an exclusive elapsed deadline measured by the host's
monotonic clock (which may pause during suspend). A deadline at or before
the first tick yields no delivery. Only creation accepts duration.
`preview` prints 1–24 times (default one) without contacting Codex.
Foreground `run` accepts one slot only. Durations and
fixed intervals take 1–9999 whole minutes,
hours or days (`15m`, `2h`, `1d`). Cron uses minute (0–59), hour (0–23),
day (1–31), month (1–12), weekday (0–7, Sunday 0 or 7) and an IANA zone.
Each field accepts `*`, `*/n` (1–99), comma-separated numbers or one
inclusive range. Either restricted day field can match when both are
restricted. Missing local times are skipped and repeated times fire once.

Keep the machine awake. There is no restart or guaranteed resume. Missed
ticks are never replayed. Each tick without a count requires an idle
thread. The scheduler uses the local `codex app-server proxy` and
`thread/read` with `includeTurns: false`. Busy, unknown and failed probes
skip that slot and list shows the reason until the next tick. A new turn
can start between the check and queue submission. Counted schedules keep
their existing receipt-only behavior.

Every delivery without a count requests a receipt. Each nonfinal delivery asks Codex to acknowledge
receipt before doing the task. Until then later slots are skipped. A receipt
confirms arrival only. A queued prompt may wait for a live session. A CLI
warning, timeout or failure stops delivery. Check the thread before retrying.
Turns use normal account usage and thread permissions. Keep secrets out of
prompts, which appear in process arguments and the conversation. The private
cache stores status, locks and temporary flags and receipt IDs.

## Update or remove

Update the local checkout or run `codex plugin marketplace upgrade 0xc0-labs`
for a Git source. Run
`codex plugin add scheduler@0xc0-labs` and start a fresh session. To uninstall,
run `codex plugin remove scheduler@0xc0-labs`. If no other plugins use the marketplace, also
run `codex plugin marketplace remove 0xc0-labs`.

## Tests

From the repository root run `mise exec -- python -B -m unittest discover -s tests`.
With Codex on PATH, prefix that command with `TEST_CODEX_INSTALL=1` to test
local installation, discovery via the app server, preview and removal in
temporary homes. Queue tests use a fake CLI and clock. No live thread is used.
