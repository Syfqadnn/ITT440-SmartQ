"""SmartQ TCP server using forked child processes and a parent-child pipe.

Each client operation opens one TCP connection, sends one JSON line, receives
one JSON line, and disconnects. The parent accepts connections and forks a
child process to handle each request. Children write compact audit messages
through a pipe; the parent reads and prints those messages.
"""
from __future__ import annotations

import json
import os
import select
import signal
import socket
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

from common import DEFAULT_PORT, SERVICES

HOST = "0.0.0.0"
PORT = int(os.environ.get("SMARTQ_PORT", DEFAULT_PORT))
DB_PATH = Path(__file__).with_name("smartq.db")
MAX_REQUEST_BYTES = 64 * 1024
LOCAL_TZ = ZoneInfo("Asia/Kuala_Lumpur")


class QueueError(Exception):
    """An expected queue operation error that can be returned to a client."""


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize_database() -> None:
    conn = get_connection()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS queue_counters (
                service_code TEXT NOT NULL,
                queue_date TEXT NOT NULL,
                last_number INTEGER NOT NULL,
                PRIMARY KEY (service_code, queue_date)
            );

            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                service_code TEXT NOT NULL,
                ticket_number TEXT NOT NULL,
                sequence_number INTEGER NOT NULL,
                queue_date TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('WAITING', 'CALLED', 'COMPLETED', 'SKIPPED')),
                counter_name TEXT,
                created_at TEXT NOT NULL,
                called_at TEXT,
                completed_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_tickets_waiting
                ON tickets(service_code, queue_date, status, id);
            CREATE INDEX IF NOT EXISTS idx_tickets_counter
                ON tickets(counter_name, status);
            """
        )
        conn.commit()
    finally:
        conn.close()


def local_now() -> datetime:
    return datetime.now(LOCAL_TZ)


def queue_date_today() -> str:
    return local_now().date().isoformat()


def now_text() -> str:
    return local_now().isoformat(timespec="seconds")


def ticket_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "service_code": row["service_code"],
        "service_name": SERVICES.get(row["service_code"], "Unknown Service"),
        "ticket_number": row["ticket_number"],
        "status": row["status"],
        "counter_name": row["counter_name"],
        "created_at": row["created_at"],
        "called_at": row["called_at"],
    }


def validate_service(code: Any) -> str:
    if not isinstance(code, str) or code not in SERVICES:
        raise QueueError("Please select a valid service.")
    return code


def validate_counter(value: Any) -> str:
    if not isinstance(value, str) or value not in {"Counter 1", "Counter 2", "Counter 3"}:
        raise QueueError("Please select Counter 1, Counter 2 or Counter 3.")
    return value


def take_ticket(service_code: str) -> dict[str, Any]:
    service_code = validate_service(service_code)
    queue_date = queue_date_today()
    created_at = now_text()

    conn = get_connection()
    try:
        # Serialize ticket-number allocation so simultaneous clients cannot
        # receive the same sequence number for the same service and date.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT last_number FROM queue_counters WHERE service_code = ? AND queue_date = ?",
            (service_code, queue_date),
        ).fetchone()
        sequence = (row["last_number"] if row else 0) + 1
        if row:
            conn.execute(
                "UPDATE queue_counters SET last_number = ? WHERE service_code = ? AND queue_date = ?",
                (sequence, service_code, queue_date),
            )
        else:
            conn.execute(
                "INSERT INTO queue_counters(service_code, queue_date, last_number) VALUES (?, ?, ?)",
                (service_code, queue_date, sequence),
            )

        ticket_number = f"{service_code}{sequence:03d}"
        cur = conn.execute(
            """INSERT INTO tickets
               (service_code, ticket_number, sequence_number, queue_date, status, created_at)
               VALUES (?, ?, ?, ?, 'WAITING', ?)""",
            (service_code, ticket_number, sequence, queue_date, created_at),
        )
        ticket_id = cur.lastrowid
        conn.commit()
        waiting_count = conn.execute(
            "SELECT COUNT(*) AS total FROM tickets WHERE service_code = ? AND queue_date = ? AND status = 'WAITING'",
            (service_code, queue_date),
        ).fetchone()["total"]
        return {
            "ticket": {
                "id": ticket_id,
                "service_code": service_code,
                "service_name": SERVICES[service_code],
                "ticket_number": ticket_number,
                "status": "WAITING",
                "created_at": created_at,
            },
            "waiting_count": waiting_count,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_current_for_counter(conn: sqlite3.Connection, counter_name: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM tickets WHERE counter_name = ? AND status = 'CALLED' ORDER BY called_at DESC LIMIT 1",
        (counter_name,),
    ).fetchone()


def get_queue(service_code: str, counter_name: str) -> dict[str, Any]:
    service_code = validate_service(service_code)
    counter_name = validate_counter(counter_name)
    queue_date = queue_date_today()
    conn = get_connection()
    try:
        waiting = conn.execute(
            """SELECT * FROM tickets
               WHERE service_code = ? AND queue_date = ? AND status = 'WAITING'
               ORDER BY id ASC LIMIT 100""",
            (service_code, queue_date),
        ).fetchall()
        current = get_current_for_counter(conn, counter_name)
        count = conn.execute(
            "SELECT COUNT(*) AS total FROM tickets WHERE service_code = ? AND queue_date = ? AND status = 'WAITING'",
            (service_code, queue_date),
        ).fetchone()["total"]
        return {
            "service_code": service_code,
            "service_name": SERVICES[service_code],
            "counter_name": counter_name,
            "waiting_count": count,
            "waiting": [ticket_to_dict(row) for row in waiting],
            "current": ticket_to_dict(current),
        }
    finally:
        conn.close()


def call_next(service_code: str, counter_name: str) -> dict[str, Any]:
    service_code = validate_service(service_code)
    counter_name = validate_counter(counter_name)
    queue_date = queue_date_today()
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        current = get_current_for_counter(conn, counter_name)
        if current:
            raise QueueError(
                f"{counter_name} is still serving {current['ticket_number']}. Complete or skip it first."
            )
        next_row = conn.execute(
            """SELECT * FROM tickets
               WHERE service_code = ? AND queue_date = ? AND status = 'WAITING'
               ORDER BY id ASC LIMIT 1""",
            (service_code, queue_date),
        ).fetchone()
        if not next_row:
            raise QueueError("There are no waiting customers for this service.")
        called_at = now_text()
        conn.execute(
            "UPDATE tickets SET status = 'CALLED', counter_name = ?, called_at = ? WHERE id = ?",
            (counter_name, called_at, next_row["id"]),
        )
        updated = conn.execute("SELECT * FROM tickets WHERE id = ?", (next_row["id"],)).fetchone()
        conn.commit()
        return {"ticket": ticket_to_dict(updated)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def finish_current(counter_name: str, new_status: str) -> dict[str, Any]:
    counter_name = validate_counter(counter_name)
    if new_status not in {"COMPLETED", "SKIPPED"}:
        raise ValueError("Invalid completion status")
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        current = get_current_for_counter(conn, counter_name)
        if not current:
            raise QueueError(f"{counter_name} does not have a customer being served.")
        finished_at = now_text()
        conn.execute(
            "UPDATE tickets SET status = ?, completed_at = ?, counter_name = NULL WHERE id = ?",
            (new_status, finished_at, current["id"]),
        )
        conn.commit()
        result = ticket_to_dict(current)
        result["status"] = new_status
        return {"ticket": result}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def recall_current(counter_name: str) -> dict[str, Any]:
    counter_name = validate_counter(counter_name)
    conn = get_connection()
    try:
        current = get_current_for_counter(conn, counter_name)
        if not current:
            raise QueueError(f"{counter_name} does not have a customer to recall.")
        return {"ticket": ticket_to_dict(current)}
    finally:
        conn.close()


def get_display() -> dict[str, Any]:
    queue_date = queue_date_today()
    conn = get_connection()
    try:
        serving_rows = conn.execute(
            """SELECT * FROM tickets
               WHERE queue_date = ? AND status = 'CALLED'
               ORDER BY called_at DESC""",
            (queue_date,),
        ).fetchall()
        serving = [ticket_to_dict(row) for row in serving_rows]
        services: list[dict[str, Any]] = []
        for code, name in SERVICES.items():
            waiting_rows = conn.execute(
                """SELECT ticket_number FROM tickets
                   WHERE service_code = ? AND queue_date = ? AND status = 'WAITING'
                   ORDER BY id ASC LIMIT 3""",
                (code, queue_date),
            ).fetchall()
            waiting_count = conn.execute(
                """SELECT COUNT(*) AS total FROM tickets
                   WHERE service_code = ? AND queue_date = ? AND status = 'WAITING'""",
                (code, queue_date),
            ).fetchone()["total"]
            services.append({
                "service_code": code,
                "service_name": name,
                "waiting_count": waiting_count,
                "up_next": [row["ticket_number"] for row in waiting_rows],
            })
        return {"serving": serving, "services": services, "updated_at": now_text()}
    finally:
        conn.close()


def handle_request(payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
    action = payload.get("action")
    if action == "TAKE_TICKET":
        result = take_ticket(payload.get("service_code"))
        return {"ok": True, **result}, f"Ticket {result['ticket']['ticket_number']} created"
    if action == "GET_QUEUE":
        result = get_queue(payload.get("service_code"), payload.get("counter_name"))
        return {"ok": True, **result}, f"Queue viewed: {result['service_code']}"
    if action == "CALL_NEXT":
        result = call_next(payload.get("service_code"), payload.get("counter_name"))
        return {"ok": True, **result}, f"{result['ticket']['ticket_number']} called at {result['ticket']['counter_name']}"
    if action == "RECALL":
        result = recall_current(payload.get("counter_name"))
        return {"ok": True, **result}, f"{result['ticket']['ticket_number']} recalled"
    if action == "COMPLETE":
        result = finish_current(payload.get("counter_name"), "COMPLETED")
        return {"ok": True, **result}, f"{result['ticket']['ticket_number']} completed"
    if action == "SKIP":
        result = finish_current(payload.get("counter_name"), "SKIPPED")
        return {"ok": True, **result}, f"{result['ticket']['ticket_number']} skipped"
    if action == "GET_DISPLAY":
        result = get_display()
        return {"ok": True, **result}, "Display board refreshed"
    raise QueueError("Unknown action requested.")


def read_one_request(client: socket.socket) -> dict[str, Any]:
    data = bytearray()
    while b"\n" not in data:
        chunk = client.recv(4096)
        if not chunk:
            raise QueueError("Client disconnected before sending a complete request.")
        data.extend(chunk)
        if len(data) > MAX_REQUEST_BYTES:
            raise QueueError("Request is too large.")
    line = bytes(data).split(b"\n", 1)[0]
    try:
        payload = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise QueueError("Request must be valid UTF-8 JSON.") from exc
    if not isinstance(payload, dict):
        raise QueueError("Request must be a JSON object.")
    return payload


def write_pipe_message(pipe_fd: int, message: str) -> None:
    # One compact write (well below PIPE_BUF) keeps each process message atomic.
    safe_message = message.replace("\n", " ")[:300]
    encoded = (json.dumps({"pid": os.getpid(), "message": safe_message}) + "\n").encode("utf-8")
    try:
        os.write(pipe_fd, encoded)
    except OSError:
        pass


def handle_client(client: socket.socket, pipe_write_fd: int) -> None:
    client.settimeout(10)
    try:
        payload = read_one_request(client)
        response, audit = handle_request(payload)
    except QueueError as exc:
        response = {"ok": False, "error": str(exc)}
        audit = f"Request rejected: {exc}"
    except (sqlite3.Error, OSError) as exc:
        response = {"ok": False, "error": "Server/database error. Check the server terminal."}
        audit = f"Internal error: {type(exc).__name__}: {exc}"
    except Exception as exc:  # keep a bad request from crashing the server
        response = {"ok": False, "error": "Unexpected server error."}
        audit = f"Unexpected error: {type(exc).__name__}: {exc}"

    try:
        client.sendall(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")
    except OSError:
        pass
    write_pipe_message(pipe_write_fd, audit)


def reap_children() -> None:
    while True:
        try:
            pid, _status = os.waitpid(-1, os.WNOHANG)
            if pid == 0:
                break
        except ChildProcessError:
            break
        except InterruptedError:
            continue


def run_server() -> None:
    if not hasattr(os, "fork"):
        print("ERROR: SmartQ uses os.fork(); run this server inside Ubuntu/WSL, not native Windows.")
        raise SystemExit(1)

    initialize_database()
    pipe_read_fd, pipe_write_fd = os.pipe()
    pipe_buffer = bytearray()

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((HOST, PORT))
    server.listen(50)
    server.setblocking(False)

    print("=" * 58)
    print("SmartQ TCP Server")
    print(f"Listening on {HOST}:{PORT}")
    print(f"Database: {DB_PATH}")
    print("Waiting for Kiosk, Staff and Display clients... (Ctrl+C to stop)")
    print("=" * 58)

    try:
        while True:
            readable, _, _ = select.select([server, pipe_read_fd], [], [], 0.5)
            if pipe_read_fd in readable:
                try:
                    chunk = os.read(pipe_read_fd, 4096)
                    if chunk:
                        pipe_buffer.extend(chunk)
                        while b"\n" in pipe_buffer:
                            line, _, rest = pipe_buffer.partition(b"\n")
                            pipe_buffer = bytearray(rest)
                            try:
                                event = json.loads(line.decode("utf-8"))
                                print(f"[PIPE] child={event.get('pid')} | {event.get('message')}")
                            except (json.JSONDecodeError, UnicodeDecodeError):
                                print("[PIPE] Received an unreadable child-process message")
                except BlockingIOError:
                    pass

            if server in readable:
                try:
                    client, address = server.accept()
                except BlockingIOError:
                    client = None
                if client is not None:
                    try:
                        pid = os.fork()
                    except OSError as exc:
                        client.sendall(json.dumps({"ok": False, "error": "Server could not create a worker process."}).encode() + b"\n")
                        client.close()
                        print(f"[SERVER] fork failed: {exc}")
                    else:
                        if pid == 0:
                            # Child: close descriptors used only by the parent.
                            server.close()
                            os.close(pipe_read_fd)
                            try:
                                handle_client(client, pipe_write_fd)
                            finally:
                                client.close()
                                os.close(pipe_write_fd)
                            os._exit(0)
                        else:
                            client.close()
                            print(f"[SERVER] Accepted {address[0]}:{address[1]} -> child PID {pid}")
            reap_children()
    except KeyboardInterrupt:
        print("\n[SERVER] Shutting down...")
    finally:
        server.close()
        os.close(pipe_read_fd)
        os.close(pipe_write_fd)
        reap_children()


if __name__ == "__main__":
    run_server()
