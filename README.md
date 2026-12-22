# Ghosted

[![tests](https://github.com/byndp/ghosted/actions/workflows/tests.yml/badge.svg)](https://github.com/byndp/ghosted/actions/workflows/tests.yml)

**Make sure you didn't ghost a Claude Code session.**

You hit a usage limit halfway through a task. By the time it resets you're onto a new idea in a fresh
session, and the old one never gets finished. Other times one just gets buried, or your tabs all close.
And after 30 days, Claude Code deletes it.

Ghosted checks every project for sessions still waiting on you and the unfinished work they left
behind, says how long you have before each one is deleted, and gives you the command to resume it.

![ghosted report lists four sessions waiting on you (one cut off mid-task that will be deleted in 4 days, a usage limit, an unanswered question, a plan to approve), each with the command to resume it](docs/demo.gif)

## Try it in one line

If you have [uv](https://docs.astral.sh/uv/), this runs it without installing anything for good:

```sh
uvx --from git+https://github.com/byndp/ghosted ghosted report
```

The recording above uses a made-up history (`demo/make_demo.py`), not real sessions.

## Install

Inside Claude Code:

```
/plugin install ghosted --marketplace byndp/ghosted
```

Then type `/ghosted`. On older Claude Code: `/plugin marketplace add byndp/ghosted`, then
`/plugin install ghosted@ghosted`.

There's nothing to set up: no account, config file, hook or background job. Ghosted reads the session
history Claude Code already keeps, and the first run looks back 30 days. It makes no LLM calls and sends
nothing to any server (the one exception is `ghosted followup --send`, which you run yourself). It needs
only Python 3.9 or newer (on macOS, `python3` comes with the Xcode Command Line Tools). The plugin adds
`/ghosted` and puts `ghosted` on Claude Code's own PATH; nothing runs until you ask.

To use it from a terminal without the plugin, clone it and run it from the clone:

```sh
git clone https://github.com/byndp/ghosted ~/ghosted
~/ghosted/bin/ghosted report
~/ghosted/bin/ghosted install --bin    # optional: then plain `ghosted` works (via ~/.local/bin)
```

## Your receipt

The report quotes your sessions and names your projects, so it's for you. `ghosted receipt` (or
`/ghosted receipt`) prints only the counts, which you can post:

```
GHOSTED · 11 weeks of Claude Code (Fri 28 Aug – Thu 12 Nov)
134 sessions in 12 projects checked
4 ghosted · longest wait 60 days
88 files left uncommitted · 44 commits left unpushed
github.com/byndp/ghosted
```

## What it catches

| Waiting on you | How it knows |
|---|---|
| A question nobody answered | the session ended on a question box or a direct question |
| A usage limit that cut the work off | the session's last entry is the limit, and nobody resumed it |
| Work cut off mid-task | the last turn never finished: a crash, a closed laptop, a killed terminal, or a permission prompt nobody answered |
| A plan waiting for approval | the session ended in plan mode |
| A reminder with a date | Claude registered it with `ghosted add` (an optional rule for your `CLAUDE.md`); counted apart from sessions |
| Unsaved work | a repo your sessions touched has old uncommitted or unpushed changes |
| Two sessions in one folder | it estimates which session changed each uncommitted file, from file times |

Sessions where only plan steps are left open are listed apart, since the list may just be
unticked. Polite sign-offs ("Want me to run the suite?") stay hidden unless you ask for them with
`--soft`. It leaves out sessions that are still running, automated runs and sessions started in a temp
folder.

## Before Claude Code deletes it

Claude Code deletes a session about 30 days after you last used it (desktop app sessions stay, unless
you or your organization set a limit), and then it can't be resumed. The report says how long is left from 60 days
down, and puts a week or less first, whatever window you ask for. To keep them longer, put `"cleanupPeriodDays": 365` in `~/.claude/settings.json`; Ghosted never edits it.

## Let Claude finish what doesn't need you

`ghosted followup` shows which sessions could go on without you, and sends nothing. `ghosted followup 4
--send` resumes number 4 once and lets it finish what it can. On macOS, `ghosted followup --daily 08:30`
does that every day for 3 sessions at most, until you run `ghosted followup --daily off`.

The session can only read, and edit files in its own folder: it can't run commands (or your tests), push,
send or publish, and it leaves open questions to you. It needs a git repo with nothing uncommitted, so any
edit to a file you had can be undone. It uses your Claude plan (or your API key if one is set) and stops at
about $2. Don't use it on a folder that goes live as files change. [The guide](docs/guide.md) has the rest.

## Using it

```sh
ghosted report                      # the last 7 days (the very first run looks back 30)
ghosted report today                # or any window: 3d, 30d, 365d
ghosted report all                  # everything Claude Code still has (30 days, unless you keep more)
ghosted report --soft               # also show the polite offers
ghosted report --project boathouse  # only one project, by the name the report shows

ghosted done 7                      # you dealt with number 7
ghosted snooze 7 3d                 # hide it for 3 days (or 1d, or mon for next Monday)
ghosted dismiss 7                   # it was never a real question
```

## Privacy

Ghosted itself sends nothing anywhere. `ghosted followup --send` is the exception you turn on: it resumes
sessions through your own Claude Code, so they go to Claude like any session does. `ghosted report` reads
`~/.claude/projects` on your computer and asks your own `claude` command which sessions are still running.
It masks common sensitive patterns in the questions it quotes (emails, keys, amounts, phone numbers) and
never writes those quotes to its own files. In a terminal the report stays on your screen; through
`/ghosted` it becomes part of your Claude Code conversation. In `~/.ghosted/` it keeps ids, verdicts,
dates, git counts, and your projects' names and folder paths. Phone pushes, if you turn them on, carry
neutral titles through the channel you choose (a self-hosted phone server gets more: see the guide).

## More

- [docs/guide.md](docs/guide.md) covers unsaved work, the two `CLAUDE.md` rules, optional phone
  pushes (the Claude app or ntfy), every command and the full privacy model.
- [docs/contract.md](docs/contract.md) is the build contract: interfaces, formats and rules.
- [docs/built-in.md](docs/built-in.md) tracks what Claude Code does itself now, and who still needs this.
- Tested on macOS and Linux on every change; Windows isn't supported yet. License: [MIT](LICENSE).
