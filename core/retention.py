"""When Claude Code will delete a session's transcript (contract 16.23).

Claude Code deletes transcripts older than ``cleanupPeriodDays`` (default 30, minimum 1). Sessions
started or last continued in the desktop app are kept at any age unless
``desktopSessionCleanupPeriodDays`` is set. Ghosted reads those two numbers and never writes a
settings file.

* ``policy(cfg) -> Policy``: managed settings first, then the user's ``settings.json`` next to the
  projects folder. A project's own settings can also set the number, but the cleanup a session
  starts covers every project, so which project's number applies is not knowable from here; the
  user's own is used. A settings file that is broken, or holds a value Claude Code refuses, pauses
  its cleanup: then nothing is claimed.
* ``deletes_at(policy, mtime, desktop)``: the instant the file becomes old enough, or None. Age is
  counted from the file's modified time. The docs do not say so; a user report does
  (anthropics/claude-code issue 117846), so the report says "about".
"""
from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_DAYS = 30
SOON_DAYS = 7           # this close to deletion a session goes first, whatever the window
SHOW_DAYS = 60          # further out than this the date is noise and is not shown
GRACE_DAYS = 2          # a cleanup runs when Claude Code starts, so a file can outlive its date a little
MAX_SETTINGS_BYTES =4 * 1024 * 1024
KEY = "cleanupPeriodDays"
DESKTOP_KEY = "desktopSessionCleanupPeriodDays"
MANAGED_PATHS: Tuple[str, ...] = (
    "/Library/Application Support/ClaudeCode/managed-settings.json",
    "/etc/claude-code/managed-settings.json",
)


@dataclass(frozen=True)
class Policy:
    """``days`` for terminal sessions, ``desktop_days`` for desktop ones; None = not known, or
    (desktop) never deleted."""

    days: Optional[int] = DEFAULT_DAYS
    desktop_days: Optional[int] = None
    managed: bool = False           # an organization's settings hold the number: the user can't raise it
    settings_path: str = "~/.claude/settings.json"


class _Broken(Exception):
    pass


def _read(path: str) -> Dict[str, Any]:
    """The settings table, {} when there is no file. _Broken when it can't be read as one."""
    try:
        if os.path.getsize(path) > MAX_SETTINGS_BYTES:
            raise _Broken()
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, ValueError, RecursionError):
        raise _Broken() from None
    if not isinstance(data, dict):
        raise _Broken()
    return data


def _days(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or not 1 <= value <= 1e6:
        raise _Broken()
    return int(value)


def policy(cfg: Any) -> Policy:
    """The retention rules in force. Never raises."""
    user = str(Path(str(cfg.projects_dir)).parent / "settings.json")
    try:
        managed = [_read(p) for p in MANAGED_PATHS]
        tables = managed + [_read(user)]
        days = next((_days(t[KEY]) for t in tables if t.get(KEY) is not None), DEFAULT_DAYS)
        desktop = next((_days(t[DESKTOP_KEY]) for t in tables if t.get(DESKTOP_KEY) is not None), None)
        if any(t.get(KEY) is not None for t in managed):
            desktop = days  # an organization's number covers desktop sessions, and their own setting is ignored
        elif desktop is not None:
            desktop = max(desktop, days)
        home = os.path.expanduser("~") + os.sep
        shown = "~" + os.sep + user[len(home):] if user.startswith(home) else user
        return Policy(days, desktop, any(t.get(KEY) is not None for t in managed), shown)
    except _Broken:
        return Policy(None, None)


def managed_access() -> bool:
    """Whether an organization's settings on this computer give Claude rights of their own (allow
    rules, more folders), or can't be read. Such rights also hold in a followed-up session."""
    try:
        for path in [p for main in MANAGED_PATHS
                     for p in [main] + sorted(glob.glob(glob.escape(main[:-len(".json")]) + ".d/*.json"))]:
            table = _read(path)
            rights = table.get("permissions")
            if rights is not None and not isinstance(rights, dict):
                return True
            if rights and (rights.get("allow") or rights.get("additionalDirectories")):
                return True
    except _Broken:
        return True
    return False


def deletes_at(rules: Policy, mtime: Any, desktop: bool = False,
               newest: Optional[float] = None) -> Optional[datetime]:
    """``newest`` = when any session was last written. A file that outlived its date while Claude
    Code was still in use for ``GRACE_DAYS`` more is evidently not being deleted (another setting,
    or cleanup is off), so no date is claimed for it."""
    days = rules.desktop_days if desktop else rules.days
    if days is None or isinstance(mtime, bool) or not isinstance(mtime, (int, float)):
        return None
    if newest is not None and newest > float(mtime) + (days + GRACE_DAYS) * 86400:
        return None
    try:
        return datetime.fromtimestamp(float(mtime), timezone.utc) + timedelta(days=days)
    except (OverflowError, OSError, ValueError):
        return None


def days_left(when: Optional[datetime], now: datetime) -> Optional[int]:
    """Whole days until ``when`` (0 = less than a day, or already due); None without a date."""
    if when is None:
        return None
    return max(0, int((when - now).total_seconds() // 86400))


def advice(rules: Policy) -> List[str]:
    """The two closing lines: when sessions go, and how to keep them longer. Ghosted never changes the setting."""
    text = "Claude Code deletes a session about %d day%s after its last activity." % (
        rules.days or DEFAULT_DAYS, "" if rules.days == 1 else "s")
    if rules.managed:
        return [text, "Your organization sets that number (%s)." % KEY]
    longer = 365 if (rules.days or DEFAULT_DAYS) < 365 else 3650   # never a number that deletes sooner
    if (rules.days or DEFAULT_DAYS) >= longer:
        return [text]
    return [text, 'To keep sessions longer, put "%s": %d in %s.' % (KEY, longer, rules.settings_path)]


def label(left: int) -> str:
    if left <= 0:
        return "Claude Code can delete it any time now"
    return "deleted in about %d day%s" % (left, "" if left == 1 else "s")
