---
name: loop
description: Schedule a bounded recurring Codex prompt in this thread, for example $scheduler:loop 15m check the build. Only on explicit invocation.
---

Read the adjacent [schedule skill](../schedule/SKILL.md) and follow its create
procedure with `--every` and the requested interval. Accept positive whole
minutes, hours or days (15m, 2h, 1d). Ask for a missing interval or task.
Use 12 slots unless the user supplies a count or end time, with a maximum
of 24. Report the chosen limit and cancellation ID.
