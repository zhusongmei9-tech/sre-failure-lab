"""Exercise the container control path without needing host Docker privileges."""

import json
import os
import shutil
import signal
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from ops import manager

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/manage_container.sh"


@pytest.mark.parametrize(
    ("state", "initialize"),
    [({}, True), ({"phase": "failed_initial"}, True), ({"phase": "idle", "active": "green"}, False)],
)
def test_reconcile_preserves_initialized_release(monkeypatch, state, initialize):
    calls = []
    monkeypatch.setattr(manager.common, "read_state", lambda: state)
    monkeypatch.setattr(manager.deploy, "initialize", lambda image: calls.append(("init", image)))
    monkeypatch.setattr(manager.stack, "start", lambda: calls.append(("start",)))
    manager.reconcile()
    assert calls == ([("init", "sre-lab-api:0.3.0")] if initialize else []) + [("start",)]


def test_manager_stops_healer_before_workloads_on_term(tmp_path, monkeypatch):
    events = []
    handlers = {}
    monkeypatch.setattr(manager, "READY", tmp_path / "ready")
    monkeypatch.setattr(manager.signal, "signal", lambda sig, func: handlers.update({sig: func}))

    def start():
        events.append("restore")
        return {"running_containers": 7}

    def launch(args):
        assert args[-3:] == ["-m", "ops.heal", "run"]
        events.append("healer-start")
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        child = Mock(pid=23)
        child.poll.return_value = None
        child.terminate.side_effect = lambda: events.append("healer-stop")
        child.wait.side_effect = lambda timeout: events.append("healer-exited")
        return child

    monkeypatch.setattr(manager, "reconcile", start)
    monkeypatch.setattr(manager.stack, "stop", lambda: events.append("workload-stop"))
    monkeypatch.setattr(manager.subprocess, "Popen", launch)
    manager.serve()
    assert events == ["restore", "healer-start", "healer-stop", "healer-exited", "workload-stop"]
    assert not manager.READY.exists()


@pytest.fixture
def management_client(tmp_path):
    scripts = tmp_path / "scripts"
    bin_dir = tmp_path / "bin"
    scripts.mkdir()
    bin_dir.mkdir()
    shutil.copyfile(SCRIPT, scripts / SCRIPT.name)
    tools = {
        "docker": """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["CALL_LOG"]).open("a") as out:
    print(json.dumps(args), file=out)
if "up" in args and os.environ.get("FAIL_START"):
    sys.exit(1)
if args[:2] == ["ps","-q"] and os.environ.get("ORPHAN"):
    print("owned-container")
""",
        "flock": "#!/bin/sh\nexit 0\n",
        "systemctl": '#!/bin/sh\ntest -n "$LEGACY" && test "$1" = is-enabled\n',
    }
    for name, body in tools.items():
        p = bin_dir / name
        p.write_text(body)
        p.chmod(0o755)

    def run(*args, **overrides):
        log = tmp_path / "calls"
        log.write_text("")
        env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"], CALL_LOG=str(log))
        env.update(overrides)
        process = subprocess.run(
            ["bash", str(scripts / SCRIPT.name), *args],
            cwd=tmp_path, env=env, check=False, capture_output=True, text=True,
        )
        return process, [json.loads(line) for line in log.read_text().splitlines()]

    return run


def test_unified_stop_recovers_orphans_by_project_label(management_client):
    proc, calls = management_client("stop", ORPHAN="yes")
    assert proc.returncode == 0, proc.stderr
    assert calls[0][-2:] == ["stop", "manager"]
    assert calls[1] == ["ps", "-q", "--filter", "label=com.docker.compose.project=sre-lab"]
    assert calls[2][-4:] == ["python", "-m", "ops.stack", "stop"]
    assert all("sre-lab-manager" in call for call in (calls[0], calls[2]))
    assert len(calls) == 3
    proc, calls = management_client("stop", ORPHAN="")
    assert proc.returncode == 0 and len(calls) == 2


def test_enabled_legacy_owner_and_bad_reference_cannot_mutate_stack(management_client):
    proc, calls = management_client("start", LEGACY="yes")
    assert proc.returncode != 0 and not calls
    proc, calls = management_client("deploy", "--privileged")
    assert proc.returncode != 0 and not calls


def test_failed_start_cleans_up_and_signals_the_error(management_client):
    proc, calls = management_client("start", FAIL_START="yes", ORPHAN="yes")
    assert proc.returncode != 0
    assert "up" in calls[0] and "--wait" in calls[0]
    assert calls[1][-2:] == ["stop", "manager"]
    assert calls[-1][-4:] == ["python", "-m", "ops.stack", "stop"]
