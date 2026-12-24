"""Launch SmartQ server and its three local GUI applications with one command."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from common import DEFAULT_HOST, DEFAULT_PORT, send_request

BASE_DIR = Path(__file__).resolve().parent
CLIENT_APPS = ("kiosk.py", "staff.py", "display.py")


def server_is_ready() -> bool:
    try:
        response = send_request(
            DEFAULT_HOST,
            DEFAULT_PORT,
            {"action": "GET_DISPLAY"},
        )
        return bool(response.get("ok"))
    except (OSError, TimeoutError, ConnectionError, ValueError):
        return False


def wait_for_server(server_process: subprocess.Popen[bytes], timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        return_code = server_process.poll()
        if return_code is not None:
            raise RuntimeError(
                f"SmartQ server stopped during startup (exit code {return_code}). "
                "Check whether port 5050 is already in use."
            )
        if server_is_ready():
            return
        time.sleep(0.3)
    raise TimeoutError("SmartQ server did not become ready within 15 seconds.")


def stop_process(process: subprocess.Popen[bytes] | None, *, server: bool = False) -> None:
    if process is None or process.poll() is not None:
        return

    try:
        if server:
            # server.py catches Ctrl+C and runs its cleanup block.
            process.send_signal(signal.SIGINT)
        else:
            process.terminate()
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)
    except ProcessLookupError:
        pass


def main() -> int:
    for filename in ("server.py", "common.py", *CLIENT_APPS):
        if not (BASE_DIR / filename).is_file():
            print(f"ERROR: Missing {filename} in {BASE_DIR}")
            return 1

    env = os.environ.copy()
    env.setdefault("SMARTQ_HOST", DEFAULT_HOST)

    server_process: subprocess.Popen[bytes] | None = None
    client_processes: list[subprocess.Popen[bytes]] = []
    started_server_here = False

    try:
        if server_is_ready():
            print(f"[SmartQ] Reusing server at {DEFAULT_HOST}:{DEFAULT_PORT}")
        else:
            print("[SmartQ] Starting TCP server...")
            server_process = subprocess.Popen(
                [sys.executable, "-u", str(BASE_DIR / "server.py")],
                cwd=BASE_DIR,
                env=env,
            )
            started_server_here = True
            wait_for_server(server_process)
            print("[SmartQ] Server is ready.")

        for app in CLIENT_APPS:
            print(f"[SmartQ] Starting {app}...")
            process = subprocess.Popen(
                [sys.executable, str(BASE_DIR / app)],
                cwd=BASE_DIR,
                env=env,
            )
            client_processes.append(process)
            time.sleep(0.25)

        print("\nSmartQ is running: Kiosk, Staff Dashboard and Digital Display.")
        print("Close the GUI windows, or press Ctrl+C here to stop the launcher.\n")

        while any(process.poll() is None for process in client_processes):
            if started_server_here and server_process and server_process.poll() is not None:
                raise RuntimeError("SmartQ server stopped unexpectedly.")
            time.sleep(0.5)

        return 0

    except KeyboardInterrupt:
        print("\n[SmartQ] Shutdown requested...")
        return 0
    except Exception as exc:
        print(f"\n[SmartQ] ERROR: {exc}")
        return 1
    finally:
        for process in reversed(client_processes):
            stop_process(process)
        if started_server_here:
            stop_process(server_process, server=True)
        print("[SmartQ] All launcher-managed processes have stopped.")


if __name__ == "__main__":
    raise SystemExit(main())
