import io
import json
import os
import sys
import tempfile
import time
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from archplan import cli, presence, project  # noqa: E402
from archplan.presence import Presence, Summary, delivered, summarize, turn  # noqa: E402
from archplan.store import Store  # noqa: E402


class PresenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "app.py").write_text("x = 1\n")
        self.p = project.init(self.root)
        self.d = self.p.path("agents")

    def tearDown(self):
        self.tmp.cleanup()

    def sm(self, now=None):
        return summarize(self.d, now or time.time())

    def test_connected_while_the_server_runs(self):
        self.assertFalse(self.sm()["connected"])
        a = Presence(self.p)
        s = self.sm()
        self.assertTrue(s["connected"])
        self.assertFalse(s["listening"])
        self.assertIn("agents/", self.p.path(".gitignore").read_text())
        a.listening(True)
        self.assertTrue(self.sm()["listening"])
        a.saw({"t1": 2})
        a.saw({"t1": 3})
        self.assertEqual(self.sm()["seen"], {"t1": 3})
        k = self.sm()["key"]
        a._write()  # a heartbeat alone does not change the key
        self.assertEqual(self.sm()["key"], k)
        a.close()
        self.assertFalse(self.sm()["connected"])
        self.assertEqual(os.listdir(self.d), [])

    def test_stale_and_planted_files(self):
        a = Presence(self.p)
        self.assertFalse(self.sm(time.time() + 120)["connected"])  # missed beats
        a.close()
        os.makedirs(self.d, exist_ok=True)
        pid = os.getpid()
        (self.d / f"m-{pid}-0000000a.json").write_text(json.dumps({"beat": time.time() + 3600, "seen": {"x": 1}}))
        (self.d / f"m-{pid}-0000000b.json").write_text("[1, 2]")
        (self.d / f"m-{pid}-0000000c.json").write_text(json.dumps({"beat": "now"}))
        (self.d / "other.json").write_text(json.dumps({"beat": time.time()}))
        self.assertFalse(self.sm()["connected"])
        (self.d / f"m-{pid}-0000000d.json").write_text(json.dumps(
            {"beat": time.time(), "listening": "yes", "seen": {"__proto__": 1, "t": True, "u": -1, "v": 2}}))
        s = self.sm()
        self.assertTrue(s["connected"])
        self.assertFalse(s["listening"])
        self.assertEqual(s["seen"], {"__proto__": 1, "v": 2})

    @unittest.skipIf(sys.platform == "win32", "no pid check on Windows")
    def test_dead_pid(self):
        os.makedirs(self.d, exist_ok=True)
        (self.d / "m-999999999-0000000a.json").write_text(json.dumps({"beat": time.time()}))
        self.assertFalse(self.sm()["connected"])

    @unittest.skipIf(sys.platform == "win32", "symlinks")
    def test_symlinked_dir_is_refused(self):
        other = tempfile.mkdtemp()
        os.symlink(other, self.d)
        a = Presence(self.p)
        self.assertIsNone(a.file)
        self.assertEqual(os.listdir(other), [])
        self.assertFalse(self.sm()["connected"])
        a.close()

    def test_turns_from_hooks(self):
        a = Presence(self.p)
        turn(self.p, "s/1", "UserPromptSubmit", {"t": 1})
        self.assertTrue((self.d / "s-s1.json").exists())
        s = self.sm()
        self.assertTrue(s["busy"])
        self.assertEqual(s["seen"], {"t": 1})
        turn(self.p, "s/1", "Stop")
        self.assertFalse(self.sm()["busy"])
        self.assertEqual(self.sm()["seen"], {"t": 1})
        turn(self.p, "s/1", "SessionEnd")
        self.assertFalse((self.d / "s-s1.json").exists())
        turn(self.p, "", "UserPromptSubmit")
        self.assertEqual(sorted(os.listdir(self.d)), [a.file.name])
        a.close()

    def test_busy_needs_a_connected_agent(self):
        turn(self.p, "s1", "UserPromptSubmit")
        self.assertFalse(self.sm()["busy"])

    def test_summary_is_cached(self):
        s = Summary(self.p, every=60)
        self.assertFalse(s()["connected"])
        a = Presence(self.p)
        self.assertFalse(s()["connected"])
        a.close()

    def test_delivered(self):
        th = {"id": "t1", "messages": [{}, {}]}
        self.assertEqual(delivered("read_thread", th), {"t1": 2})
        self.assertEqual(delivered("list_threads", [{"id": "t1", "messages": 2}]), {"t1": 2})
        self.assertEqual(delivered("wait_for_comments", [{"id": "t1", "messages": 2}]), {"t1": 2})
        self.assertEqual(delivered("status", {"threads": {"waiting_on_agent": [{"id": "t2", "messages": 1}]}}),
                         {"t2": 1})
        big = [{"id": f"t{i}", "messages": 1, "last": {"text": "x" * 1000}} for i in range(100)]
        self.assertEqual(delivered("list_threads", big), {})  # may be cut before the model sees it
        self.assertEqual(delivered("get_plan", {"id": "t1", "messages": []}), {})


class HookPresenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.p = project.init(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_watch_reports_editor_save_without_plan(self):
        from archplan.watch import watch

        def tick():
            self.p.save_target({"components": []}, "editor")
            yield None

        events = []
        with unittest.mock.patch("archplan.watch.time.sleep", side_effect=tick()):
            with self.assertRaises(StopIteration):
                watch(self.p, emit=events.append)
        self.assertIn("changed target", events[0])

    def test_editor_changes_between_checks(self):
        from archplan.mcp import Agent
        agent = Agent(self.p)
        self.assertEqual(self.hook("SessionStart"), "")
        self.p.save_target({"components": []}, "editor")
        self.p.save_target({"components": []}, "agent")
        self.assertIn("changed target", self.hook("UserPromptSubmit"))
        self.assertEqual(agent.wait_for_changes(0), {"changed": ["target"], "editor_rev": 1})
        self.p.save_target({"components": []}, "agent")
        self.assertEqual(self.hook("UserPromptSubmit"), "")
        self.assertEqual(agent.wait_for_changes(0)["changed"], [])
        self.p.path("boundaries.json").write_text("{}")
        self.assertEqual(agent.wait_for_changes(1)["changed"], ["boundaries"])
        self.assertIn("boundaries", self.hook("UserPromptSubmit"))

    def test_change_during_wait_is_delivered_once_per_connection(self):
        from archplan.mcp import Agent
        first, second = Agent(self.p), Agent(self.p)
        profile = self.p.path("architecture.json")
        with unittest.mock.patch("archplan.core.store.time.sleep", side_effect=lambda _: profile.write_text("{}")):
            self.assertEqual(first.wait_for_changes(1)["changed"], ["architecture"])
        self.assertEqual(first.wait_for_changes(0)["changed"], [])
        self.assertEqual(second.wait_for_changes(0)["changed"], ["architecture"])
        profile.unlink()
        self.assertEqual(first.wait_for_changes(0)["changed"], ["architecture"])

    def test_poll_groups_collaboration_changes(self):
        from archplan.mcp import Agent
        from archplan.suggestions import Suggestions
        agent = Agent(self.p)
        Store(self.p.dir).create("comp:x", "x", "look", "human")
        Suggestions(self.p.dir).create([])
        self.p.path("handovers.json").write_text('{"handovers": [], "version": 1}')
        self.assertCountEqual(agent.wait_for_changes(0)["changed"], ["threads", "suggestions", "handover"])
        self.assertEqual(agent.wait_for_changes(0)["changed"], [])

    def test_existing_editor_revision_is_a_baseline(self):
        from archplan.mcp import Agent
        self.p.set_state(target_rev=3, target_by="editor")
        agent = Agent(self.p)
        self.p.save_target({"components": []}, "agent")
        self.assertEqual(agent.wait_for_changes(0), {"changed": [], "editor_rev": 3})

    def hook(self, event):
        sys.stdin = io.StringIO(json.dumps({"session_id": "abc", "hook_event_name": event, "cwd": str(self.root)}))
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                cli.main(["hook"])
        finally:
            sys.stdin = sys.__stdin__
        return buf.getvalue()

    def test_prompt_marks_busy_and_shown(self):
        th = Store(self.p.dir).create("comp:x", "x", "look", "human")
        a = Presence(self.p)
        self.assertIn("look", self.hook("UserPromptSubmit"))
        s = summarize(self.p.path("agents"), time.time())
        self.assertTrue(s["busy"])
        self.assertEqual(s["seen"], {th["id"]: 1})
        self.assertEqual(self.hook("Stop"), "")
        self.assertFalse(summarize(self.p.path("agents"), time.time())["busy"])
        a.close()


class WorktreeHintTest(unittest.TestCase):
    """A session in a git worktree, with Claude Code opened in the main checkout."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.main, self.root = base / "main", base / "worktree"
        self.main.mkdir()
        self.root.mkdir()
        self.p = project.init(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, event, opened):
        sys.stdin = io.StringIO(json.dumps({"session_id": "abc", "hook_event_name": event, "cwd": str(self.root)}))
        buf = io.StringIO()
        try:
            with unittest.mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(opened)}), redirect_stdout(buf):
                cli.main(["hook"])
        finally:
            sys.stdin = sys.__stdin__
        return buf.getvalue()

    def test_tells_the_agent_once_to_use_the_worktree(self):
        out = self.hook("SessionStart", self.main)
        self.assertIn(f'use_project tool with dir="{self.root}"', out)
        self.assertIn(f"archplan watch --dir {self.root}", out)
        self.assertEqual(self.hook("UserPromptSubmit", self.main), "")  # once per session

    def test_quiet_when_opened_in_the_project(self):
        self.assertEqual(self.hook("SessionStart", self.root), "")
        self.assertEqual(self.hook("SessionStart", self.root / "sub"), "")


class UseProjectTest(unittest.TestCase):
    """use_project points a running MCP server at another project."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.a, self.b = base / "a", base / "b"
        (self.a / "src").mkdir(parents=True)
        self.b.mkdir()
        self.pa, self.pb = project.init(self.a), project.init(self.b)

    def tearDown(self):
        self.tmp.cleanup()

    def serve(self, calls, start=None):
        """Run the MCP loop over calls; returns the messages it sent and the
        presence summaries of a and b while each call's answer went out."""
        from archplan import mcp
        reqs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}]
        reqs += [{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call", "params": {"name": n, "arguments": a}}
                 for i, (n, a) in enumerate(calls)]
        out, states = io.StringIO(), []
        real = out.write

        def write(text):
            if '"id": 0' not in text and '"result"' in text:
                states.append({k: summarize(p.path("agents"), time.time())["connected"]
                               for k, p in (("a", self.pa), ("b", self.pb))})
            return real(text)

        def find():
            if start is None:
                raise project.ProjectError("no .archplan directory here or above")
            return start
        sys.stdin = io.StringIO("".join(json.dumps(x) + "\n" for x in reqs))
        try:
            with unittest.mock.patch.object(out, "write", write), redirect_stdout(out):
                mcp.serve(find=find)
        finally:
            sys.stdin = sys.__stdin__
        return [json.loads(l) for l in out.getvalue().splitlines()], states

    def text(self, msg):
        return json.loads(msg["result"]["content"][0]["text"])

    def test_from_no_project(self):
        msgs, states = self.serve([("use_project", {"dir": str(self.a / "src")}), ("list_threads", {})])
        self.assertEqual(msgs[1], {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        r = self.text(msgs[2])
        self.assertEqual((r["root"], r["switched_from"]), (str(self.a), None))
        self.assertNotIn("isError", msgs[3]["result"])
        self.assertEqual(states, [{"a": True, "b": False}] * 2)
        self.assertFalse(summarize(self.pa.path("agents"), time.time())["connected"])

    def test_switch_moves_presence(self):
        msgs, states = self.serve([("status", {}), ("use_project", {"dir": str(self.b)}),
                                   ("use_project", {"dir": str(self.b)})], start=self.pa)
        self.assertEqual(self.text(msgs[1])["root"], str(self.a))
        self.assertEqual(self.text(msgs[2])["switched_from"], str(self.a))
        self.assertIsNone(self.text(msgs[3])["switched_from"])
        self.assertEqual(states, [{"a": True, "b": False}, {"a": False, "b": True}, {"a": False, "b": True}])
        self.assertNotIn("list_changed", json.dumps(msgs))

    def test_bad_dir_keeps_the_project(self):
        msgs, _ = self.serve([("use_project", {"dir": "relative/path"}), ("use_project", {"dir": self.tmp.name}),
                              ("use_project", {}), ("status", {})], start=self.pa)
        for m, why in zip(msgs[1:4], ("absolute", "no .archplan", "required")):
            self.assertTrue(m["result"]["isError"])
            self.assertIn(why, m["result"]["content"][0]["text"])
        self.assertEqual(self.text(msgs[4])["root"], str(self.a))


class WatchTest(unittest.TestCase):
    def test_monitor_reports_what_it_sent(self):
        import threading
        from archplan.watch import watch
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = project.init(Path(tmp.name))
        s = Store(p.dir)
        th = s.create("comp:x", "x", "first", "human")
        got, lines = {}, []

        class Done(Exception):
            pass

        def saw(d):
            got.update(d)
            raise Done
        threading.Timer(0.1, lambda: s.reply(th["id"], "second", "human")).start()
        with self.assertRaises(Done):
            watch(p, 0.02, emit=lines.append, saw=saw)
        self.assertEqual(got, {th["id"]: 2})
        self.assertIn("second", lines[0])


class ServeTest(unittest.TestCase):
    def test_mcp_loop_records_what_it_showed(self):
        from archplan import mcp
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = project.init(Path(tmp.name))
        th = Store(p.dir).create("comp:x", "x", "look", "human")
        d = p.path("agents")
        seen = {}
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "read_thread", "arguments": {"id": th["id"]}}}]
        real = presence.Presence.close

        def close(self):  # look before the file goes away
            seen.update(summarize(d, time.time()))
            real(self)
        sys.stdin = io.StringIO("".join(json.dumps(x) + "\n" for x in lines))
        try:
            with unittest.mock.patch.object(presence.Presence, "close", close), redirect_stdout(io.StringIO()):
                mcp.serve(find=lambda: p)
        finally:
            sys.stdin = sys.__stdin__
        self.assertTrue(seen["connected"])
        self.assertEqual(seen["seen"], {th["id"]: 1})
        self.assertFalse(summarize(d, time.time())["connected"])


if __name__ == "__main__":
    unittest.main()
