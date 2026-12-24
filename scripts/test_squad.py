"""Run with: python3 scripts/test_squad.py"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import squad

SESSION = "11111111-aaaa"


def stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))


def reply(at, id_, output=100, model="claude-sonnet-5-6", stop=None, **usage):
    return {"type": "assistant", "timestamp": stamp(at), "message": {
        "id": id_, "model": model, "stop_reason": stop, "content": [],
        "usage": {"input_tokens": 10, "output_tokens": output, **usage}}}


class SquadTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        squad.HOME, squad.PROJECTS = root / "home", root / "projects"
        squad.CACHE.clear()
        self.alerts = []
        squad.notify = lambda kind, state: self.alerts.append((kind, state["message"]))
        self.workspace = root / "work"
        self.workspace.mkdir()
        self.logs = squad.PROJECTS / "repo"
        (self.logs / SESSION / "subagents").mkdir(parents=True)
        self.start = time.time() - 1000
        self.state = {"session": SESSION, "started": self.start, "title": "Notes", "repo": "/r", "branch": "b",
                      "workspace": str(self.workspace), "log": []}
        squad.set_status(self.state, "working")
        self.write(self.logs / f"{SESSION}.jsonl", [reply(self.start - 50, "before", 999), reply(self.start + 1, "lead")])

    def write(self, path, entries):
        with open(path, "a") as f:
            f.writelines(json.dumps(e) + "\n" for e in entries)

    def agent(self, id_, label, at, finished=True, **meta):
        base = self.logs / SESSION / "subagents" / f"agent-{id_}"
        Path(f"{base}.meta.json").write_text(json.dumps({"description": label, "finished": finished, **meta}))
        self.write(f"{base}.jsonl", [reply(self.start + at, id_)])

    def report(self, name, verdict):
        (self.workspace / name).write_text(f"text\nVERDICT: {verdict}\n")

    def hook(self, name, **event):
        squad.sys.stdin = __import__("io").StringIO(json.dumps({"session_id": SESSION, "hook_event_name": name, **event}))
        squad.cmd_hook()

    def test_usage_counts_each_response_once_and_prices_cache(self):
        path = self.logs / "x.jsonl"
        self.write(path, [reply(1, "m", 1), reply(1, "m", 1_000_000, cache_creation_input_tokens=300_000,
                          cache_read_input_tokens=1_000_000, cache_creation={"ephemeral_1h_input_tokens": 100_000})])
        used = squad.usage_of(squad.transcript(path).messages.values())
        self.assertEqual(used["tokens"], 10 + 300_000 + 1_000_000)
        self.assertAlmostEqual(used["cost"], 10 + 0.2 * 2.5 + 0.1 * 4 + 0.1 + 10 * 2 / 1e6)

    def test_unknown_model_is_reported_not_guessed(self):
        used = squad.usage_of([(1, "claude-new-9", {"output_tokens": 5})])
        self.assertEqual((used["cost"], used["unpriced"]), (0, 5))

    def test_partial_last_line_is_read_later(self):
        path, line = self.logs / "y.jsonl", json.dumps(reply(1, "m"))
        path.write_text(line[:20])
        self.assertEqual(squad.transcript(path).messages, {})
        with open(path, "a") as f:
            f.write(line[20:] + "\n")
        self.assertEqual(len(squad.transcript(path).messages), 1)

    def test_labels(self):
        self.assertEqual(squad.parse_label("P2 R3 tester"), ("tester", 2, 3))
        self.assertEqual(squad.parse_label("Tester for part 1 round 2"), ("tester", 1, 2))
        self.assertEqual(squad.parse_label("Plan critic"), ("critic", None, None))

    def test_loop_goes_back_to_the_coder(self):
        (self.workspace / "part-1.md").write_text("# Part 1: Read notes\n")
        (self.workspace / "part-2.md").write_text("# Part 2: Search\n")
        for at, role in enumerate(["coder", "tester", "reviewer"], 10):
            self.agent(role, f"P1 R1 {role}", at)
        self.agent("helper", None, 11, parentAgentId="tester")
        self.report("part-1-r1-reviewer.md", "CHANGES")
        run = squad.snapshot(SESSION)
        self.assertEqual([p["title"] for p in run["parts"]], ["Read notes", "Search"])
        self.assertEqual(run["queue"][0]["what"], "Part 1, round 2: coder")
        self.assertEqual(run["queue"][-3]["when"], "part 1 passes")
        self.assertEqual({r["name"] for r in run["roles"]}, {"lead", "coder", "tester", "reviewer"})
        self.assertEqual(run["total"]["output"], 500)

    def test_part_passes_only_with_reviewer_and_security(self):
        self.agent("a", "P1 R1 reviewer", 10)
        self.report("part-1-r1-reviewer.md", "PASS")
        self.assertEqual(squad.snapshot(SESSION)["parts"][0]["status"], "active")
        self.agent("b", "P1 R1 security", 11)
        self.report("part-1-r1-security.md", "PASS")
        self.assertEqual(squad.snapshot(SESSION)["parts"][0]["status"], "passed")

    def test_stop_alerts_once_and_only_when_nothing_runs(self):
        self.hook("Stop", background_tasks=[{"id": "1"}])
        self.assertEqual(self.alerts, [])
        self.hook("Stop", background_tasks=[])
        self.hook("Notification", message="again")
        self.assertEqual(len(self.alerts), 1)
        self.hook("UserPromptSubmit")
        self.assertEqual(squad.load_state(SESSION)["status"], "working")

    def test_alert_carries_the_question_and_a_link_to_the_session(self):
        self.state["host"] = "local_12-ab"
        squad.save_state(self.state)
        self.hook("Stop", background_tasks=[], last_assistant_message="Here is the opinion.\n\n**Do you approve the plan?**")
        self.assertEqual(self.alerts, [("waiting", "Do you approve the plan?")])
        run = squad.snapshot(SESSION)
        self.assertIn("Here is the opinion.", run["question"])
        self.assertEqual(run["answer_url"], "claude://code/needs-input?session=local_12-ab")
        self.assertIsNone(squad.answer_url({"host": "x&y"}))

    def test_question_with_options(self):
        self.hook("PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": [
            {"question": "Which one?", "options": [{"label": "A", "description": "first"}]}]})
        self.assertEqual(self.alerts, [("waiting", "Which one?")])
        self.assertIn("**A:** first", squad.load_state(SESSION)["question"])

    def test_office_shows_squads_and_other_sessions(self):
        self.agent("a", "P1 R1 coder", 990, finished=False)
        other = "22222222-bbbb"
        self.write(self.logs / f"{other}.jsonl", [
            {"type": "ai-title", "aiTitle": "Fix login"}, {"entrypoint": "cli", **reply(time.time(), "x", stop="end_turn"), "cwd": "/w/shop"}])
        self.write(self.logs / "33333333-cccc.jsonl", [{"entrypoint": "sdk-cli", **reply(time.time(), "y")}])
        squad_room, plain = squad.office()
        self.assertEqual((squad_room["title"], plain["title"], plain["folder"]), ("Notes", "Fix login", "shop"))
        people = {p["role"]: p["state"] for p in squad_room["people"]}
        self.assertEqual((people["coder"], people["tester"], people["lead"]), ("working", "idle", "idle"))
        self.assertEqual(plain["people"][0]["state"], "you")

    def test_office_drops_finished_and_old_sessions(self):
        old = "22222222-bbbb"
        self.write(self.logs / f"{old}.jsonl", [reply(time.time() - 2 * squad.OFFICE_WINDOW, "x"), {"type": "cost-state"}])
        self.assertEqual([r["id"] for r in squad.office()], [SESSION])  # the old file was touched just now
        squad.cmd_finish(SESSION, "done", "ok")
        self.assertEqual(squad.office(), [])
        self.write(self.logs / f"{SESSION}.jsonl", [reply(time.time() + 120, "later")])
        self.assertEqual([r["squad"] for r in squad.office()], [False])  # used again after the run

    def test_no_alert_after_done(self):
        squad.cmd_finish(SESSION, "done", "ok")
        self.hook("Stop", background_tasks=[])
        self.assertEqual(self.alerts, [("done", "ok")])

    def test_alert_text_cannot_reach_powershell(self):
        script = squad.windows_alert_script("waiting", "t", "'; calc; $(calc) \u05e9", "C:\\a.wav", "http://localhost/")
        self.assertNotIn("calc", script)

    def test_doing_is_readable(self):
        self.assertEqual(squad.doing("Edit: /a/b/notes.py"), "Editing notes.py")
        self.assertEqual(squad.doing("Bash: Run tests"), "Run tests")
        self.assertEqual(squad.doing("mcp__x__y"), "Using a tool")

    def test_mac_and_linux_alerts(self):
        alert = ("waiting", "Title", "$(rm) \"text\"", "/s.wav", "Answer", "claude://x")
        dialog, sound = squad.desktop_alerts(*alert, system="darwin")
        self.assertEqual((dialog[0], dialog[-4:], sound), ("osascript", ["Title", "$(rm) \"text\"", "Answer", "claude://x"], ["afplay", "/s.wav"]))
        shown, played = squad.desktop_alerts(*alert, system="linux", which=lambda name: name in ("notify-send", "aplay") and name)
        self.assertNotIn("$(rm)", shown[2])
        self.assertEqual((shown[4], shown[5:], played), ("critical", list(alert[1:3] + alert[4:]), ["aplay", "/s.wav"]))
        self.assertEqual(squad.desktop_alerts(*alert, system="linux", which=lambda name: None), [])

    def test_session_id_cannot_leave_the_folder(self):
        with self.assertRaises(ValueError):
            squad.state_path("../x")


if __name__ == "__main__":
    unittest.main()
