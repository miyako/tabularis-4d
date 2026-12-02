#!/usr/bin/env python3
"""Start or stop the sample 4D database used by the live driver tests.

The fixture runs in headless 4D (not tool4d, which has no SQL server). It seeds
tests/fixture's tables, starts the SQL server and the Tabularis4D bridge, and
idles until stopped.

    python3 scripts/fixture.py start [--4d PATH] [--data DIR]
    python3 scripts/fixture.py stop
"""
import argparse
import glob
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "tests/fixture/Project/Fixture.4DProject"
STATE = Path(tempfile.gettempdir()) / "tabularis-4d-fixture.json"
BRIDGE = {"bridgeListen": "127.0.0.1:27812", "bridgeToken": "fixture-token-0123456789"}


def find_4d():
    candidates = sorted(glob.glob("/Applications/4D*/4D.app/Contents/MacOS/4D"), reverse=True)
    if not candidates:
        raise SystemExit("4D not found; pass --4d /path/to/4D.app/Contents/MacOS/4D")
    return candidates[0]


def wait_port(port, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def start(args):
    if STATE.exists():
        raise SystemExit(f"fixture already running ({STATE}); run stop first")
    data = Path(args.data or tempfile.mkdtemp(prefix="tabularis-4d-data-"))
    data.mkdir(parents=True, exist_ok=True)
    bridge = ROOT / "component/tabularis-4d/Resources/bin/macOS/tabularis-4d"
    if not bridge.exists():
        bridge.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["go", "build", "-o", str(bridge), "."], cwd=ROOT / "cli", check=True)
    log = open(data / "fixture.log", "w")
    proc = subprocess.Popen([args.app or find_4d(), "--headless", f"--project={PROJECT}",
                             f"--data={data / 'data.4DD'}", "--create-data", "--skip-onstartup",
                             "--startup-method=Fixture_serve", "--user-param=" + json.dumps(BRIDGE)],
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    STATE.write_text(json.dumps({"pid": proc.pid, "data": str(data)}))
    if not (wait_port(19812, 60) and wait_port(27812, 30)):
        stop(args)
        raise SystemExit(f"fixture did not start; see {data / 'fixture.log'}")
    print(json.dumps({"sql": "127.0.0.1:19812", "bridge": "http://127.0.0.1:27812",
                      "token": BRIDGE["bridgeToken"], "pid": proc.pid, "data": str(data)}))


def stop(_args):
    if not STATE.exists():
        return
    state = json.loads(STATE.read_text())
    try:
        os.kill(state["pid"], signal.SIGTERM)
        for _ in range(40):
            os.kill(state["pid"], 0)
            time.sleep(0.25)
        os.kill(state["pid"], signal.SIGKILL)
    except ProcessLookupError:
        pass
    STATE.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["start", "stop"])
    parser.add_argument("--4d", dest="app")
    parser.add_argument("--data")
    args = parser.parse_args()
    (start if args.action == "start" else stop)(args)


if __name__ == "__main__":
    sys.exit(main())
