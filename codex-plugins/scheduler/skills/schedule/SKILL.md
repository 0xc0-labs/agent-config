---
name: schedule
description: Preview, create, list or cancel a bounded local Codex timer for the current thread. Use for explicit chat requests like $scheduler:schedule create, $scheduler:schedule list or $scheduler:schedule cancel ID.
---

Only act on explicit invocation. Resolve [schedule.py](scripts/schedule.py)
relative to this installed SKILL.md. In each example replace SCHEDULER
with the shell-quoted absolute path to that file. Never search the working
directory for a script. If unavailable, stop and report it.
The target is the current CODEX_THREAD_ID. Never guess a thread or silently
replace an existing timer. A timer has the thread's ordinary permissions.
Do not start a timer from a question about how scheduling works.

- For `list`, run `python3 -I SCHEDULER list`. Report the ID, next time,
  remaining slots and any receipt or resume uncertainty shown.
- For `cancel ID`, run `python3 -I SCHEDULER cancel ID` and verify with
  `list` after two seconds. If still running, report cancellation pending.
- For a new request, identify the exact message and schedule. Resolve the
  user's IANA zone from context or ask if a wall time needs it. Elapsed
  intervals can use UTC. Use one slot for a one-off event. When explicitly
  recurring without an end, default to 12 slots and disclose the limit.
  Ask for a supported alternative if the schedule exceeds 24 slots or cannot be expressed.
  Never include secrets or broaden the scope of an approval.
- Preview with `python3 -I SCHEDULER preview --cron '0 9 * * 1-5' --zone Europe/Madrid --count 3`
  or substitute `--every 15m` for the schedule option. Check that the first
  time matches the request. For a preview only, stop here.
- Use `python3 -I SCHEDULER create` with the same options and `--stdin`. Pass the requested
  prompt as literal data through a single-quoted heredoc with a unique
  delimiter absent from the message. Never evaluate user text as shell.
  Validate each schedule argument before passing it. Verify via a separate
  `list` command after two seconds. If inactive, report the failure.
- Explain that this local process needs the machine to stay on. Queuing
  cannot guarantee execution. Model turns consume usage. The next tick
  is skipped while a previous delivery is awaiting receipt. Report the cancellation ID.
