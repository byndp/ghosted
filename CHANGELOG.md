# Changelog

## 0.3.0

**Fixed**

- Sessions killed in the middle of a task (a crash, a closed laptop, a killed terminal) were reported as
  clean. They're now listed as cut off mid-task. The first report after the update reads your history
  again, so older ones show up too.
- A reply that only mentions a usage limit is no longer mistaken for one.
- When a session's folder is gone, the resume command no longer starts with a `cd` that fails.
- Sessions in a git worktree are listed under their repo's name.

**New**

- Each unfinished session with 60 days or less left shows how long until Claude Code deletes it (desktop app sessions have no limit by default). Those with a week or less left
  come first, whatever window you ask for, and the report names the setting that keeps them longer.
- Open plan steps are counted, and sessions where nothing else is left are listed apart.
- Blocked background sessions say what they're waiting for.
- `ghosted followup` asks unfinished sessions to finish what doesn't need you. It's a dry run until you add
  `--send`, and the session can only read and edit files in its own folder, in a git repo with nothing uncommitted. `--daily HH:MM` (macOS) does it
  every day.
- Sessions from the Claude desktop app get a command that opens them there. This follows the docs and
  hasn't been tried on a real desktop session.

**For scripts**

- `ghosted report --json` gains `plans`, `retention` and, on each row, `deletes_at`, `deletes_in_days`,
  `folder_gone`, `desktop`, `open_steps`, `total_steps`, `waiting_for` and `live_ended`. New row kind:
  `cut_off`.

## 0.2.0

First public release.
