"""`ghosted followup` (core.followup, contract 16.26). Claude Code is never run: `runner` is a stand-in."""
from __future__ import annotations

import contextlib
import io
import json
import os
import plistlib
import types
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from core import agents, cli, followup, pull, retention
from core.ledger import Ledger
from tests.test_pull import GIT, NOW, Q_STICKY, PullCase, Synth, git

OK = json.dumps({"subtype": "success", "is_error": False, "result": "zebra secret"}).encode()


@unittest.skipUnless(GIT, "git not installed")
class FollowupCase(PullCase):
    def setUp(self) -> None:
        super().setUp()
        self.calls: List[List[str]] = []
        self.said: List[str] = []

    def repo(self, name: str) -> Path:
        path = self.ws / name
        if not path.exists():
            path.mkdir()
            git(path, "init", "-q")
        return path

    def killed(self, name: str, **kw: Any) -> str:
        self.repo(name)
        return self.s.write(name, [Synth.text("On it."), Synth.tool("Bash", {"command": "make"})],
                            self.ago(days=1), **kw)

    def why(self, live: Any = None, only: Any = None) -> Dict[str, Optional[str]]:
        report = self.gather(live=live)
        return {r["session_uuid"]: w for r, w in followup.candidates(report, followup.load(self.cfg()), only)}

    def send(self, live: Any = None, cap: int = 3, runner: Any = None, now: Any = NOW, report: Any = None,
             fresh: Any = None, last: Any = None) -> int:
        live = {} if live is None else live
        fresh = fresh or (lambda: self.gather(live=live))
        report = report or self.gather(live=live)
        ready = [r for r, w in followup.candidates(report, followup.load(self.cfg())) if w is None]

        def fake(argv: Any, folder: str, env: Any, timeout: float) -> Any:
            self.calls.append(list(argv))
            return 0, OK
        return followup.send(self.cfg(), report, ready, exe="/x/claude", env={"CLAUDECODE": "1", "HOME": "/h"}, cap=cap,
                             fresh=fresh, live=last or (lambda: live), say=self.said.append, now=lambda: now,
                             runner=runner or fake)


CLEAN_REPO = {".gitignore": "notes/\nlocal.db\n", "a.txt": "a"}


class CandidateTests(FollowupCase):
    def test_who_gets_one(self) -> None:
        for name in ("shop", "api", "web", "docs", "billing", "late", "soft"):
            self.repo(name)
        cut = self.killed("shop")
        asked = self.s.question("api", self.ago(days=1))
        plan = self.s.plan("web", self.ago(days=1))
        waiting = self.s.limit_session("late", self.ago(hours=2), resets=self.ago(hours=-3))
        reset = self.s.limit_session("billing", self.ago(days=1), resets=self.ago(hours=2))
        offer = self.s.question("soft", self.ago(days=1), text="Tests updated. Want me to run the whole suite?")
        steps = self.s.write("docs", [Synth.tool("TodoWrite", {"todos": [{"content": "x", "status": "pending"}]}),
                                      Synth.text("Half done.")], self.ago(days=1))
        no_git = self.s.question("plain", self.ago(days=1))
        gone = self.s.question("moved", self.ago(days=1), gone=True)
        why = self.why()
        self.assertEqual([u for u in (cut, asked, reset, steps) if why[u] is not None], [])
        self.assertIn("plan is waiting for your approval", why[plan])
        self.assertIn("has not reset", why[waiting])
        self.assertIn("not under git", why[no_git])
        self.assertIn("gone", why[gone])
        self.assertNotIn(offer, why)

    def test_open_blocked_and_running_sessions_are_left_alone(self) -> None:
        open_, blocked, busy = self.killed("shop"), self.killed("api"), self.killed("web")
        why = self.why({open_: agents.LiveState("interactive", "idle", 9),
                        blocked: agents.LiveState("background", "blocked"),
                        busy: agents.LiveState("background", "working")})
        self.assertIn("still open", why[open_])
        self.assertIn("waiting for you", why[blocked])
        self.assertNotIn(busy, why)

    def move(self, sid: str, new: Path, app: bool = True, write: bool = True) -> None:
        """What the desktop app does: the file goes under the new folder's name, and new entries say so."""
        old = next(self.s.projects.glob("*/%s.jsonl" % sid))
        folder = self.s.projects / "".join(c if c.isalnum() else "-" for c in str(new))
        folder.mkdir(exist_ok=True)
        when = old.stat().st_mtime
        lines = old.read_text().splitlines()
        if write:
            last = dict(json.loads(lines[-1]), cwd=str(new))
            lines[-1] = json.dumps(dict(last, entrypoint="claude-desktop") if app else last)
        old.unlink()
        (folder / old.name).write_text("\n".join(lines) + "\n")
        os.utime(str(folder / old.name), (when, when))

    def test_a_moved_session_shows_its_new_folder_and_is_never_sent(self) -> None:
        self.repo("shop")
        new = self.repo("api")
        sid = self.s.question("shop", self.ago(days=1))
        self.assertIsNone(self.why()[sid])            # stored under its first folder
        self.move(sid, new, app=False)
        self.later(1)
        self.assertIn("moved", self.why()[sid])
        row = next(r for r in self.gather().rows if r["session_uuid"] == sid)
        self.assertEqual(row["project"], "api")
        self.assertIn("api && claude --resume", row["resume"])

    def test_a_file_that_moved_unchanged_is_read_again(self) -> None:
        self.repo("shop")
        new = self.repo("api")
        sid = self.s.question("shop", self.ago(days=1))
        path = next(self.s.projects.glob("*/%s.jsonl" % sid))
        lines = path.read_text().splitlines()
        path.write_text("\n".join(lines[:-1] + [json.dumps(dict(json.loads(lines[-1]), cwd=str(new)))]) + "\n")
        when = self.ago(days=1).timestamp()
        os.utime(str(path), (when, when))
        self.assertIsNone(self.why()[sid])            # a plain cd so far
        self.move(sid, new, write=False)
        self.later(1)
        self.assertIn("moved", self.why()[sid])
        self.assertEqual(next(r for r in self.gather().rows if r["session_uuid"] == sid)["project"], "api")

    def later(self, hours: int) -> None:
        """The next scan runs later: one at the same instant is not newer, so it would be ignored."""
        patch = mock.patch("tests.test_pull.NOW", NOW + timedelta(hours=hours))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_moved_session_that_is_blocked_now_shows_its_new_folder(self) -> None:
        self.repo("shop")
        new = self.repo("api")
        sid = self.s.question("shop", self.ago(days=1))
        self.gather()
        self.move(sid, new)
        self.later(1)
        path = next(self.s.projects.glob("*/%s.jsonl" % sid))
        with path.open("a") as f:
            f.write(json.dumps(dict(json.loads(path.read_text().splitlines()[-1]), requestId="r")) + "\n")
        when = (NOW + timedelta(minutes=59)).timestamp()
        os.utime(str(path), (when, when))
        row = next(r for r in self.gather(live={sid: agents.LiveState("background", "blocked")}).rows
                   if r["session_uuid"] == sid)
        self.assertEqual(row["project"], "api")
        self.assertIn("api && claude --desktop --resume", row["resume"])
        self.assertIsNone(row["deletes_at"])

    def test_a_moved_session_that_ended_well_gets_its_new_command(self) -> None:
        self.repo("shop")
        new = self.repo("api")
        sid = self.s.question("shop", self.ago(days=1))
        self.gather()
        self.move(sid, new)
        path = next(self.s.projects.glob("*/%s.jsonl" % sid))
        last = json.loads(path.read_text().splitlines()[-1])
        with path.open("a") as f:
            f.write(json.dumps(dict(last, type="user", message={"role": "user", "content": "Teal."})) + "\n")
            f.write(json.dumps(dict(last, message={"role": "assistant", "content": [{"type": "text", "text": "Done."}]})) + "\n")
        when = self.ago(hours=20).timestamp()
        os.utime(str(path), (when, when))
        self.later(1)
        self.gather()
        item = Ledger(self.cfg()).find_by_session(sid)
        self.assertTrue(item["looks_resolved"])
        self.assertIn("api && claude --desktop --resume", item["resume"])

    def test_a_moved_session_that_went_on_with_a_cd_is_never_sent(self) -> None:
        self.repo("shop")
        new, shared = self.repo("api"), self.repo("shared")
        sid = self.s.question("shop", self.ago(days=1))
        self.move(sid, new, app=False)
        path = next(self.s.projects.glob("*/%s.jsonl" % sid))
        path.write_text(path.read_text().replace('"cwd": "%s"' % new, '"cwd": "%s"' % shared))
        when = self.ago(days=1).timestamp()
        os.utime(str(path), (when, when))
        self.assertIn("moved", self.why()[sid])

    def test_changed_settings_count_for_sessions_already_read(self) -> None:
        self.repo("shop")
        sid = self.s.question("shop", self.ago(days=1))
        self.assertIsNone(self.why()[sid])
        cfg = self.cfg()
        cfg.skip_first_prompt_patterns = ["^Please work on"]
        self.later(1)
        self.assertNotIn(sid, [r["session_uuid"] for r in self.gather(cfg=cfg).rows])
        self.later(2)
        self.assertIn(sid, [r["session_uuid"] for r in self.gather().rows])   # and back again

    def test_changed_settings_count_after_another_profile_was_read(self) -> None:
        self.repo("shop")
        sid = self.s.question("shop", self.ago(days=1))
        self.gather()
        changed, other = self.cfg(), self.cfg()
        for cfg in (changed, other):
            cfg.skip_first_prompt_patterns = ["^Please work on"]
        other.projects_dir = self.root / "other" / "projects"
        other.projects_dir.mkdir(parents=True)
        self.later(1)
        self.gather(cfg=other)
        self.later(2)
        self.assertNotIn(sid, [r["session_uuid"] for r in self.gather(cfg=changed).rows])

    def test_a_limit_that_moved_shows_its_new_folder_before_the_reset(self) -> None:
        self.repo("shop")
        new = self.repo("api")
        sid = self.s.limit_session("shop", self.ago(hours=2), resets=self.ago(hours=-3))
        path = next(self.s.projects.glob("*/%s.jsonl" % sid))
        lines = path.read_text().splitlines()
        path.write_text("\n".join(lines[:-1] + [json.dumps(dict(json.loads(lines[-1]), cwd=str(new)))]) + "\n")
        when = self.ago(hours=2).timestamp()
        os.utime(str(path), (when, when))
        self.gather()
        self.move(sid, new, write=False)              # not a byte of it changes
        self.later(1)
        row = next(r for r in self.gather().rows if r["session_uuid"] == sid)
        self.assertIn("api && claude --resume", row["resume"])

    def test_a_moved_session_still_running_counts_for_its_new_project(self) -> None:
        self.repo("shop")
        new = self.repo("api")
        sid = self.s.question("shop", self.ago(days=1))
        self.gather()
        self.move(sid, new)
        self.later(1)
        path = next(self.s.projects.glob("*/%s.jsonl" % sid))
        with path.open("a") as f:
            f.write(path.read_text().splitlines()[-1] + "\n")
        when = (NOW + timedelta(minutes=59)).timestamp()
        os.utime(str(path), (when, when))
        self.assertEqual(self.gather(project="api").counts["active"], 1)
        self.assertEqual(self.gather(project="shop").counts["active"], 0)

    def test_nothing_is_sent_when_managed_settings_give_more_access(self) -> None:
        main = self.root / "managed-settings.json"
        extra = self.root / "managed-settings.d"
        extra.mkdir()
        cases = (("{}", None, False), ('{"permissions": {"deny": ["Bash"]}}', None, False),
                 ('{"permissions": {"additionalDirectories": ["/x"]}}', None, True),
                 ('{"permissions": {"allow": ["Edit(//x/**)"]}}', None, True), ("{broken", None, True),
                 ("{}", '{"permissions": {"allow": ["Edit(//x/**)"]}}', True))
        for text, more, refused in cases:
            with self.subTest(text=text, more=more), mock.patch.object(retention, "MANAGED_PATHS", (str(main),)):
                main.write_text(text)
                (extra / "a.json").write_text(more or "{}")
                self.assertEqual(retention.managed_access(), refused)
                why = followup.cannot_send(self.cfg(), {"CLAUDE_CONFIG_DIR": str(self.s.projects.parent)})
                self.assertEqual(why is not None and "organization" in why, refused, why)

    def test_a_session_used_in_the_desktop_app_is_never_sent(self) -> None:
        self.repo("shop")
        entries = [Synth.text("Started."), {"type": "user", "entrypoint": "claude-desktop",
                                            "message": {"role": "user", "content": "Go on."}},
                   Synth.text("Which banner should it use?"),
                   {"type": "user", "message": {"role": "user", "content": "Wait."}}, Synth.text("Teal or coral?")]
        sid = self.s.write("shop", entries, self.ago(days=1))
        self.assertIn("desktop app", self.why()[sid])

    def test_the_home_folder_is_refused(self) -> None:
        folder = self.repo("shop")
        self.killed("shop")
        for home in (folder, folder / "sub"):
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                self.assertIn("home folder", followup._folder_problem(str(folder)))
        self.assertIsNone(followup._folder_problem(str(folder)))
        odd = self.repo("odd(name)")
        self.assertIn("characters", followup._folder_problem(str(odd)))

    def test_pick_by_number_or_id(self) -> None:
        a = self.killed("shop")
        b = self.killed("api", uuid="b0b0b0b0-0000-4000-8000-000000000001")
        n = next(r["n"] for r in self.gather().rows if r["session_uuid"] == a)
        for want in (str(n), "GS-%04d" % n, a):
            self.assertEqual(set(self.why(only=[want])), {a}, want)
        self.assertEqual(set(self.why(only=[b[:8]])), {b})
        self.killed("web")                                      # its id starts like the first one's
        with self.assertRaisesRegex(ValueError, "fits 2 sessions"):
            self.why(only=[a[:8]])
        self.assertEqual(self.why(only=["999"]), {})
        self.assertIn(b, self.why())

    def test_only_where_git_can_take_it_back(self) -> None:
        folder = self.repo("shop")
        for name, text in CLEAN_REPO.items():
            (folder / name).write_text(text)
        self.killed("shop")
        self.assertIn("uncommitted", followup._folder_problem(str(folder)))
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "x")
        (folder / "notes").mkdir()
        (folder / "notes" / "only-copy.txt").write_text("x")
        (folder / "local.db").write_text("x")
        real = os.path.realpath(str(folder))
        self.assertEqual(followup.ignored_paths(real), (None, [real + "/local.db", real + "/notes"]))
        self.send()
        deny = json.loads(self.calls[0][self.calls[0].index("--settings") + 1])["permissions"]["deny"]
        for rule in ("Write(/%s/local.db)" % real, "Edit(/%s/notes/**)" % real):
            self.assertIn(rule, deny)
        self.assertIn("git ignores its folder", followup.ignored_paths(real + "/notes")[0])
        with mock.patch.object(followup.evidence, "_git", side_effect=followup.evidence._Timeout()):
            self.assertIn("no answer", followup._folder_problem(real))

    def test_paths_git_does_not_watch(self) -> None:
        folder = self.repo("shop")
        for name in ("local.db", "kept.txt", "a.txt"):
            (folder / name).write_text("A")
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "x")
        git(folder, "update-index", "--assume-unchanged", "local.db")
        git(folder, "update-index", "--skip-worktree", "kept.txt")
        (folder / "local.db").write_text("B")
        real = os.path.realpath(str(folder))
        self.assertEqual(followup.ignored_paths(real), (None, [real + "/kept.txt", real + "/local.db"]))

    def test_settings_folders_in_a_worktree(self) -> None:
        folder = self.repo("shop")
        for part, refused in ((".claude/worktrees/w/src", False), (".claude/worktrees/w/.github/workflows", True),
                              (".claude/skills", True)):
            (folder / part).mkdir(parents=True)
            self.assertEqual("settings folder" in str(followup._folder_problem(str(folder / part))), refused, part)

    def test_a_filtered_file_and_ghosted_itself(self) -> None:
        folder = self.repo("shop")
        (folder / ".gitattributes").write_text("*.conf filter=strip\n")
        for name in ("local.conf", "a.txt"):
            (folder / name).write_text("A")
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "x")
        real = os.path.realpath(str(folder))
        self.assertEqual(followup.ignored_paths(real), (None, [real + "/local.conf"]))
        for root in (Path(real), Path(real) / "vendor" / "ghosted", Path(real).parent):
            with mock.patch.object(followup, "REPO_ROOT", root):
                self.assertIn("Ghosted runs from", followup._folder_problem(real))

    def test_an_offer_with_steps_open(self) -> None:
        self.repo("shop")
        sid = self.s.write("shop", [Synth.tool("TodoWrite", {"todos": [{"content": "x", "status": "pending"}]}),
                                    Synth.text("Tests updated. Want me to run the whole suite?")], self.ago(days=1))
        self.assertIn("polite offer", self.why()[sid])

    def test_stopped_in_the_background_list(self) -> None:
        sid = self.killed("shop")
        self.assertIn("stopped it yourself", self.why({sid: agents.LiveState("background", "stopped")})[sid])
        self.assertIsNone(self.why({sid: agents.LiveState("background", "failed")})[sid])

    def test_a_limit_that_may_still_hold(self) -> None:
        for name in ("shop", "api"):
            self.repo(name)
        unknown = self.s.limit_session("shop", self.ago(days=1), resets=None)
        self.assertIn("not known", self.why()[unknown])
        stopped = self.s.write("api", [Synth.limit(self.ago(minutes=5)), {
            "type": "user", "message": {"role": "user", "content": [
                {"type": "text", "text": "[Request interrupted by user]"}]}}], self.ago(hours=2))
        self.assertIn("stopped it yourself", self.why()[stopped])   # deferred until the reset has settled

    def test_what_the_user_stopped_is_left_alone(self) -> None:
        self.repo("shop")
        sid = self.s.write("shop", [Synth.tool("TodoWrite", {"todos": [{"content": "x", "status": "pending"}]}),
                                    Synth.text("Half done."),
                                    {"type": "user", "message": {"role": "user", "content": [
                                        {"type": "text", "text": "[Request interrupted by user]"}]}}], self.ago(days=1))
        self.assertIn("stopped it yourself", self.why()[sid])

    def test_older_than_the_window_only_when_named(self) -> None:
        self.repo("shop")
        sid = self.s.question("shop", self.ago(days=25))
        self.assertEqual(self.why(), {})
        self.assertEqual(self.why(only=[sid]), {sid: None})


class SendTests(FollowupCase):
    def test_the_command_is_narrow(self) -> None:
        sid = self.killed("shop")
        self.assertEqual(self.send(), 0)
        (argv,) = self.calls
        self.assertEqual(argv[:4], ["/x/claude", "-p", "--resume", sid])

        def after(flag: str) -> str:
            return argv[argv.index(flag) + 1]
        self.assertIn("--restricted", argv)
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(after("--permission-mode"), "dontAsk")
        self.assertEqual(set(after("--tools").split(",")), {"Read", "Glob", "Grep", "Edit", "Write"})
        settings = json.loads(after("--settings"))
        root = "/" + os.path.realpath(str(self.ws / "shop"))
        self.assertTrue(settings["disableAllHooks"])
        self.assertIn("Edit(%s/**)" % root, settings["permissions"]["allow"])
        for rule in ("Bash", "Edit(%s/**/.git/**)" % root, "Write(%s/.envrc)" % root, "mcp__*"):
            self.assertIn(rule, settings["permissions"]["deny"])
        self.assertFalse([a for a in argv if "bypass" in a.lower() or "dangerously" in a.lower()])

    def test_nothing_it_said_is_kept_or_shown(self) -> None:
        self.killed("shop")
        self.send()
        self.assertNotIn("zebra", "\n".join(self.said))
        for path, content in self.files_under_home().items():
            self.assertNotIn("zebra", content, path)

    def test_once_until_the_user_writes(self) -> None:
        sid = self.killed("shop")
        self.send(now=self.ago(days=1) + timedelta(minutes=30))
        self.assertIn("already followed up", self.why()[sid])
        path = next(self.projects.rglob(sid + ".jsonl"))

        def add(text: str) -> None:
            with open(str(path), "a") as f:
                f.write(json.dumps({"type": "user", "sessionId": sid, "cwd": str(self.ws / "shop"),
                                    "timestamp": "2026-11-07T19:00:00.000Z",
                                    "message": {"role": "user", "content": text}}) + "\n")
            os.utime(str(path), (self.ago(hours=23).timestamp(),) * 2)
        add(followup.MESSAGE)                                # our own message is not the user
        self.assertIn("already followed up", self.why()[sid])
        add("Carry on please.")
        self.assertIsNone(self.why()[sid])

    def test_recorded_before_it_starts(self) -> None:
        sid = self.killed("shop")

        def crash(*_: Any) -> Any:
            self.assertEqual(followup.load(self.cfg())[sid]["result"], "started")
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.send(runner=crash)
        self.assertIn("already followed up", self.why()[sid])

    def test_the_daily_cap_counts_every_run(self) -> None:
        for name in ("a1", "b1", "c1", "d1"):
            self.killed(name)
        self.send(cap=2)
        self.assertEqual(len(self.calls), 2)
        self.send(cap=2)
        self.assertEqual(len(self.calls), 2)
        self.send(cap=2, now=NOW + timedelta(days=1))
        self.assertEqual(len(self.calls), 4)

    def test_no_live_answer_means_no_send(self) -> None:
        self.killed("shop")
        self.assertEqual(self.send(fresh=lambda: self.gather(live=None), report=self.gather(live={})), 1)
        self.assertEqual(self.calls, [])

    def test_checked_again_just_before(self) -> None:
        running, changed = self.killed("shop"), self.killed("api")
        closed = self.killed("web")
        alive = self.killed("docs")
        report = self.gather(live={})
        os.utime(str(next(self.projects.rglob(changed + ".jsonl"))), (NOW.timestamp() + 5,) * 2)
        self.ledger().set_status(next(r["id"] for r in report.rows if r["session_uuid"] == closed), "done", now=NOW)
        live = {running: agents.LiveState("interactive", "busy", 4),
                alive: agents.state_of({"kind": "background", "state": "done", "status": "idle", "pid": 99})}
        self.send(live=live, report=report)
        self.assertEqual(self.calls, [])
        self.assertEqual(len([s for s in self.said if "skipped" in s]), 4)
        self.assertIn("running or open now", "\n".join(self.said))

    def test_an_old_list_is_never_sent(self) -> None:
        sid = self.killed("shop")
        report = self.gather(live={})

        def busy() -> Any:
            r = self.gather(live={})
            r.scan = "busy"
            return r
        self.assertEqual(self.send(fresh=busy, report=report), 1)

        def stale() -> Any:
            r = self.gather(live={})
            r.records[sid] = dict(r.records[sid], size=1)
            return r
        self.send(fresh=stale, report=report)
        self.assertEqual(self.calls, [])

    def test_settings_changed_within_the_same_second(self) -> None:
        self.repo("shop")
        self.s.question("shop", self.ago(days=1), text="Which color?")
        self.gather()
        cfg = self.cfg()
        cfg.ignore_tail_patterns = [r"Which color\?$"]
        report = self.gather(cfg=cfg, live={})        # the same instant: the ledger keeps the older reading
        ready = [r for r, w in followup.candidates(report, {}) if w is None]
        self.assertEqual(len(ready), 1)
        followup.send(cfg, report, ready, exe="/x/claude", env={"HOME": "/h"}, cap=3,
                      fresh=lambda: self.gather(cfg=cfg, live={}), live=lambda: {}, say=self.said.append,
                      now=lambda: NOW, runner=lambda *a: self.calls.append(a) or (0, OK))
        self.assertEqual(self.calls, [])
        self.assertIn("settings changed", " ".join(self.said))

    def test_the_last_look(self) -> None:
        sid = self.killed("shop")
        path = next(self.projects.rglob(sid + ".jsonl"))
        self.send(last=lambda: {sid: agents.LiveState("interactive", "idle", 9)})
        self.send(last=lambda: None)

        def closes() -> Any:
            self.ledger().set_status(self.ledger().open_items()[0]["id"], "snoozed", now=NOW,
                                     snooze_until="2026-11-20T09:00")
            return {}
        self.send(last=closes)
        self.ledger().set_status(next(iter(self.ledger().items())), "open", now=NOW)

        def grows() -> Any:
            with open(str(path), "a") as f:
                f.write("{}\n")
            return {}
        self.send(last=grows)

        def swaps() -> Any:      # the same size and date, other words
            stat = path.stat()
            path.write_text(path.read_text().replace("On it.", "Done.."))
            os.utime(str(path), ns=(stat.st_atime_ns, stat.st_mtime_ns))
            return {}
        os.utime(str(path), (self.ago(days=1).timestamp(),) * 2)
        self.send(last=swaps)
        self.assertEqual(self.calls, [])
        for words in ("running or open", "gave no answer", "closed or snoozed", "changed since"):
            self.assertIn(words, "\n".join(self.said))

    def test_another_ending_than_the_one_listed(self) -> None:
        self.repo("shop")
        sid = self.s.question("shop", self.ago(days=1))
        report = self.gather(live={})
        path = next(self.projects.rglob(sid + ".jsonl"))
        with open(str(path), "a") as f:
            for entry in ({"type": "user", "message": {"role": "user", "content": "The header."}}, Synth.text("What next?")):
                f.write(json.dumps(dict(entry, sessionId=sid, timestamp="2026-11-08T10:00:00.000Z")) + "\n")
        os.utime(str(path), (self.ago(hours=8).timestamp(),) * 2)
        self.send(report=report, fresh=lambda: pull.gather(self.cfg(), self.ledger(), NOW + timedelta(minutes=1),
                                                          window="7d", live={}))
        self.assertEqual(self.calls, [])
        self.assertIn("changed since it was listed", "\n".join(self.said))

    def test_a_run_that_broke_off_stays_recorded(self) -> None:
        sid = self.killed("shop")

        def breaks(*_: Any) -> Any:
            raise OSError("pipe")
        self.assertEqual(self.send(runner=breaks), 1)
        self.assertIn("already followed up", self.why()[sid])
        with self.assertRaises(followup.NotStarted):
            followup.run_claude(["/no/such/program"], str(self.root), {}, 1)

    def test_a_script_is_not_the_user(self) -> None:
        sid = self.killed("shop")
        self.send()
        path = next(self.projects.rglob(sid + ".jsonl"))
        entry = {"type": "user", "sessionId": sid, "timestamp": "2026-11-08T19:00:00.000Z", "message": {"role": "user", "content": "Go."}}
        with open(str(path), "a") as f:
            f.write(json.dumps(dict(entry, timestamp=None)) + "\n")       # undated: proves nothing, stops nothing
        for entrypoint, expected in (("sdk-cli", False), ("cli", True)):
            with open(str(path), "a") as f:
                f.write(json.dumps(dict(entry, entrypoint=entrypoint)) + "\n")
            self.assertEqual(followup.user_wrote_after(path, "2026-11-08T18:00:00Z"), expected)
        self.assertFalse(followup.user_wrote_after(path, "2026-11-08T20:00:00Z"))

    def test_a_second_run_still_counts_against_the_day(self) -> None:
        at = "2026-11-08T17:00:00Z"
        rec = {"at": at, "earlier": [at], "result": "finished"}
        self.assertEqual(followup.sent_today({"x": rec}, NOW, "UTC"), 2)

    def test_a_run_that_never_started_is_not_recorded(self) -> None:
        sid = self.killed("shop")

        def missing(*_: Any) -> Any:
            raise followup.NotStarted()
        self.assertEqual(self.send(runner=missing), 1)
        self.assertIsNone(self.why()[sid])

    def test_a_broken_record_stops_everything(self) -> None:
        self.killed("shop")
        self.gather()
        for broken in ("{oops", '{"sent": {"x": null}}', '{"sent": {"x": {"at": "soon"}}}'):
            (self.home / followup.STATE_NAME).write_text(broken)
            with self.assertRaises(ValueError):
                self.send()
        self.assertEqual(self.calls, [])

    def test_one_at_a_time(self) -> None:
        self.home.mkdir()
        with followup._lock(self.cfg()):
            with self.assertRaises(followup.Busy):
                with followup._lock(self.cfg()):
                    pass

    def test_outcomes(self) -> None:
        def say(**kw: Any) -> bytes:
            return json.dumps(kw).encode()
        for code, out, expected in ((0, OK, "finished"), (None, b"", "timed_out"), (1, b"not json", "failed"),
                                    (1, say(subtype="error_max_turns", is_error=True), "turn_limit"),
                                    (1, say(subtype="error_max_budget_usd", is_error=True), "budget_limit"),
                                    (0, say(subtype="success", is_error=True), "failed")):
            self.assertEqual(followup.outcome(code, out), expected)

    def test_a_real_child_gets_the_message_and_is_ended_on_time(self) -> None:
        code, out = followup.run_claude(["/bin/cat"], str(self.root), {"PATH": "/bin"}, 10)
        self.assertEqual((code, out.decode("utf-8")), (0, followup.MESSAGE))
        self.assertEqual(followup.run_claude(["/bin/sleep", "30"], str(self.root), {}, 0.2), (None, b""))
        self.assertNotIn("CLAUDECODE", followup.child_env({"CLAUDECODE": "1", "HOME": "/h"}))
        self.assertEqual(followup.child_env({"CLAUDE_CONFIG_DIR": "./p"})["CLAUDE_CONFIG_DIR"], os.path.abspath("p"))


class CliTests(FollowupCase):
    def run_cli(self, *args: str, live: Any = None, path: str = "/nowhere", **more: str) -> Any:
        self.keep_temp_sessions()
        env = {"HOME": str(self.root), "GHOSTED_HOME": str(self.home), "GHOSTED_PROJECTS_DIR": str(self.projects),
               "CLAUDE_CONFIG_DIR": str(self.projects.parent), **more,
               "GHOSTED_NOW": "2026-11-08T18:00:00Z", "PATH": path}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "_live_agents", return_value=live), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli.main(["followup"] + list(args), env)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_is_the_default(self) -> None:
        self.repo("api")
        self.killed("shop")
        self.s.question("api", self.ago(days=1))
        with mock.patch.object(followup, "send") as send:
            code, out, _ = self.run_cli(live={})
        self.assertEqual((code, send.called), (0, False))
        self.assertIn("Dry run: nothing was sent. --send would ask 2 of 2", out)
        self.assertIn("uses your Claude plan", " ".join(out.split()))
        self.assertNotIn(Q_STICKY, out)
        self.assertFalse((self.home / followup.STATE_NAME).exists())

    def test_send_needs_a_live_answer_and_claude(self) -> None:
        self.killed("shop")
        self.assertEqual(self.run_cli("--send", live=None)[0], 1)
        code, _, err = self.run_cli("--send", live={})
        self.assertEqual(code, 1)
        self.assertIn("claude is not on PATH", err)

    def test_not_with_a_phone_that_closes_items(self) -> None:
        self.killed("shop")
        self.home.mkdir(exist_ok=True)
        cfg = types.SimpleNamespace(**{**vars(self.cfg()), "adapter": "remote"})
        with mock.patch.object(cli.Ctx, "cfg", new=cfg):
            code, _, err = self.run_cli("--send", live={})
            self.assertIn("would ask 0 of 1", self.run_cli(live={})[1])
        self.assertEqual(code, 1)
        self.assertIn("phone", err)
        self.assertIn("would ask 0 of 1", self.run_cli(live=None)[1])

    def test_not_with_another_history_than_claude_uses(self) -> None:
        self.killed("shop")
        code, _, err = self.run_cli("--send", live={}, CLAUDE_CONFIG_DIR=str(self.root / "new"))
        self.assertEqual(code, 1)
        self.assertIn("another history folder", err)
        self.assertEqual(self.run_cli("GS-0001-0007", live={})[0], 1)

    def test_bad_arguments(self) -> None:
        for args in (("--max", "0"), ("--max", "99"), ("--window", "soon"), ("--daily", "08:30", "--send"), ("--s",)):
            self.assertEqual(self.run_cli(*args)[0], 2, args)


class DailyJobTests(FollowupCase):
    def ictx(self, code: int = 0, **off: int) -> Any:
        self.ran: List[List[str]] = []

        def runner(argv: Any) -> Any:
            self.ran.append(list(argv))
            return (code if "bootstrap" in argv else off.get(argv[1], 0)), "", ""
        return types.SimpleNamespace(home=self.root, le_home=self.home, le_home_is_default=False, repo=Path("/repo"),
                                     log_path=self.home / "logs" / "run.log", launchd_python="/usr/bin/python3",
                                     domain="gui/501", runner=runner)

    def test_on_and_off(self) -> None:
        ictx = self.ictx()
        self.assertIsNone(followup.job_on(ictx, "/x/bin/claude", 8, 30))
        path = followup.job_path(self.root)
        job = plistlib.loads(path.read_bytes())
        self.assertEqual(job["ProgramArguments"][-2:], ["--window", "7d"])
        self.assertEqual(job["StartCalendarInterval"], {"Hour": 8, "Minute": 30})
        self.assertFalse(job["RunAtLoad"])
        self.assertTrue(job["EnvironmentVariables"]["PATH"].startswith("/x/bin:"))
        self.assertTrue(followup.job_off(ictx))
        self.assertFalse(path.exists())

    def test_it_reads_the_same_sessions_as_this_terminal(self) -> None:
        env = {"CLAUDE_CONFIG_DIR": "/x/claude", "GHOSTED_PROJECTS_DIR": "/x/p", "ANTHROPIC_API_KEY": "zebra"}
        job = plistlib.loads(followup.job_plist(self.ictx(), "/x/claude", 8, 0, "today", env))
        self.assertEqual(job["ProgramArguments"][-4:], ["followup", "--send", "--window", "today"])
        self.assertEqual((job["EnvironmentVariables"]["CLAUDE_CONFIG_DIR"],
                          job["EnvironmentVariables"]["GHOSTED_PROJECTS_DIR"]), ("/x/claude", "/x/p"))
        self.assertNotIn("zebra", str(job))

    def test_off_is_only_said_when_it_is_off(self) -> None:
        followup.job_on(self.ictx(), "/x/claude", 8, 0)
        with self.assertRaises(RuntimeError):
            followup.job_off(self.ictx(bootout=124, print=0))
        self.assertTrue(followup.job_path(self.root).exists())
        self.assertIn("did not confirm", followup.job_on(self.ictx(5, bootout=124, print=0), "/x/claude", 9, 0))
        self.assertTrue(followup.job_path(self.root).exists())
        self.assertTrue(followup.job_off(self.ictx(bootout=3, print=113)))   # there, but not loaded
        self.assertFalse(followup.job_off(self.ictx(bootout=3, print=113)))

    def test_a_job_that_does_not_load_is_removed(self) -> None:
        self.assertIn("could not load", followup.job_on(self.ictx(5), "/x/claude", 8, 0))
        self.assertFalse(followup.job_path(self.root).exists())

    def test_install_all_never_turns_it_on(self) -> None:
        from core import install

        self.assertNotIn("followup", install.COMPONENTS)


del FollowupCase  # only a base class


if __name__ == "__main__":
    unittest.main()
