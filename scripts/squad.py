#!/usr/bin/env python3
"""Live dashboard and alerts for ron-team-squad. Standard library only.

squad.py open  SESSION                   start tracking and open the dashboard
squad.py setup SESSION WORKSPACE TITLE   connect the feature's workspace
squad.py done  SESSION MESSAGE           alert: finished
squad.py fail  SESSION MESSAGE           alert: failed, needs the user
squad.py hook                            Claude Code hook (JSON on stdin)

Progress, tokens and cost are read from Claude Code's own transcripts and the
squad's report files, so tracking costs the agents almost nothing.
"""
import base64
import html
import json
import math
import os
import re
import shutil
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import wave
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path.home() / ".ron-team-squad"
PROJECTS = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
SCRIPT = Path(__file__).resolve()
PORTS = range(7717, 7727)
LESSONS = "improvement-report.md"
STEPS = ["coder", "tester", "reviewer", "security"]
ROLES = ["critic", *STEPS, "coach"]
MAX_ROUNDS = 5
STUCK_AFTER = 15 * 60
OFFICE_WINDOW = 3600
IDLE_EXIT = 12 * 3600

# USD per million tokens: input, 5m cache write, 1h cache write, cache read, output.
# From https://platform.claude.com/docs/en/about-claude/pricing (2026-12-23).
# shortcut: standard list prices only, add fast mode and web search if the squad uses them.
PRICES = {
    "claude-fable-5-2": (8, 10, 16, 0.20, 40),
    "claude-fable-5-1": (10, 12.5, 20, 0.25, 50),
    "claude-fable-5": (10, 12.5, 20, 1, 50),
    "claude-opus-5-6": (4, 5, 8, 0.20, 20),
    "claude-opus-5-5": (4, 5, 8, 0.20, 20),
    "claude-opus-5": (5, 6.25, 10, 0.50, 25),
    "claude-opus-4": (5, 6.25, 10, 0.50, 25),
    "claude-sonnet-5-6": (2, 2.5, 4, 0.10, 10),
    "claude-sonnet-5-5": (2, 2.5, 4, 0.10, 10),
    "claude-sonnet-5": (2, 2.5, 4, 0.20, 10),
    "claude-sonnet-4": (3, 3.75, 6, 0.30, 15),
    "claude-haiku-5-5": (0.10, 0.125, 0.20, 0.01, 0.50),
    "claude-haiku-4-5": (1, 1.25, 2, 0.10, 5),
}


# ---------- state ----------

def state_path(session):
    if not re.fullmatch(r"[\w-]+", session or ""):
        raise ValueError("bad session id")
    return HOME / f"{session}.json"


def load_state(session):
    try:
        return json.loads(state_path(session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_state(state):
    HOME.mkdir(mode=0o700, exist_ok=True)
    path = state_path(state["session"])
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(path)


def set_status(state, status, message="", question=""):
    now = time.time()
    state.update(status=status, message=message, question=question[:20_000], since=now)
    if status != "working":
        state["log"].append({"at": now, "kind": status, "text": message})
    save_state(state)


# ---------- transcripts ----------

def epoch(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else None


class Transcript:
    """Reads a transcript that only ever grows, one new chunk at a time."""

    def __init__(self, path):
        self.path, self.offset = path, 0
        self.messages = {}
        self.first = self.last = self.last_assistant = None
        self.action, self.skill, self.ended = "", "", False
        self.title = self.folder = self.entrypoint = ""

    def refresh(self):
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            chunk = f.read()
        chunk = chunk[:chunk.rfind(b"\n") + 1]
        self.offset += len(chunk)
        for line in chunk.splitlines():
            try:
                self._add(json.loads(line))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return self

    def _add(self, entry):
        self.title = entry.get("customTitle") or entry.get("aiTitle") or self.title
        self.folder = self.folder or entry.get("cwd") or ""
        self.entrypoint = self.entrypoint or entry.get("entrypoint") or ""
        if entry.get("type") not in ("user", "assistant"):
            return
        at = epoch(entry.get("timestamp"))
        self.first = self.first or at
        self.last = at or self.last
        self.ended = False
        if entry["type"] == "user":
            return
        message = entry["message"]
        if message.get("model") == "<synthetic>":
            return
        self.last_assistant = at
        self.skill = self.skill or entry.get("attributionSkill") or ""
        self.ended = message.get("stop_reason") == "end_turn"
        # One response is split over several lines that repeat its usage: keep the last.
        self.messages[message["id"]] = (at, message.get("model", ""), message.get("usage") or {})
        for block in message.get("content") or []:
            if block.get("type") == "tool_use" and block["name"] != "SubagentHandback":
                given = block.get("input") or {}
                detail = next((given[k] for k in ("description", "skill", "file_path", "pattern", "command")
                               if isinstance(given.get(k), str)), "")
                self.action = f"{block['name']}: {detail}"[:140] if detail else block["name"]


CACHE = {}


def transcript(path):
    item = CACHE.setdefault(str(path), Transcript(path))
    try:
        return item.refresh()
    except OSError:
        return item


def price_of(model):
    best = max((name for name in PRICES if model.startswith(name)), key=len, default=None)
    return PRICES.get(best)


def usage_of(messages, since=0):
    """Token counts, estimated cost and cost per model. "tokens" leaves out what was re-read from the cache."""
    total = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "cost": 0.0, "unpriced": 0, "models": {}}
    for at, model, usage in messages:
        if (at or 0) < since:
            continue
        written = usage.get("cache_creation_input_tokens") or 0
        long_lived = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
        fresh = usage.get("input_tokens") or 0
        read = usage.get("cache_read_input_tokens") or 0
        out = usage.get("output_tokens") or 0
        price = price_of(model)
        cost = 0.0
        if price:
            counts = (fresh, written - long_lived, long_lived, read, out)
            cost = sum(n * p for n, p in zip(counts, price)) / 1e6
            if model.startswith("claude-haiku-5-5") and fresh + written + read > 100_000:
                cost *= 5
        else:
            total["unpriced"] += fresh + written + read + out
        for key, n in (("input", fresh), ("cache_write", written), ("cache_read", read), ("output", out), ("cost", cost)):
            total[key] += n
        row = total["models"].setdefault(model, {"tokens": 0, "cost": 0.0})
        row["tokens"] += fresh + written + out
        row["cost"] += cost
    total["tokens"] = sum(total[k] for k in ("input", "cache_write", "output"))
    return total


def merge(usages):
    total = usage_of([])
    for usage in usages:
        for key in total:
            if key != "models":
                total[key] += usage[key]
        for model, row in usage["models"].items():
            into = total["models"].setdefault(model, {"tokens": 0, "cost": 0.0})
            into["tokens"] += row["tokens"]
            into["cost"] += row["cost"]
    return total


# ---------- snapshot ----------

def parse_label(text):
    """'P2 R1 tester' or 'Tester for part 2 round 1' -> ('tester', 2, 1)"""
    role = re.search(r"coder|tester|reviewer|security|critic|critique|coach", text, re.I)
    part = re.search(r"\bP(?:art)?\s*(\d+)", text, re.I)
    round_ = re.search(r"\bR(?:ound)?\s*(\d+)", text, re.I)
    name = role.group().lower().replace("critique", "critic") if role else "other"
    return name, int(part.group(1)) if part else None, int(round_.group(1)) if round_ else None


def read_verdict(workspace, part, round_, role):
    if not workspace or role not in ("reviewer", "security"):
        return None
    try:
        lines = (Path(workspace) / f"part-{part}-r{round_}-{role}.md").read_text(encoding="utf-8").split("\n")
    except OSError:
        return None
    found = re.search(r"VERDICT:\s*(PASS|CHANGES)", next((l for l in reversed(lines) if l.strip()), ""))
    return found.group(1) if found else None


def sessions_of(state):
    """This session, plus earlier ones that worked on the same feature."""
    sessions = {}
    if state.get("workspace"):
        try:
            sessions = json.loads((Path(state["workspace"]) / "sessions.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    sessions.setdefault(state["session"], state["started"])
    return {s: at for s, at in sessions.items() if re.fullmatch(r"[\w-]+", s)}


def agents_of(state):
    agents = {}
    for session, started in sessions_of(state).items():
        for meta_path in PROJECTS.glob(f"*/{session}/subagents/**/agent-*.meta.json"):
            log_path = Path(str(meta_path).replace(".meta.json", ".jsonl"))
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            log = transcript(log_path)
            if not log.first or log.first < started:
                continue
            label = (meta.get("description") or meta.get("name") or (log.skill and f"{log.skill} (skill)")
                     or meta.get("agentType") or "agent")
            role, part, round_ = parse_label(label)
            agents[log_path.stem.removeprefix("agent-")] = {
                "label": label, "role": role, "part": part, "round": round_,
                "parent": meta.get("parentAgentId"), "start": log.first, "last": log.last,
                "running": not (meta.get("finished") or log.ended) and state["status"] != "done",
                "action": log.action, "usage": usage_of(log.messages.values()),
            }
    for agent in agents.values():
        top = agent
        while top["parent"] in agents:
            top = agents[top["parent"]]
        if top is not agent:
            agent.update(role=top["role"], part=top["part"], round=top["round"],
                         running=agent["running"] and top["running"])
    return agents


def part_titles(workspace):
    titles = {}
    for path in Path(workspace).glob("part-*.md") if workspace else []:
        number = re.fullmatch(r"part-(\d+)\.md", path.name)
        if number:
            first = path.read_text(encoding="utf-8").lstrip().split("\n")[0]
            title = re.sub(r"^#+\s*(part\s*\d+\s*[:.\-\u2013\u2014]*\s*)?", "", first, flags=re.I).strip()
            titles[int(number.group(1))] = title or f"Part {number.group(1)}"
    return titles


def build_parts(agents, workspace):
    titles = part_titles(workspace)
    main = [a for a in agents if not a["parent"] and a["role"] in STEPS and a["part"]]
    parts = []
    for n in sorted(titles.keys() | {a["part"] for a in main}):
        rounds = {}
        for agent in sorted((a for a in main if a["part"] == n), key=lambda a: a["start"]):
            r = agent["round"] or 1
            verdict = None if agent["running"] else read_verdict(workspace, n, r, agent["role"])
            agent["verdict"] = verdict
            rounds.setdefault(r, {})[agent["role"]] = {
                "state": "running" if agent["running"] else (verdict or "done").lower(),
                "start": agent["start"], "end": None if agent["running"] else agent["last"]}
        latest = rounds[max(rounds)] if rounds else {}
        passed = all(latest.get(s, {}).get("state") == "pass" for s in ("reviewer", "security"))
        spent = merge(a["usage"] for a in agents if a["part"] == n)
        parts.append({"n": n, "title": titles.get(n, f"Part {n}"),
                      "status": "passed" if passed else "active" if rounds else "waiting",
                      "rounds": [{"n": r, "steps": rounds[r]} for r in sorted(rounds)],
                      "cost": spent["cost"], "tokens": spent["tokens"]})
    return parts


def build_queue(state, parts):
    if state["status"] == "done":
        return []
    queue = []
    if state["status"] in ("waiting", "failed"):
        queue.append({"what": "Your answer", "when": "now, in Claude Code", "you": True})
    if not parts:
        return queue + [{"what": "Split the plan into parts", "when": "you approve the plan"},
                        {"what": "Coder, tester, reviewer, security", "when": "the parts are ready"}]
    conditions = {"coder": "the part starts", "tester": "the coder finishes",
                  "reviewer": "the tester finishes", "security": "the reviewer passes"}
    current = next((p for p in parts if p["status"] != "passed"), None)
    if current:
        r, steps = (current["rounds"][-1]["n"], current["rounds"][-1]["steps"]) if current["rounds"] else (1, {})
        if any(s["state"] == "changes" for s in steps.values()):
            r, steps = r + 1, {}
            conditions["coder"] = "the lead hands over the findings"
        for step in STEPS:
            if step not in steps:
                queue.append({"what": f"Part {current['n']}, round {r}: {step}", "when": conditions[step]})
        previous = current["n"]
        for part in parts:
            if part["status"] == "waiting" and part is not current:
                queue.append({"what": f"Part {part['n']}: {part['title']}", "when": f"part {previous} passes"})
                previous = part["n"]
    return queue + [{"what": "Final test run", "when": "every part passes"},
                    {"what": "Improvement report", "when": "the final tests have run"}]


def effective(state, last_activity):
    """A wait is over once Claude writes again, even if nobody told us."""
    if state["status"] == "waiting" and last_activity > state["since"] + 1:
        return {**state, "status": "working", "message": "", "question": ""}
    return state


def lead_logs(state):
    for session, started in sessions_of(state).items():
        for path in PROJECTS.glob(f"*/{session}.jsonl"):
            yield transcript(path), started


def snapshot(session):
    state = load_state(session)
    if not state:
        return None
    agents = agents_of(state)
    logs = list(lead_logs(state))
    active = [a["last"] or 0 for a in agents.values()] + [log.last_assistant or 0 for log, _ in logs]
    state = effective(state, max(active, default=0))
    if state["status"] == "failed" and any(a["start"] > state["since"] for a in agents.values()):
        state = {**state, "status": "working", "message": "", "question": ""}
    end = state["since"] if state["status"] == "done" else None
    lead = merge(usage_of((m for m in log.messages.values() if not end or (m[0] or 0) <= end + 60), at)
                 for log, at in logs)
    everything = list(agents.values())
    parts = build_parts(everything, state.get("workspace"))
    total = merge([lead] + [a["usage"] for a in everything])
    roles = {"lead": lead, **{r: merge(a["usage"] for a in everything if a["role"] == r)
                              for r in ["critic", *STEPS, "coach", "other"]}}
    events = [{"at": e["at"], "kind": e["kind"], "text": e["text"]} for e in state["log"]]
    for a in everything:
        if a["parent"]:
            continue
        events.append({"at": a["start"], "kind": "start", "text": f"{a['label']} started"})
        if not a["running"]:
            verdict = a.get("verdict")
            events.append({"at": a["last"], "kind": (verdict or "end").lower(),
                           "text": f"{a['label']} finished"})
    processes = [{
        "id": key, "label": a["label"], "role": a["role"], "part": a["part"], "round": a["round"],
        "parent": a["parent"] if a["parent"] in agents else None, "start": a["start"],
        "end": None if a["running"] else a["last"], "last": a["last"], "running": a["running"],
        "verdict": a.get("verdict"), "action": a["action"], "cost": a["usage"]["cost"], "tokens": a["usage"]["tokens"],
        "output": a["usage"]["output"], "models": sorted(a["usage"]["models"]),
        "report": report_name(state, a)} for key, a in agents.items()]
    return {
        "session": session, "title": state["title"], "repo": state["repo"], "branch": state["branch"],
        "status": state["status"], "message": state["message"], "since": state["since"],
        "question": state.get("question", ""), "answer_url": answer_url(state),
        "started": min(sessions_of(state).values()), "ended": end, "now": time.time(), "max_rounds": MAX_ROUNDS,
        "total": total, "parts": parts, "queue": build_queue(state, parts),
        "processes": sorted(processes, key=lambda p: p["start"]),
        "improvements": bool(state.get("workspace")) and (Path(state["workspace"]) / LESSONS).is_file(),
        "roles": [{"name": r, "cost": u["cost"], "tokens": u["tokens"]} for r, u in roles.items() if u["tokens"]],
        "events": sorted(events, key=lambda e: e["at"] or 0, reverse=True)[:60],
    }


def doing(action):
    """'Edit: /a/b/notes.py' -> 'Editing notes.py'"""
    tool, _, detail = action.partition(": ")
    name = re.split(r"[/\\]", detail)[-1]
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return f"Editing {name}"
    if tool == "Read":
        return f"Reading {name}"
    if tool in ("Grep", "Glob"):
        return "Searching the code"
    if tool == "Bash":
        return detail if detail[:1].isupper() else "Running a command"  # a description, not a raw command
    if tool == "Skill":
        return f"Using {detail}"
    if tool in ("Agent", "Task"):
        return f"Briefing an agent: {detail}"
    if tool in ("WebFetch", "WebSearch"):
        return "Browsing the web"
    return "Using a tool" if tool.startswith("mcp__") else tool


def person(key, role, label, state, action="", of=None):
    working = state == "working"
    return {"id": key, "role": role, "of": of, "label": label, "state": state,
            "tool": action.split(":")[0] if working else "", "doing": doing(action) if working else ""}


def squad_room(session):
    run = snapshot(session)
    top = [p for p in run["processes"] if not p["parent"]]
    busy = any(p["running"] for p in top)
    lead = {"waiting": "you", "failed": "failed", "done": "done"}.get(run["status"], "idle" if busy else "working")
    log = next((log for log, _ in lead_logs({"session": session, "started": 0})), None)
    people = [person("lead", "lead", "Lead", lead, log.action if log else "")]
    for role in ROLES:
        latest = next((p for p in reversed(top) if p["role"] == role), None)
        if latest:
            state = "working" if latest["running"] else (latest["verdict"] or "done").lower()
            people.append(person(role, role, role.capitalize(), state, latest["action"]))
        else:
            people.append(person(role, role, role.capitalize(), "idle"))
    people += [person(p["id"], "helper", p["label"], "working", p["action"], of=p["role"])
               for p in run["processes"] if p["parent"] and p["running"] and p["role"] in ROLES]
    return {"squad": True, "title": run["title"], "folder": Path(run["repo"]).name, "status": run["status"],
            "parts": [p["status"] for p in run["parts"]], "cost": run["total"]["cost"], "people": people}


def session_room(session, log, now):
    agents = agents_of({"session": session, "started": 0, "status": "working"})
    fresh = [a for a in agents.values() if now - (a["last"] or 0) < STUCK_AFTER]
    running = [a for a in fresh if a["running"]]
    busy = not log.ended and now - (log.last or 0) < STUCK_AFTER
    lead = "working" if busy else "idle" if running else "you"
    seated = running + sorted((a for a in fresh if not a["running"]), key=lambda a: a["last"], reverse=True)
    names = {id(a): key for key, a in agents.items()}
    people = [person("lead", "lead", "Claude", lead, log.action)]
    people += [person(names[id(a)], a["role"] if a["role"] in ROLES else "helper", a["label"],
                      "working" if a["running"] else "done", a["action"]) for a in seated[:7]]
    cost = merge([usage_of(log.messages.values()), *(a["usage"] for a in agents.values())])["cost"]
    folder = Path(log.folder).name
    return {"squad": False, "title": log.title or folder or "Claude Code session", "folder": folder,
            "status": "working" if busy or running else "waiting", "parts": [], "cost": cost, "people": people}


def office():
    """One room for every Claude Code session on this computer with a message in the last hour, except finished squad runs."""
    now, rooms = time.time(), []
    for path in PROJECTS.glob("*/*.jsonl"):
        files = [path, *(path.with_suffix("") / "subagents").glob("**/*.jsonl")]
        try:
            touched = max(p.stat().st_mtime for p in files)
        except OSError:
            continue
        if now - touched > OFFICE_WINDOW:
            continue
        # The app also writes to old transcripts, so only the time of the last message counts.
        active = max(transcript(p).last or 0 for p in files)
        log = transcript(path)
        if not log.messages or now - active > OFFICE_WINDOW:
            continue
        state = load_state(path.stem) if re.fullmatch(r"[\w-]+", path.stem) else None
        if not state and log.entrypoint.startswith("sdk"):
            continue  # started by a script or a plugin, not by the user
        if state and state["status"] == "done":
            if active <= state["since"] + 60:
                continue
            state = None  # used again after the run: an ordinary session
        room = squad_room(path.stem) if state else session_room(path.stem, log, now)
        rooms.append({"id": path.stem, "active": active, **room})
    order = {"failed": 0, "waiting": 1, "working": 1, "done": 2}
    return sorted(rooms, key=lambda r: (not r["squad"], order.get(r["status"], 2), -r["active"]))[:12]


def report_name(state, agent):
    if agent["parent"] or not state.get("workspace") or agent["role"] not in STEPS:
        return None
    name = f"part-{agent['part']}-r{agent['round'] or 1}-{agent['role']}.md"
    return name if (Path(state["workspace"]) / name).is_file() else None


# ---------- alerts ----------

SOUNDS = {
    "waiting": [(660, 0.0), (880, 0.18), (660, 0.5), (880, 0.68)],
    "failed": [(330, 0.0), (247, 0.24), (185, 0.48)],
    "done": [(523, 0.0), (659, 0.13), (784, 0.26), (1047, 0.39)],
}
HEADINGS = {"waiting": "The squad needs you", "failed": "The squad failed and needs you", "done": "The squad is finished"}


def sound_file(kind):
    path = HOME / f"{kind}.wav"
    if not path.exists():
        rate, notes = 44100, SOUNDS[kind]
        samples = [0.0] * int(rate * (notes[-1][1] + 0.7))
        for frequency, start in notes:
            first = int(start * rate)
            for i in range(int(rate * 0.6)):
                t = i / rate
                samples[first + i] += 0.35 * math.exp(-6 * t) * min(1, t * 200) * math.sin(2 * math.pi * frequency * t)
        with wave.open(str(path), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(rate)
            f.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, s)) * 32000)) for s in samples))
    return path


def powershell():
    """Windows itself, or the Windows side of WSL."""
    return shutil.which("powershell.exe")


# A dialog, because a macOS notification sent from a script cannot open a link.
MAC_DIALOG = """on run a
  activate
  set answer to display dialog (item 2 of a) with title (item 1 of a) buttons {"Dismiss", item 3 of a} giving up after 3600
  if button returned of answer is item 3 of a then open location (item 4 of a)
end run"""
MAC_BANNER = """on run a
  display notification (item 2 of a) with title (item 1 of a)
end run"""
# Buttons need notify-send 0.8 or newer. Older versions show the same alert without one.
LINUX_ALERT = """if notify-send --help 2>&1 | grep -q -- --action; then
  picked=$(notify-send -u "$1" --action="open=$4" "$2" "$3")
  if [ "$picked" = open ]; then xdg-open "$5"; fi
else
  notify-send -u "$1" "$2" "$3"
fi"""


def desktop_alerts(kind, title, text, sound, label, link, system=sys.platform, which=shutil.which):
    """The commands that show and play an alert on macOS and Linux."""
    if system == "darwin":
        banner = ["osascript", "-e", MAC_BANNER, title, text]
        return [banner if kind == "done" else ["osascript", "-e", MAC_DIALOG, title, text, label, link], ["afplay", sound]]
    commands = []
    if which("notify-send"):
        commands.append(["sh", "-c", LINUX_ALERT, "sh", "normal" if kind == "done" else "critical", title, text, label, link])
    player = next(filter(None, map(which, ("pw-play", "paplay", "aplay"))), None)
    return commands + ([[player, sound]] if player else [])


def spawn(command):
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def answer_url(state):
    """Opens this session in the Claude desktop app. Terminal sessions have no such link.

    shortcut: the app uses this link itself but does not document it, recheck if it stops working.
    """
    host = state.get("host") or ""
    return f"claude://code/needs-input?session={host}" if re.fullmatch(r"local_[\w-]+", host) else None


def windows_alert_script(kind, title, text, sound, url, answer=None):
    def quoted(value):  # base64, so no text can break out into PowerShell
        encoded = base64.b64encode(value.encode()).decode()
        return f"([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')))"
    scenario = "" if kind == "done" else ' scenario="reminder"'
    answer_button = f'<action content="Answer in Claude" activationType="protocol" arguments="{html.escape(answer)}"/>' if answer else ""
    toast = (f'<toast{scenario} activationType="protocol" launch="{html.escape(answer or url)}"><visual><binding template="ToastGeneric"><text>{html.escape(title)}</text>'
             f'<text>{html.escape(text)}</text></binding></visual><audio silent="true"/><actions>{answer_button}'
             f'<action content="Open dashboard" activationType="protocol" arguments="{html.escape(url)}"/>'
             f'<action content="Dismiss" activationType="system" arguments="dismiss"/></actions></toast>')
    return f"""
$ErrorActionPreference = 'Continue'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml({quoted(toast)})
$app = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show((New-Object Windows.UI.Notifications.ToastNotification $xml))
(New-Object Media.SoundPlayer {quoted(sound)}).PlaySync()
"""


def notify(kind, state, run=spawn):
    if os.environ.get("SQUAD_NO_ALERTS"):
        return None
    title = HEADINGS[kind]
    text = f"{state['title']}: {state['message']}"[:220]
    sound = str(sound_file(kind))
    url = dashboard_url(state["session"])
    if powershell():
        if shutil.which("wslpath"):
            sound = subprocess.run(["wslpath", "-w", sound], capture_output=True, text=True).stdout.strip()
        script = windows_alert_script(kind, title, text, sound, url, answer_url(state))
        return run([powershell(), "-NoProfile", "-NonInteractive", "-EncodedCommand",
                    base64.b64encode(script.encode("utf-16-le")).decode()])
    link = answer_url(state)
    for command in desktop_alerts(kind, title, text, sound, "Answer in Claude" if link else "Open dashboard", link or url):
        run(command)


def alert(state, status, message, question=""):
    set_status(state, status, message, question)
    notify(status, state)


# ---------- server ----------

def version():
    return str(SCRIPT.stat().st_mtime_ns)


def server_info():
    try:
        info = json.loads((HOME / "server.json").read_text(encoding="utf-8"))
        with urllib.request.urlopen(f"http://127.0.0.1:{info['port']}/ping", timeout=1) as reply:
            return info if json.load(reply) == {"squad": info["pid"]} else None
    except (OSError, ValueError, KeyError):
        return None


def dashboard_url(session):
    info = server_info()
    return f"http://localhost:{info['port'] if info else PORTS[0]}/?s={session}"


def ensure_server():
    info = server_info()
    if info and info["version"] == version():
        return
    if info:
        os.kill(info["pid"], 15)
    spawn([sys.executable, str(SCRIPT), "serve"])
    for _ in range(100):
        time.sleep(0.1)
        info = server_info()
        if info and info["version"] == version():
            return


PAGES = {"/": ("dashboard.html", "text/html"), "/office.js": ("office.js", "text/javascript")}


class Handler(BaseHTTPRequestHandler):
    last_request = time.time()

    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json", status=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # Rejecting other host names stops a web page from reading this through DNS rebinding.
        if (self.headers.get("Host") or "").rsplit(":", 1)[0] not in ("localhost", "127.0.0.1"):
            return self.reply({"error": "forbidden"}, status=403)
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/ping":
            return self.reply({"squad": os.getpid()})
        Handler.last_request = time.time()
        if url.path in PAGES:
            name, kind = PAGES[url.path]
            return self.reply((SCRIPT.parent / name).read_bytes(), kind)
        try:
            if url.path == "/api":
                return self.reply(self.run_data(query.get("s")))
            if url.path == "/office":
                with LOCK:
                    return self.reply({"rooms": office(), "now": time.time()})
            if url.path == "/report":
                return self.report(query)
        except ValueError:
            return self.reply({"error": "bad request"}, status=400)
        return self.reply({"error": "not found"}, status=404)

    def run_data(self, session):
        runs = all_states()
        if not session and runs:
            session = runs[0]["session"]
        with LOCK:
            data = snapshot(session) if session else None
        return {"run": data, "runs": [{"session": r["session"], "title": r["title"], "started": r["started"]}
                                      for r in runs[:30]]}

    def report(self, query):
        state = load_state(query.get("s"))
        name = query.get("f", "")
        if not state or not state.get("workspace") or not (
                name == LESSONS or re.fullmatch(r"part-\d+-r\d+-(%s)\.md" % "|".join(STEPS), name)):
            return self.reply({"error": "not found"}, status=404)
        path = Path(state["workspace"]) / name
        if not path.is_file():
            return self.reply({"error": "not found"}, status=404)
        return self.reply(path.read_bytes(), "text/plain")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # HTTPServer looks up the computer's name here, which can hang for many seconds on macOS.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


LOCK = threading.Lock()


def all_states():
    states = [load_state(p.stem) for p in HOME.glob("*.json") if p.stem != "server"]
    return sorted((s for s in states if s and "started" in s), key=lambda s: s["started"], reverse=True)


def watch_for_stuck_agents():
    warned = set()
    while True:
        time.sleep(30)
        if time.time() - Handler.last_request > IDLE_EXIT:
            os._exit(0)
        for state in all_states():
            if state["status"] != "working" or time.time() - state["started"] > 24 * 3600:
                continue
            with LOCK:
                run = snapshot(state["session"])
            running = [p for p in run["processes"] if p["running"]]
            if not running or time.time() - max(p["last"] for p in running) < STUCK_AFTER:
                continue
            key = (state["session"], running[-1]["id"])
            if key not in warned:
                warned.add(key)
                alert(state, "failed", f"{running[-1]['label']} has been silent for {STUCK_AFTER // 60} minutes")


def serve():
    HOME.mkdir(mode=0o700, exist_ok=True)
    for port in PORTS:
        try:
            server = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    else:
        sys.exit("no free port")
    (HOME / "server.json").write_text(json.dumps({"port": port, "pid": os.getpid(), "version": version()}))
    threading.Thread(target=watch_for_stuck_agents, daemon=True).start()
    server.serve_forever()


def open_browser(url):
    if os.environ.get("SQUAD_NO_BROWSER"):
        return
    if powershell():
        spawn([powershell(), "-NoProfile", "-Command", f"Start-Process '{url}'"])
    elif sys.platform == "darwin":
        spawn(["open", url])
    elif shutil.which("xdg-open"):
        spawn(["xdg-open", url])


# ---------- commands ----------

def git(*args):
    done = subprocess.run(["git", *args], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def cmd_open(session):
    root = git("rev-parse", "--show-toplevel") or os.getcwd()
    state = {"session": session, "started": time.time(), "title": Path(root).name, "repo": root,
             "branch": git("branch", "--show-current"), "workspace": None, "log": [],
             "host": os.environ.get("CLAUDE_CODE_HOST_SESSION_ID")}
    set_status(state, "working")
    # Hooks cannot see where the skill is installed, so they call it through this file.
    launcher = HOME / "squad.py"
    launcher.unlink(missing_ok=True)
    launcher.write_text(f"import runpy\nrunpy.run_path({str(SCRIPT)!r}, run_name='__main__')\n", encoding="utf-8")
    ensure_server()
    url = dashboard_url(session)
    open_browser(url)
    print(f"Dashboard: {url}")


def cmd_setup(session, workspace, title):
    state = load_state(session) or sys.exit("run 'open' first")
    folder = Path(workspace).resolve()
    if not folder.is_dir():
        sys.exit(f"no such folder: {folder}")
    state.update(workspace=str(folder), title=title, branch=git("branch", "--show-current"))
    path = folder / "sessions.json"
    try:
        sessions = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sessions = {}
    sessions.setdefault(session, state["started"])
    path.write_text(json.dumps(sessions), encoding="utf-8")
    save_state(state)


def cmd_finish(session, status, message):
    alert(load_state(session) or sys.exit("run 'open' first"), status, message)


def question_of(event):
    """What the user has to answer: (one line for the pop-up, full text for the dashboard)"""
    given = event.get("tool_input") or {}
    if event.get("tool_name") == "ExitPlanMode":
        return "Approve the plan", given.get("plan") or ""
    if event.get("tool_name") == "AskUserQuestion":
        asked = given.get("questions") or []
        text = "\n\n".join(f"### {q.get('question', '')}\n" + "\n".join(
            f"- **{o.get('label', '')}:** {o.get('description', '')}" for o in q.get("options") or []) for q in asked)
        return asked[0].get("question", "") if asked else "Answer a question", text
    if event["hook_event_name"] == "Notification":
        return event.get("message") or "Permission needed", ""
    text = (event.get("last_assistant_message") or "").strip()
    return re.sub(r"[*`#]", "", text.split("\n")[-1]).strip() or "Waiting for your answer", text


def cmd_hook():
    event = json.load(sys.stdin)
    state = load_state(event.get("session_id"))
    if not state:
        return
    name = event["hook_event_name"]
    if name == "Stop" and state["status"] in ("done", "failed") and not state.get("question"):
        state["question"] = question_of(event)[1][:20_000]
        return save_state(state)
    if state["status"] == "done":
        return
    if name == "UserPromptSubmit" or name == "PostToolUse":
        if state["status"] != "working":
            set_status(state, "working")
        return
    if name == "StopFailure":
        return alert(state, "failed", f"Claude stopped: {event.get('error') or 'API error'}")
    if name == "Stop" and (event.get("background_tasks") or state["status"] == "failed"):
        return
    latest = max((log.last_assistant or 0 for log, _ in lead_logs(state)), default=0)
    if effective(state, latest)["status"] == "waiting":
        return
    message, question = question_of(event)
    alert(state, "waiting", message[:200], question)


def main(args):
    commands = {"open": (cmd_open, 1), "setup": (cmd_setup, 3), "serve": (serve, 0), "hook": (cmd_hook, 0),
                "done": (lambda s, m: cmd_finish(s, "done", m), 2), "fail": (lambda s, m: cmd_finish(s, "failed", m), 2)}
    if not args or args[0] not in commands or len(args) - 1 != commands[args[0]][1]:
        sys.exit(__doc__)
    commands[args[0]][0](*args[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
