"""Start the dashboard: python scripts/run_dashboard.py   (Ctrl+C stops everything)

Starts the Alpaca service and the web page, both reachable only from this
computer. Refuses to start, and says why, if the mode gate says no.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from alpaca_investor.config import StartupRefused, resolve_startup_config  # noqa: E402


def in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    try:
        resolve_startup_config(os.environ)
    except StartupRefused as exc:
        print("The dashboard will not start. The mode gate refused: " + ", ".join(exc.reasons))
        return 1
    node = shutil.which("node")
    vite = ROOT / "web" / "node_modules" / "vite" / "bin" / "vite.js"
    if not node or not vite.is_file():
        print("The web page isn't installed. Install Node.js, then run: cd web && npm install")
        return 1
    if not (ROOT / ".env").is_file():
        print("There is no .env file with your paper keys. See README.md.")
        return 1

    busy = [str(p) for p in (8765, 5173) if in_use(p)]
    if busy:
        print(f"Already in use: port {' and '.join(busy)}. The dashboard may already be running. "
              "Try http://127.0.0.1:5173")
        return 1

    # Keys come only from .env, read by the Alpaca service. Nothing inherits them.
    clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("ALPACA_")}
    service_env = {**clean, "PYTHONPATH": str(ROOT / "src")}
    if "ALPACA_BASE_URL" in os.environ:  # the service runs the mode gate again itself
        service_env["ALPACA_BASE_URL"] = os.environ["ALPACA_BASE_URL"]
    runtime = ROOT / "runtime"
    runtime.mkdir(exist_ok=True)
    procs = {
        "Alpaca service": subprocess.Popen(
            [sys.executable, "-m", "alpaca_investor.dashboard.broker_service",
             "--env-file", str(ROOT / ".env"), "--runtime-dir", str(runtime)],
            cwd=ROOT, env=service_env),
        "Web page": subprocess.Popen([node, str(vite)], cwd=ROOT / "web", env=clean),
    }
    try:
        while True:
            for name, p in procs.items():
                if p.poll() is not None:
                    print(f"{name} stopped (exit {p.returncode}). Stopping the rest.", flush=True)
                    return 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.terminate()


if __name__ == "__main__":
    sys.exit(main())
