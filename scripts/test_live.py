"""Runs the real commands on this computer: server, hook, sounds and the alert scripts. No pop-ups are shown."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import squad

SESSION = "99999999-live"
home = Path(tempfile.mkdtemp())
env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "SQUAD_NO_BROWSER": "1", "SQUAD_NO_ALERTS": "1"}


def run(*args, **options):
    done = subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=60, **options)
    assert done.returncode == 0, done.stderr
    return done.stdout


def get(path):
    with urllib.request.urlopen(url.split("/?")[0] + path, timeout=10) as reply:
        return reply.read()


url = run(str(HERE / "squad.py"), "open", SESSION).split("Dashboard: ")[1].strip()
state_folder = home / ".ron-team-squad"
server = json.loads((state_folder / "server.json").read_text())
try:
    assert b"<title>Squad</title>" in get("/")
    assert b"SquadOffice" in get("/office.js")
    assert json.loads(get("/office"))["rooms"] == []
    assert json.loads(get(f"/api?s={SESSION}"))["run"]["status"] == "working"

    # The hook runs through the launcher, the way Claude Code calls it.
    event = {"session_id": SESSION, "hook_event_name": "Stop", "background_tasks": [], "last_assistant_message": "Shall I go on?"}
    run(str(state_folder / "squad.py"), "hook", input=json.dumps(event))
    state = json.loads(get(f"/api?s={SESSION}"))["run"]
    assert (state["status"], state["message"]) == ("waiting", "Shall I go on?"), state

    workspace = home / "work"
    workspace.mkdir()
    run(str(HERE / "squad.py"), "setup", SESSION, str(workspace), "Live test")
    run(str(HERE / "squad.py"), "done", SESSION, "ok")
    assert json.loads(get(f"/api?s={SESSION}"))["run"]["status"] == "done"

    squad.HOME = state_folder
    for kind in squad.SOUNDS:
        assert squad.sound_file(kind).stat().st_size > 10_000
    if sys.platform == "darwin":
        for script in (squad.MAC_DIALOG, squad.MAC_BANNER):
            subprocess.run(["osacompile", "-o", str(home / "alert.scpt"), "-e", script], check=True)
        subprocess.run(["afplay", "-t", "0.1", str(squad.sound_file("done"))], check=False)
    elif shutil.which("sh"):
        subprocess.run(["sh", "-n", "-c", squad.LINUX_ALERT], check=True)
finally:
    os.kill(server["pid"], 15)
    time.sleep(0.5)
    shutil.rmtree(home, ignore_errors=True)
print("live checks passed on", sys.platform)
