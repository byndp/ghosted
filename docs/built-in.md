# What Claude Code does itself now

Claude Code keeps adding its own ways to surface and resume unfinished work. This page tracks them, so you
can tell whether you still need Ghosted. Checked on 2026-12-22 (Claude Code 2.1.354, desktop app 19.39161.7).

## Who Ghosted is for

People who work in the **terminal**, across several projects, and want a small tool they can read and
change ([Make it yours](guide.md#make-it-yours)). If you do everything in the desktop app and leave it
open, you probably don't need it.

## What shipped, and when

| Date | Version | What it does | What it leaves out |
|---|---|---|---|
| 2026-05-11 | CLI 2.1.139 | `claude agents`: background sessions in one screen, with the ones that need you first (research preview) | a session in another terminal, until you send it to the background |
| 2026-08-17 | CLI 2.1.234, app 1.32352.0 | goes on by itself when a usage limit resets (in the app, the 5-hour limit; this is when it became the default there) | sessions you closed |
| 2026-08-27 | app 1.40609.0 | `/resume` in the app finds terminal sessions | says nothing about which ones wait on you |
| 2026-08-27 | CLI 2.1.248 | desktop sessions are no longer deleted after 30 days | terminal sessions still are, without a warning |
| 2026-09-02 | CLI 2.1.259 | VS Code: filter sessions by Needs input, Working or Completed | the terminal |
| 2026-09-29 | CLI 2.1.285 | `claude --desktop --resume <id>` opens a session in the app | |
| 2026-12-17 | app 19.39161.1 | sessions cut off by quitting or updating the app go on at the next launch | terminal sessions |
| seen 2026-12-22 | app 19.39161.7 | a list marked "Waiting" on the new-session screen | not in the changelog or docs, so no start date and no rules to quote |

Sources: the [Claude Code changelog](https://code.claude.com/docs/en/changelog), the
[desktop changelog](https://claude.com/docs/cowork/claude-desktop-changelog) and the
[agent view](https://code.claude.com/docs/en/agent-view) and
[settings](https://code.claude.com/docs/en/settings-reference) docs.

## What Ghosted still adds

As far as the docs show, none of these is built in:

- One list, across projects, of terminal sessions that ended on a question, a plan or a limit, or were cut off
- How many days are left before each one is deleted
- Uncommitted and unpushed work those sessions left behind
- A follow-up that can only read, and edit files in its own folder

## When to stop using it

Ghosted has done its job when Claude Code itself lists closed terminal sessions that wait on you, across
projects, and warns before it deletes them. If that ships, this page will say so.

Something missing or out of date? Open an issue with a link to the release note.
