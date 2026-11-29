"""Supervise the real Compose stack and its healer from one management container."""

import argparse
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

from ops import common, deploy, stack

READY = Path("/tmp/sre-manager.ready")


def reconcile():
    state = common.read_state()
    if not state or state.get("phase") == "failed_initial":
        deploy.initialize("sre-lab-api:0.3.0")
    return stack.start()


def serve():
    stopping = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    READY.unlink(missing_ok=True)
    healer = None
    try:
        result = reconcile()
        if not stopping.is_set():
            healer = subprocess.Popen([sys.executable, "-m", "ops.heal", "run"])
            READY.write_text(str(healer.pid))
            print(f"Manager ready: {result['running_containers']} workload containers", flush=True)
            while not stopping.wait(1):
                if healer.poll() is not None:
                    raise RuntimeError("Healing process exited; restarting the manager")
    finally:
        READY.unlink(missing_ok=True)
        if healer is not None and healer.poll() is None:
            healer.terminate()
            healer.wait(timeout=110)
        if stopping.is_set():
            stack.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=["serve", "ready"], default="serve")
    if parser.parse_args().action == "ready":
        try:
            os.kill(int(READY.read_text()), 0)
        except (OSError, ValueError):
            return 1
        return 0
    try:
        serve()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        # Child command output may contain interpolated Compose configuration.
        print("Manager failed:", type(exc).__name__, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
