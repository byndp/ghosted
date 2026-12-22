"""``ghosted followup``: ask unfinished sessions to finish what does not need the user (contract 16.26).

Nothing is sent without ``--send``. A sent session is resumed once, unattended, with a fixed message
and a fixed, narrow set of rights:

* tools: Read, Glob, Grep, Edit, Write, and nothing else. **No command tool**, so the run cannot
  push, publish, send, spend, install or run anything (nor run the tests: the message says so);
* ``--restricted`` (no user, project or local settings, so none of the user's allow rules apply;
  file tools stay in the session's folder), ``--permission-mode dontAsk`` (whatever would ask is
  refused), hooks off, no MCP servers, a turn limit and a spending limit;
* edits only inside the session's own folder, never to files that run by themselves (``.git``,
  ``.claude``, ``.envrc`` ...) nor to files git ignores;
* only in a repo with nothing uncommitted, so ``git diff`` shows every edit to an existing file and
  git can take it back.

What this cannot see: a folder something else publishes from as files change (a web server, a sync).

Whatever needs more than that stays with the user, who resumes the session as always. A question
the session asked stays open: the message says not to assume the answer.

Left out: sessions that are running or open somewhere, limits that have not reset, plans waiting for
approval, turns the user stopped, polite offers, handled items, folders that are gone or not under
git, desktop sessions. When ``claude agents`` gives no answer nothing is sent, because a
running session could not be told from a dead one. The whole report is made again before each
launch, so what was closed, answered or resumed meanwhile is left alone. A session is followed up once; again only after
the user wrote in it. ``followups.json`` holds ids, times and counts only; what the run said is
never stored or printed (it is in the session).
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import signal
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from core import agents, classify, config, detector, evidence, pull, retention, timeutil, transcript
from core import ledger as ledger_mod

STATE_NAME = "followups.json"
LOCK_NAME = "followup.lock"
DAILY_CAP = 3                 # sessions a day, by hand and by the daily job together
MAX_CAP = 10
MAX_TURNS = 40
BUDGET_USD = "2"
TIMEOUT_SECONDS = 20 * 60
MAX_IGNORED = 300             # git-ignored paths that still fit in the permission rules
GIT_SECONDS = 10.0
TOOLS = "Read,Glob,Grep,Edit,Write"
KINDS = frozenset((pull.KIND_CUT, pull.KIND_LIMIT, pull.KIND_QUESTION, pull.KIND_ASK_USER, pull.KIND_STEPS))

# Files that take effect without anyone reading them: never edited unattended.
PROTECTED = (".git", ".claude", ".husky", ".githooks", ".vscode", ".idea", ".devcontainer", ".github",
             ".mcp.json", ".env", ".envrc", ".gitmodules", ".gitconfig", ".gitattributes", ".pre-commit-config.yaml")
REPO_ROOT = Path(os.path.realpath(__file__)).parent.parent
_IN_WORKTREE = re.compile(r"/\.claude/worktrees/[^/]+(?=/|$)")
_GLOB_CHARS = frozenset("*?[]{}()!\\,\n\r")

MESSAGE = (
    "This is an automatic follow-up from Ghosted; the user is not here. Finish everything left in this "
    "session that does not need the user, then stop.\n\n"
    "- You can read, and edit files inside this folder. You cannot run commands, so do not claim that "
    "anything was run or tested.\n"
    "- Do not work around a refused action. Anything outside this folder, anything that cannot be undone "
    "(commit, push, deploy, publish, send, delete, spend) and anything the user has to approve stays with "
    "the user: stop exactly there.\n"
    "- If you asked the user something, do not assume the answer. Do only the work that is the same "
    "whatever they answer, then ask again.\n"
    "- If nothing is left that you can do, change nothing.\n\n"
    "End with three short parts: what you did, what you could not check, and what waits on the user. If "
    "something waits on the user, make your last line one direct question to them."
)


class NotStarted(OSError):
    """Claude Code could not be started: no session was touched."""


class Busy(RuntimeError):
    """Another follow-up is running."""


# ---- state ------------------------------------------------------------------------------------------

def _state_path(cfg: Any) -> Path:
    return Path(cfg.home) / STATE_NAME


def load(cfg: Any) -> Dict[str, Dict[str, Any]]:
    """``{session id: {"at", "size", "result"}}``. A broken file raises ValueError: without the
    record a session could be followed up over and over."""
    try:
        data = json.loads(_state_path(cfg).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ValueError("%s can't be read; move it away to start over" % STATE_NAME) from None
    sent = data.get("sent") if isinstance(data, dict) else None
    if not isinstance(sent, dict):
        raise ValueError("%s can't be read; move it away to start over" % STATE_NAME)
    for rec in sent.values():
        try:
            for at in [rec["at"]] + list(rec.get("earlier") or []):
                timeutil.parse_iso(at)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ValueError("%s can't be read; move it away to start over" % STATE_NAME) from None
    return sent


def _save(cfg: Any, sent: Mapping[str, Dict[str, Any]]) -> None:
    ledger_mod.ensure_dir(Path(cfg.home))
    ledger_mod.atomic_write_json(_state_path(cfg), {"version": 1, "sent": dict(sent)})


@contextmanager
def _lock(cfg: Any) -> Iterator[None]:
    home = Path(cfg.home)
    ledger_mod.ensure_dir(home)
    fd = os.open(str(home / LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise Busy("another follow-up is running") from None
            raise
        yield
    finally:
        os.close(fd)


def sent_today(sent: Mapping[str, Mapping[str, Any]], now: datetime, tz: str) -> int:
    today = timeutil.local_date(now, tz)
    return sum(timeutil.local_date(timeutil.parse_iso(at), tz) == today
               for rec in sent.values() for at in [rec["at"]] + list(rec.get("earlier") or []))


def user_wrote_after(path: Path, at: Any, prompt: str = MESSAGE) -> bool:
    """A human turn is dated after ``at``: not our own message, nor a script's. By date and not by
    place in the file, which Claude Code may rewrite; an undated turn proves nothing."""
    try:
        with open(str(path), "rb") as f:
            for raw in f:
                entry = transcript._conversation(transcript._decode(raw))
                turn = transcript.human_turn(entry) if entry is not None else None
                if turn is None or str(entry.get("entrypoint") or "").startswith("sdk"):
                    continue
                try:
                    later = timeutil.parse_iso(entry.get("timestamp") or "") > timeutil.parse_iso(at)
                except ValueError:
                    continue
                if later and turn[0] == "prompt" and turn[1].strip() != prompt.strip():
                    return True
    except OSError:
        return False
    return False


def cannot_send(cfg: Any, env: Mapping[str, str]) -> Optional[str]:
    """Why ``--send`` can't work with this setup at all; None when it can."""
    if getattr(cfg, "adapter", None) == "remote":
        return "it does not work with --adapter remote: what you closed on the phone may not have arrived here yet"
    used = config.expand_path(config.claude_projects_default(env), env)
    if os.path.realpath(str(used)) != os.path.realpath(str(cfg.projects_dir)):
        return "Ghosted reads another history folder than the one `claude` uses here"
    if retention.managed_access():
        return "your organization's settings may let a session reach other folders"
    return None


# ---- who gets one -------------------------------------------------------------------------------------

def _exists(path: Optional[Path]) -> bool:
    return path is not None and path.is_file()


def _live_problem(state: Any) -> Optional[str]:
    if agents.may_run(state):
        return "it is running or open now"
    return "you stopped it yourself" if state is not None and state.state == "stopped" else None


def _folder_problem(cwd: Any) -> Optional[str]:
    if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
        return "its folder is gone"
    real = os.path.realpath(cwd)
    home = os.path.realpath(os.path.expanduser("~"))
    if real == os.sep or home == real or home.startswith(real.rstrip(os.sep) + os.sep):
        return "it ran in your home folder or above it"
    if any(ch in _GLOB_CHARS for ch in real):
        return "its folder's name has characters a permission rule can't hold"
    # A worktree Claude Code made sits in .claude/worktrees/<name>: what counts is where in it.
    parts = Path(_IN_WORKTREE.sub("/", real)).parts[1:]
    if any(part in PROTECTED for part in parts):
        return "it ran inside a settings folder"
    if (real + os.sep).startswith(str(REPO_ROOT) + os.sep) or str(REPO_ROOT).startswith(real + os.sep):
        return "Ghosted runs from this folder"   # an edit there would run the next time Ghosted does
    return ignored_paths(real)[0]


def ignored_paths(folder: str) -> Tuple[Optional[str], List[str]]:
    """``(problem, paths under folder git could not restore)``: ignored ones, submodules, and tracked
    ones git was told not to look at (assume-unchanged, skip-worktree) or keeps through a filter. A problem unless git can take back any edit to
    a file that is there: a work tree with nothing uncommitted (untracked files count)."""
    env, deadline = evidence._env(), time.monotonic() + GIT_SECONDS
    try:
        top = evidence._git(folder, ["rev-parse", "--show-toplevel"], deadline, env)
        out = evidence._git(folder, ["status", "--porcelain", "-z", "--untracked-files=normal",
                                     "--ignored=traditional", "--ignore-submodules=none"], deadline, env)
        listed = evidence._git(folder, ["ls-files", "-v", "-s", "-z"], deadline, env)
        filtered = evidence._git(folder, ["ls-files", "-z", "--", ".", ":(exclude,attr:!filter)"], deadline, env)
    except (evidence._Timeout, OSError, ValueError, subprocess.SubprocessError):
        return "git gave no answer for its folder", []
    if top is None or out is None or listed is None or filtered is None:
        return "its folder is not under git, so an edit could not be undone", []
    root = os.path.realpath(os.fsdecode(top.rstrip(b"\n")))
    found = []
    for raw in out.split(b"\0"):
        if not raw:
            continue
        if not raw.startswith(b"!! "):
            return "its repo has uncommitted changes, so an edit could not be undone; commit them first", []
        path = os.path.join(root, os.fsdecode(raw[3:]).rstrip("/"))
        if folder == path or folder.startswith(path + os.sep):
            return "git ignores its folder, so an edit could not be undone", []
        if path.startswith(folder.rstrip(os.sep) + os.sep):
            found.append(path)
    for raw in listed.split(b"\0"):   # "H 100644 <hash> 0\t<path from folder>"
        facts, _, name = raw.partition(b"\t")
        if name and (facts[:1] != b"H" or facts[2:8] == b"160000"):
            found.append(os.path.join(folder, os.fsdecode(name)))
    found += [os.path.join(folder, os.fsdecode(name)) for name in filtered.split(b"\0") if name]
    if len(found) > MAX_IGNORED:
        return "its folder has too many git-ignored files to protect", []
    if any(ch in _GLOB_CHARS for path in found for ch in path):
        return "a git-ignored file there has characters a permission rule can't hold", []
    return None, found


def why_not(row: Mapping[str, Any], report: pull.Report, sent: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """Why this row is not followed up, in plain words; None when it can be."""
    kind = row.get("kind")
    if kind == pull.KIND_PLAN:
        return "a plan is waiting for your approval"
    if kind == pull.KIND_BLOCKED:
        return "it is waiting for you right now"
    if kind not in KINDS or not row.get("session_uuid"):
        return "nothing to follow up"
    if not _exists(report.path_of(row["session_uuid"])):
        return "its file is gone"
    if row.get("open_in_terminal"):
        return "it is still open in a terminal"
    if row.get("tier") == classify.SOFT:
        return "it ended on a polite offer"
    busy = _live_problem((report.live or {}).get(row["session_uuid"]))
    if busy:
        return busy
    if row.get("desktop"):
        return "it belongs to the desktop app"
    if kind == pull.KIND_LIMIT:
        resets = row.get("resets_at")
        try:
            if resets and timeutil.parse_iso(resets) > report.generated_at:
                return "the usage limit has not reset yet"
        except ValueError:
            resets = None
        if not resets:
            return "when its usage limit resets is not known"
    if (report.records.get(row["session_uuid"]) or {}).get("interrupted"):
        return "you stopped it yourself"
    prior = sent.get(row["session_uuid"])
    if prior is not None:
        path = report.path_of(row["session_uuid"])
        if path is None or not user_wrote_after(path, prior.get("at")):
            return "already followed up; it needs you now"
    summary = report.summary(row["session_uuid"])
    if summary is None:
        return "its history can't be read"
    if summary.moved or summary.launch_cwd != row.get("_cwd"):
        return "it moved to another folder"  # which one is worked out, and that is no basis for edits
    if any(e.startswith(detector.DESKTOP_ENTRYPOINT) for e in summary.entrypoints):
        return "it was used in the desktop app"
    return _folder_problem(row.get("_cwd"))


def candidates(report: pull.Report, sent: Mapping[str, Mapping[str, Any]],
               only: Optional[Sequence[str]] = None) -> List[Tuple[Dict[str, Any], Optional[str]]]:
    """``[(row, why not | None)]`` for every session row: about to be deleted first, then as listed.
    ``only`` = item numbers or session ids (or their first 8+ characters, when only one session
    starts so: else ValueError). A session older than the window, listed because it is about to be
    deleted, is followed up only when named."""
    soon = report.expiring
    rows = soon + [r for r in report.waiting if r not in soon] + report.plans
    rows = [r for r in rows if r.get("session_uuid")]
    if only:
        picked = []
        for want in (w.strip().lower() for w in only):
            if not _WANTED.fullmatch(want):
                raise ValueError("%s is not a number or a session id" % want)
            hits = [r for r in rows if _named(r, want)]
            if len(hits) > 1:
                raise ValueError("%s fits %d sessions; give more of the id" % (want, len(hits)))
            picked += hits
        rows = [r for r in rows if r in picked]
    else:
        rows = [r for r in rows if not r.get("_extra")]
    return [(r, why_not(r, report, sent)) for r in rows]


_WANTED = re.compile(r"(?:(?:gs|le)-)?\d{1,7}|[0-9a-f][0-9a-f-]{7,}")


def _named(row: Mapping[str, Any], want: str) -> bool:
    number = want.rsplit("-", 1)[-1] if want.startswith(("gs-", "le-")) else want
    if number.isdigit() and len(number) < 8:
        return row.get("n") == int(number)
    return len(want) >= 8 and str(row["session_uuid"]).lower().startswith(want)


# ---- one run --------------------------------------------------------------------------------------------

def settings_json(folder: str, ignored: Sequence[str] = ()) -> str:
    """The only settings the run gets (with the organization's own)."""
    root = "/" + folder.rstrip(os.sep)  # "//abs/path": an absolute path in a permission rule
    deny = []
    for name in PROTECTED:
        for tool in ("Edit", "Write"):
            deny += ["%s(%s/**/%s)" % (tool, root, name), "%s(%s/**/%s/**)" % (tool, root, name),
                     "%s(%s/%s)" % (tool, root, name), "%s(%s/%s/**)" % (tool, root, name)]
    for path in ignored:
        for tool in ("Edit", "Write"):
            deny += ["%s(/%s)" % (tool, path), "%s(/%s/**)" % (tool, path)]
    return json.dumps({
        "disableAllHooks": True,
        "permissions": {
            "allow": ["Read(%s/**)" % root, "Glob", "Grep", "Edit(%s/**)" % root, "Write(%s/**)" % root],
            "deny": deny + ["Bash", "PowerShell", "WebFetch", "WebSearch", "Agent", "Task", "mcp__*"],
        },
    }, separators=(",", ":"))


def command(exe: str, uuid: str, folder: str, ignored: Sequence[str] = ()) -> List[str]:
    return [exe, "-p", "--resume", uuid, "--restricted", "--permission-mode", "dontAsk",
            "--tools", TOOLS, "--disallowedTools", "mcp__*", "--strict-mcp-config",
            "--settings", settings_json(folder, ignored), "--max-turns", str(MAX_TURNS),
            "--max-budget-usd", BUDGET_USD, "--output-format", "json"]


def run_claude(argv: Sequence[str], folder: str, env: Mapping[str, str], timeout: float) -> Tuple[Optional[int], bytes]:
    """``(exit code, stdout)``; the code is None after a timeout (the whole process group is ended).
    The message goes in on stdin, so it is never read as an option."""
    try:
        proc = subprocess.Popen(list(argv), cwd=folder, env=dict(env), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise NotStarted(exc.errno, "could not start") from None
    try:
        out, _ = proc.communicate(MESSAGE.encode("utf-8"), timeout=timeout)
        return proc.returncode, out
    except BaseException as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        if isinstance(exc, subprocess.TimeoutExpired):
            return None, b""
        raise


def outcome(code: Optional[int], out: bytes) -> str:
    """One of a few fixed words; nothing the session said."""
    if code is None:
        return "timed_out"
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        data = None
    if isinstance(data, list):   # --verbose shape: the result is the last entry
        data = data[-1] if data else None
    subtype = data.get("subtype") if isinstance(data, dict) else None
    if subtype == "error_max_turns":
        return "turn_limit"
    if subtype == "error_max_budget_usd":
        return "budget_limit"
    if code == 0 and isinstance(data, dict) and not data.get("is_error"):
        return "finished"
    return "failed"


OUTCOME_TEXT = {
    "finished": "done; resume it to see what it did and what waits on you",
    "turn_limit": "stopped at the turn limit; resume it to see how far it got",
    "budget_limit": "stopped at about $%s; resume it to see how far it got" % BUDGET_USD,
    "timed_out": "stopped after %d minutes; resume it to see how far it got" % (TIMEOUT_SECONDS // 60),
    "failed": "Claude Code could not run it; nothing more will be tried",
}


def send(cfg: Any, report: pull.Report, chosen: Sequence[Mapping[str, Any]], *, exe: str, env: Mapping[str, str],
         cap: int, fresh: Callable[[], pull.Report], live: Callable[[], Optional[Dict[str, Any]]], say: Callable[[str], None],
         now: Callable[[], datetime] = timeutil.now_utc,
         runner: Callable[..., Tuple[Optional[int], bytes]] = run_claude, named: bool = False) -> int:
    """Follow up ``chosen`` one after the other; the number that failed. ``fresh`` makes the report
    again before each one (it must hold a live answer and a finished scan); ``live``, the item and the
    file are looked at once more right before the launch. Each is recorded before it starts, so a
    crash never sends it twice. ``named`` = the user picked them, so the window does not matter."""
    failed = 0
    listed = report.records
    with _lock(cfg):
        sent = load(cfg)
        for index, old in enumerate(chosen):
            uuid = old["session_uuid"]
            name = "%s %s" % (pull.one_line(old["project"]), uuid[:8])
            if sent_today(sent, now(), report.tz) >= cap:
                say("%d left for another day (%d a day)." % (len(chosen) - index, cap))
                break
            report = fresh()
            if report.live is None:
                say("Stopped: `claude agents` gave no answer, so running sessions can't be told apart.")
                return failed + 1
            if report.scan != "ok":
                say("Stopped: another scan is running, so this list may be old. Try again in a minute.")
                return failed + 1
            why = _still(report, uuid, sent, listed.get(uuid) or {}, named)
            folder, ignored = "", []  # type: Tuple[str, List[str]]
            if why is None:
                row = next(r for r, _ in candidates(report, sent, [uuid]))
                folder = os.path.realpath(row["_cwd"])
                why, ignored = ignored_paths(folder)
                states = live()
                if states is None:
                    say("Stopped: `claude agents` gave no answer, so running sessions can't be told apart.")
                    return failed + 1
                why = why or _last_look(cfg, report, uuid, states)
            if why:
                say("%s  skipped: %s" % (name, why))
                continue
            prior = sent.get(uuid)
            sent[uuid] = {"at": timeutil.to_iso(now()), "result": "started"}
            if prior is not None:
                sent[uuid]["earlier"] = list(prior.get("earlier") or []) + [prior["at"]]
            _save(cfg, sent)
            say("%s  following up ..." % name)
            try:
                code, out = runner(command(exe, uuid, folder, ignored), folder, child_env(env), TIMEOUT_SECONDS)
            except NotStarted:   # not a follow-up
                if prior is None:
                    del sent[uuid]
                else:
                    sent[uuid] = prior
                _save(cfg, sent)
                say("Stopped: Claude Code could not be started.")
                return failed + 1
            except OSError:      # it did start: the record stays
                code, out = 1, b""
            result = outcome(code, out)
            sent[uuid]["result"] = result
            _save(cfg, sent)
            say("%s  %s" % (name, OUTCOME_TEXT[result]))
            failed += result == "failed"
    return failed


def _still(report: pull.Report, uuid: str, sent: Mapping[str, Mapping[str, Any]],
           listed: Mapping[str, Any], named: bool = False) -> Optional[str]:
    """Why a session is not to be followed up any more; None when it still is. ``listed`` = its
    record when it was chosen: another ending since then was not."""
    found = candidates(report, sent, [uuid])
    if not found:
        return "it no longer waits on you"
    if found[0][1]:
        return found[0][1]
    if found[0][0].get("_extra") and not named:
        return "it is older than the window by now"
    rec = report.records.get(uuid) or {}
    if rec.get("version") != listed.get("version"):
        return "it changed since it was listed"
    return None


def _last_look(cfg: Any, report: pull.Report, uuid: str, states: Mapping[str, Any]) -> Optional[str]:
    """The same three facts once more, after everything slow and right before the launch."""
    busy = _live_problem(states.get(uuid))
    if busy:
        return busy
    item = ledger_mod.Ledger(cfg).find_by_session(uuid)
    if item is not None and item.get("status") != "open" and not _snooze_over(item, report):
        return "you closed or snoozed it"
    path = report.path_of(uuid)
    try:
        version = transcript.content_version(path) if path is not None else None
        stat = path.stat() if path is not None else None
    except OSError:
        stat = None
    if stat is None:
        return "its file is gone"
    rec = report.records.get(uuid) or {}
    if (rec.get("version"), rec.get("size"), rec.get("mtime")) != (version, stat.st_size, stat.st_mtime) \
            or stat.st_mtime > report.generated_at.timestamp():
        return "it changed since it was last read"
    if rec.get("settings") != detector.settings_stamp(cfg):
        return "your settings changed since it was last read"
    return None


def _snooze_over(item: Mapping[str, Any], report: pull.Report) -> bool:
    try:
        until = timeutil.due_instant(item.get("snooze_until"), report.tz)
    except (ValueError, TypeError):
        return False
    return item.get("status") == "snoozed" and until is not None and until <= report.generated_at


def child_env(env: Mapping[str, str]) -> Dict[str, str]:
    """The user's environment without this session's own markers (a follow-up sent from inside
    Claude Code is not a nested session)."""
    drop = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_SSE_PORT")
    out = {k: v for k, v in env.items() if k not in drop}
    folder = out.get("CLAUDE_CONFIG_DIR")
    if folder and folder.strip():   # relative to here, not to the folder the run starts in
        out["CLAUDE_CONFIG_DIR"] = os.path.abspath(os.path.expanduser(folder.strip()))
    return out


# ---- the daily job (macOS, opt-in) -----------------------------------------------------------------------

JOB_LABEL = "com.ghosted.followup"
NOT_LOADED = 113   # `launchctl print` for a service it does not know


def job_path(home: Path) -> Path:
    return home / "Library" / "LaunchAgents" / (JOB_LABEL + ".plist")


def job_plist(ictx: Any, exe: str, hour: int, minute: int, window: str = "7d",
              environ: Optional[Mapping[str, str]] = None) -> bytes:
    """The LaunchAgent that runs ``ghosted followup --send`` once a day."""
    import plistlib

    from core import install

    env = {"PATH": os.path.dirname(exe) + ":" + install.LAUNCHD_PATH, "HOME": str(ictx.home)}
    if not ictx.le_home_is_default:
        env["GHOSTED_HOME"] = str(ictx.le_home)
    for name in ("CLAUDE_CONFIG_DIR", "GHOSTED_PROJECTS_DIR"):   # the same sessions as this terminal
        value = (environ or {}).get(name)
        if isinstance(value, str) and value.strip():
            env[name] = os.path.abspath(os.path.expanduser(value.strip()))
    log = str(ictx.log_path.parent / "followup.log")
    return plistlib.dumps({
        "Label": JOB_LABEL,
        "ProgramArguments": [ictx.launchd_python, str(ictx.repo / "bin" / "ghosted"), "followup", "--send",
                             "--window", window],
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": log, "StandardErrorPath": log,
        "EnvironmentVariables": env, "RunAtLoad": False, "ProcessType": "Background",
    })


def job_on(ictx: Any, exe: str, hour: int, minute: int, window: str = "7d",
           environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Install and load the daily job; an error message, or None."""
    path = job_path(ictx.home)
    ledger_mod.ensure_dir(Path(ictx.le_home))
    ledger_mod.ensure_dir(ictx.log_path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        _unload(ictx)     # an older one first, while its file is still there
    except RuntimeError as exc:
        return str(exc)
    ledger_mod.atomic_write_bytes(path, job_plist(ictx, exe, hour, minute, window, environ))
    code, _, _ = ictx.runner(["launchctl", "bootstrap", ictx.domain, str(path)])
    if code != 0:
        try:
            _unload(ictx)
        except RuntimeError:
            return "launchctl failed (%d) and the job may be on: run ghosted followup --daily off" % code
        path.unlink()
        return "launchctl could not load the job (%d); nothing was left behind" % code
    return None


def job_off(ictx: Any) -> bool:
    """Unload and remove the daily job; whether there was one. RuntimeError, with the file kept,
    when launchctl does not confirm that it is unloaded."""
    path = job_path(ictx.home)
    was_loaded = _unload(ictx)
    there = path.exists()
    if there:
        path.unlink()
    return there or was_loaded


def job_loaded(ictx: Any) -> bool:
    return ictx.runner(["launchctl", "print", "%s/%s" % (ictx.domain, JOB_LABEL)])[0] == 0


def _unload(ictx: Any) -> bool:
    """Whether the job was loaded; it is not any more. RuntimeError when launchctl can't confirm that."""
    target = "%s/%s" % (ictx.domain, JOB_LABEL)
    code, _, _ = ictx.runner(["launchctl", "bootout", target])
    if code != 0 and ictx.runner(["launchctl", "print", target])[0] != NOT_LOADED:
        raise RuntimeError("launchctl did not confirm that the daily follow-up is off; try again")
    return code == 0
