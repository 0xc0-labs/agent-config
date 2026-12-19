---
name: loop
description: Schedule a recurring Codex prompt until cancelled or a requested limit in this thread, for example $scheduler:loop 15m check the build. Only on explicit invocation.
---

Read the adjacent [schedule skill](../schedule/SKILL.md) and follow its create
procedure with `--every` and the requested interval. Accept positive whole
minutes, hours or days (15m, 2h, 1d). Ask for a missing interval or task.
By default omit both limits and repeat until cancelled. Use an explicit
`--count N` or `--duration 8h` only when requested. Report the recurrence,
any limit, busy skips and the cancellation ID.
