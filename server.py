"""MyDrive-Q: Single-file Server (TCP :6050 fork/pipe + UDP :6051 push + Web :8080)."""
from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import hmac
import json
import multiprocessing
import os
import queue
import secrets
import select
import socket
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse
import urllib.request

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("MDQ_DB_PATH", str(BASE_DIR / "mydriveq.db")))
KIOSK_HTML = BASE_DIR / "kiosk.html"
STAFF_HTML = BASE_DIR / "staff.html"
DISPLAY_HTML = BASE_DIR / "display.html"
MONITOR_HTML = BASE_DIR / "monitor.html"

TCP_PORT = int(os.environ.get("MDQ_TCP_PORT", 6050))
UDP_PORT = int(os.environ.get("MDQ_UDP_PORT", 6051))
WEB_PORT = int(os.environ.get("MDQ_WEB_PORT", 8080))
HAS_FORK = hasattr(os, "fork")
MY_TZ = timezone(timedelta(hours=8))
START_TIME = time.time()
PARENT_PID = os.getpid()

CATEGORIES = {
    "L": {"name": "Lesen Memandu", "avg_min": 4},
    "R": {"name": "Cukai Jalan (Roadtax)", "avg_min": 5},
    "S": {"name": "Saman & Kompaun", "avg_min": 3},
    "P": {"name": "Pendaftaran & Pertanyaan", "avg_min": 6},
}

COUNTERS = ["Kaunter 1", "Kaunter 2", "Kaunter 3", "Kaunter 4"]
DEFAULT_STAFF = [
    ("staff1", "Aiman Hakim", "Kaunter 1", "mydrive123"),
    ("staff2", "Nurul Izzah", "Kaunter 2", "mydrive123"),
    ("staff3", "Faris Danial", "Kaunter 3", "mydrive123"),
    ("staff4", "Siti Aisyah", "Kaunter 4", "mydrive123"),
    ("admin", "Penyelia MyDrive-Q", "Kaunter 1", "admin123"),
]


def hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt_hex, expected_hex = stored.split("$", 1)
    candidate = hash_password(password, salt_hex).split("$", 1)[1]
    return hmac.compare_digest(candidate, expected_hex)


def now_str() -> str:
    return datetime.now(MY_TZ).strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    return datetime.now(MY_TZ).date().isoformat()


def elapsed_seconds_since(ts_str: str) -> int:
    raw = str(ts_str or "").strip()
    if not raw:
        return 0
    try:
        dt = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=MY_TZ)
        return max(0, int((datetime.now(MY_TZ) - dt).total_seconds()))
    except ValueError:
        return 0


def mask_ic(raw: str) -> str:
    digits = "".join(c for c in raw if c.isalnum())
    if not digits:
        return ""
    return f"******-**-{digits[-4:]}" if len(digits) > 4 else f"****{digits}"


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=25)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 25000")
    return conn


def init_db() -> None:
    conn = get_db()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS daily_counters (
                category_code TEXT NOT NULL,
                queue_date TEXT NOT NULL,
                last_seq INTEGER NOT NULL,
                PRIMARY KEY (category_code, queue_date)
            );
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_no TEXT NOT NULL,
                category_code TEXT NOT NULL,
                category_name TEXT NOT NULL,
                priority TEXT NOT NULL DEFAULT 'NORMAL',
                ic_masked TEXT DEFAULT '',
                plate_no TEXT DEFAULT '',
                queue_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'WAITING',
                created_at TEXT NOT NULL,
                counter_no TEXT DEFAULT '',
                served_by TEXT DEFAULT '',
                called_at TEXT DEFAULT '',
                last_called_at TEXT DEFAULT '',
                completed_at TEXT DEFAULT '',
                recall_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS staff_users (
                username TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                default_counter TEXT NOT NULL,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS staff_sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                full_name TEXT NOT NULL,
                counter_no TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        # Safe migration for existing databases created in Step 1
        existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tickets)").fetchall()}
        migrations = [
            ("counter_no", "TEXT DEFAULT ''"),
            ("served_by", "TEXT DEFAULT ''"),
            ("called_at", "TEXT DEFAULT ''"),
            ("last_called_at", "TEXT DEFAULT ''"),
            ("completed_at", "TEXT DEFAULT ''"),
            ("recall_count", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE tickets ADD COLUMN {col_name} {col_def}")

        for uname, fname, ctr, raw_pw in DEFAULT_STAFF:
            exists = conn.execute("SELECT 1 FROM staff_users WHERE username = ?", (uname,)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO staff_users (username, full_name, default_counter, password_hash) VALUES (?, ?, ?, ?)",
                    (uname, fname, ctr, hash_password(raw_pw)),
                )
        conn.commit()
    finally:
        conn.close()


def take_ticket(code: str, priority: str = "NORMAL", ic_raw: str = "", plate: str = "") -> dict[str, Any]:
    code = str(code or "").strip().upper()
    if code not in CATEGORIES:
        raise ValueError("Sila pilih kategori urusan yang sah (L, R, S, P).")

    prio = "PRIORITY" if str(priority).strip().upper() == "PRIORITY" else "NORMAL"
    ic_clean = mask_ic(str(ic_raw or "").strip())
    plate_clean = str(plate or "").strip().upper()[:15]
    qdate, created = today_str(), now_str()
    cat = CATEGORIES[code]

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT last_seq FROM daily_counters WHERE category_code = ? AND queue_date = ?",
            (code, qdate),
        ).fetchone()
        seq = (row["last_seq"] if row else 0) + 1
        if row:
            conn.execute(
                "UPDATE daily_counters SET last_seq = ? WHERE category_code = ? AND queue_date = ?",
                (seq, code, qdate),
            )
        else:
            conn.execute(
                "INSERT INTO daily_counters (category_code, queue_date, last_seq) VALUES (?, ?, ?)",
                (code, qdate, seq),
            )

        ticket_no = f"{code}{seq:03d}"
        conn.execute(
            """INSERT INTO tickets (ticket_no, category_code, category_name, priority, ic_masked, plate_no, queue_date, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'WAITING', ?)""",
            (ticket_no, code, cat["name"], prio, ic_clean, plate_clean, qdate, created),
        )
        conn.commit()

        waiting = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE category_code = ? AND queue_date = ? AND status = 'WAITING'",
            (code, qdate),
        ).fetchone()["c"]
        serving_row = conn.execute(
            """SELECT ticket_no FROM tickets
               WHERE category_code = ? AND queue_date = ? AND status IN ('CALLED', 'COMPLETED')
               ORDER BY CASE WHEN status = 'CALLED' THEN 0 ELSE 1 END, id DESC LIMIT 1""",
            (code, qdate),
        ).fetchone()
        current_serving = serving_row["ticket_no"] if serving_row else None
        return {
            "ok": True,
            "ticket": {
                "ticket_no": ticket_no,
                "category_code": code,
                "category_name": cat["name"],
                "priority": prio,
                "ic_masked": ic_clean,
                "plate_no": plate_clean,
                "created_at": created,
            },
            "current_serving": current_serving,
            "ahead": max(0, waiting - 1),
            "est_minutes": max(1, waiting * cat["avg_min"]),
            "worker_pid": os.getpid(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def kiosk_summary() -> dict[str, Any]:
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT category_code, COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'WAITING' GROUP BY category_code",
            (today_str(),),
        ).fetchall()
        counts = {r["category_code"]: r["c"] for r in rows}
        return {"ok": True, "counts": {code: counts.get(code, 0) for code in CATEGORIES}}
    finally:
        conn.close()


def _normalize_counter(raw: str, fallback: str = "Kaunter 1") -> str:
    val = str(raw or "").strip()
    return val if val in COUNTERS else fallback


def _get_session(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    tok = str(token or "").strip()
    if not tok:
        return None
    return conn.execute(
        "SELECT token, username, full_name, counter_no, created_at FROM staff_sessions WHERE token = ?",
        (tok,),
    ).fetchone()


def counter_occupancy() -> dict[str, Any]:
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT counter_no, username, full_name FROM staff_sessions ORDER BY created_at DESC"
        ).fetchall()
        occ: dict[str, dict[str, str] | None] = {c: None for c in COUNTERS}
        for r in rows:
            if r["counter_no"] in occ and occ[r["counter_no"]] is None:
                occ[r["counter_no"]] = {"username": r["username"], "full_name": r["full_name"]}
        return {"ok": True, "counters": occ}
    finally:
        conn.close()


def staff_login(username: str, password: str, counter_no: str = "") -> dict[str, Any]:
    uname = str(username or "").strip().lower()
    pw = str(password or "")
    if not uname or not pw:
        return {"ok": False, "auth_error": True, "error": "Sila masukkan ID kakitangan dan kata laluan."}

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        user = conn.execute(
            "SELECT username, full_name, default_counter, password_hash FROM staff_users WHERE username = ?",
            (uname,),
        ).fetchone()
        if not user or not verify_password(pw, user["password_hash"]):
            conn.rollback()
            return {"ok": False, "auth_error": True, "error": "ID kakitangan atau kata laluan tidak sah."}

        ctr = _normalize_counter(counter_no, user["default_counter"])
        holder = conn.execute(
            "SELECT username, full_name FROM staff_sessions WHERE counter_no = ? AND username != ? LIMIT 1",
            (ctr, user["username"]),
        ).fetchone()
        if holder:
            conn.rollback()
            return {
                "ok": False,
                "conflict": True,
                "error": f"{ctr} sedang digunakan oleh {holder['full_name']} (@{holder['username']}). Sila pilih kaunter lain.",
            }

        # Replace any previous session held by this same staff so one staff only occupies one counter
        conn.execute("DELETE FROM staff_sessions WHERE username = ?", (user["username"],))
        token = secrets.token_hex(32)
        conn.execute(
            "INSERT INTO staff_sessions (token, username, full_name, counter_no, created_at) VALUES (?, ?, ?, ?, ?)",
            (token, user["username"], user["full_name"], ctr, now_str()),
        )
        conn.commit()
        return {
            "ok": True,
            "token": token,
            "user": {"username": user["username"], "full_name": user["full_name"], "counter_no": ctr},
            "worker_pid": os.getpid(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def monitor_login(username: str, password: str) -> dict[str, Any]:
    uname = str(username or "").strip().lower()
    pw = str(password or "")
    if not uname or not pw:
        return {"ok": False, "auth_error": True, "error": "Sila masukkan ID kakitangan dan kata laluan."}
    conn = get_db()
    try:
        user = conn.execute(
            "SELECT username, full_name, password_hash FROM staff_users WHERE username = ?",
            (uname,),
        ).fetchone()
        if not user or not verify_password(pw, user["password_hash"]):
            return {"ok": False, "auth_error": True, "error": "ID kakitangan atau kata laluan tidak sah."}
        token = secrets.token_hex(32)
        # Empty counter_no so monitor viewing never occupies Counter 1-4
        conn.execute(
            "INSERT INTO staff_sessions (token, username, full_name, counter_no, created_at) VALUES (?, ?, ?, '', ?)",
            (token, user["username"], user["full_name"], now_str()),
        )
        conn.commit()
        return {
            "ok": True,
            "token": token,
            "user": {"username": user["username"], "full_name": user["full_name"], "counter_no": ""},
            "worker_pid": os.getpid(),
        }
    finally:
        conn.close()


def staff_logout(token: str) -> dict[str, Any]:
    tok = str(token or "").strip()
    if tok:
        conn = get_db()
        try:
            conn.execute("DELETE FROM staff_sessions WHERE token = ?", (tok,))
            conn.commit()
        finally:
            conn.close()
    return {"ok": True}


def staff_state(token: str, counter_no: str = "", category_filter: str = "ALL") -> dict[str, Any]:
    conn = get_db()
    try:
        sess = _get_session(conn, token)
        if not sess or sess["counter_no"] not in COUNTERS:
            return {"ok": False, "auth_error": True, "error": "Sesi tamat. Sila log masuk semula."}

        ctr = sess["counter_no"]

        cat_filter = str(category_filter or "ALL").strip().upper()
        if cat_filter not in CATEGORIES:
            cat_filter = "ALL"

        qdate = today_str()
        active_row = conn.execute(
            """SELECT id, ticket_no, category_code, category_name, created_at, called_at, counter_no, served_by, recall_count
               FROM tickets
               WHERE queue_date = ? AND status = 'CALLED' AND counter_no = ?
               ORDER BY id DESC LIMIT 1""",
            (qdate, ctr),
        ).fetchone()

        if cat_filter == "ALL":
            wait_rows = conn.execute(
                """SELECT id, ticket_no, category_code, category_name, created_at
                   FROM tickets
                   WHERE queue_date = ? AND status = 'WAITING'
                   ORDER BY id ASC LIMIT 40""",
                (qdate,),
            ).fetchall()
        else:
            wait_rows = conn.execute(
                """SELECT id, ticket_no, category_code, category_name, created_at
                   FROM tickets
                   WHERE queue_date = ? AND status = 'WAITING' AND category_code = ?
                   ORDER BY id ASC LIMIT 40""",
                (qdate, cat_filter),
            ).fetchall()

        count_rows = conn.execute(
            "SELECT category_code, COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'WAITING' GROUP BY category_code",
            (qdate,),
        ).fetchall()
        counts_map = {r["category_code"]: r["c"] for r in count_rows}
        counts = {code: counts_map.get(code, 0) for code in CATEGORIES}

        served_total = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'COMPLETED'",
            (qdate,),
        ).fetchone()["c"]
        served_counter = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'COMPLETED' AND counter_no = ?",
            (qdate, ctr),
        ).fetchone()["c"]

        all_called_rows = conn.execute(
            """SELECT counter_no, ticket_no, category_code, category_name, called_at, recall_count
               FROM tickets
               WHERE queue_date = ? AND status = 'CALLED'
               ORDER BY id DESC""",
            (qdate,),
        ).fetchall()
        counter_map: dict[str, dict[str, Any] | None] = {c: None for c in COUNTERS}
        for r in all_called_rows:
            if r["counter_no"] in counter_map and counter_map[r["counter_no"]] is None:
                item = dict(r)
                item["elapsed_sec"] = elapsed_seconds_since(item.get("called_at", ""))
                counter_map[r["counter_no"]] = item

        active_dict = dict(active_row) if active_row else None
        if active_dict is not None:
            active_dict["elapsed_sec"] = elapsed_seconds_since(active_dict.get("called_at", ""))

        return {
            "ok": True,
            "user": {"username": sess["username"], "full_name": sess["full_name"], "counter_no": ctr},
            "active_ticket": active_dict,
            "waiting_list": [dict(r) for r in wait_rows],
            "counts": counts,
            "total_waiting": sum(counts.values()),
            "served_today": served_total,
            "served_by_counter": served_counter,
            "counters_status": counter_map,
            "worker_pid": os.getpid(),
        }
    finally:
        conn.close()


def staff_call_next(token: str, counter_no: str = "", category_filter: str = "ALL") -> dict[str, Any]:
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        sess = _get_session(conn, token)
        if not sess or sess["counter_no"] not in COUNTERS:
            conn.rollback()
            return {"ok": False, "auth_error": True, "error": "Sesi tamat. Sila log masuk semula."}

        ctr = sess["counter_no"]
        qdate = today_str()
        existing = conn.execute(
            "SELECT ticket_no FROM tickets WHERE queue_date = ? AND status = 'CALLED' AND counter_no = ? LIMIT 1",
            (qdate, ctr),
        ).fetchone()
        if existing:
            conn.rollback()
            return {
                "ok": False,
                "error": f"Kaunter ini sedang melayan {existing['ticket_no']}. Sila tekan Selesai dahulu.",
            }

        cat_filter = str(category_filter or "ALL").strip().upper()
        if cat_filter in CATEGORIES:
            nxt = conn.execute(
                """SELECT id, ticket_no, category_code, category_name, created_at
                   FROM tickets
                   WHERE queue_date = ? AND status = 'WAITING' AND category_code = ?
                   ORDER BY id ASC LIMIT 1""",
                (qdate, cat_filter),
            ).fetchone()
        else:
            nxt = conn.execute(
                """SELECT id, ticket_no, category_code, category_name, created_at
                   FROM tickets
                   WHERE queue_date = ? AND status = 'WAITING'
                   ORDER BY id ASC LIMIT 1""",
                (qdate,),
            ).fetchone()

        if not nxt:
            conn.rollback()
            return {"ok": False, "error": "Tiada nombor giliran yang sedang menunggu buat masa ini."}

        called_at = now_str()
        conn.execute(
            """UPDATE tickets
               SET status = 'CALLED', counter_no = ?, served_by = ?, called_at = ?, last_called_at = ?, recall_count = 0
               WHERE id = ? AND status = 'WAITING'""",
            (ctr, sess["username"], called_at, called_at, nxt["id"]),
        )
        conn.commit()
        return {
            "ok": True,
            "ticket": {
                "id": nxt["id"],
                "ticket_no": nxt["ticket_no"],
                "category_code": nxt["category_code"],
                "category_name": nxt["category_name"],
                "counter_no": ctr,
                "called_at": called_at,
                "recall_count": 0,
            },
            "worker_pid": os.getpid(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def staff_recall(token: str, counter_no: str = "") -> dict[str, Any]:
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        sess = _get_session(conn, token)
        if not sess or sess["counter_no"] not in COUNTERS:
            conn.rollback()
            return {"ok": False, "auth_error": True, "error": "Sesi tamat. Sila log masuk semula."}

        ctr = sess["counter_no"]
        qdate = today_str()
        active = conn.execute(
            """SELECT id, ticket_no, category_code, category_name, called_at, recall_count
               FROM tickets
               WHERE queue_date = ? AND status = 'CALLED' AND counter_no = ?
               ORDER BY id DESC LIMIT 1""",
            (qdate, ctr),
        ).fetchone()
        if not active:
            conn.rollback()
            return {"ok": False, "error": "Tiada nombor aktif di kaunter ini untuk dipanggil semula."}

        new_count = int(active["recall_count"] or 0) + 1
        recalled_at = now_str()
        # Reset called_at on recall too because customer hasn't arrived yet
        conn.execute(
            "UPDATE tickets SET recall_count = ?, called_at = ?, last_called_at = ? WHERE id = ?",
            (new_count, recalled_at, recalled_at, active["id"]),
        )
        conn.commit()
        return {
            "ok": True,
            "ticket": {
                "ticket_no": active["ticket_no"],
                "category_code": active["category_code"],
                "category_name": active["category_name"],
                "counter_no": ctr,
                "called_at": recalled_at,
                "last_called_at": recalled_at,
                "recall_count": new_count,
            },
            "worker_pid": os.getpid(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def staff_complete(token: str, counter_no: str = "") -> dict[str, Any]:
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        sess = _get_session(conn, token)
        if not sess or sess["counter_no"] not in COUNTERS:
            conn.rollback()
            return {"ok": False, "auth_error": True, "error": "Sesi tamat. Sila log masuk semula."}

        ctr = sess["counter_no"]
        qdate = today_str()
        active = conn.execute(
            """SELECT id, ticket_no, category_code, category_name
               FROM tickets
               WHERE queue_date = ? AND status = 'CALLED' AND counter_no = ?
               ORDER BY id DESC LIMIT 1""",
            (qdate, ctr),
        ).fetchone()
        if not active:
            conn.rollback()
            return {"ok": False, "error": "Tiada nombor aktif di kaunter ini untuk diselesaikan."}

        done_at = now_str()
        conn.execute(
            "UPDATE tickets SET status = 'COMPLETED', completed_at = ? WHERE id = ?",
            (done_at, active["id"]),
        )
        conn.commit()
        return {
            "ok": True,
            "ticket": {
                "ticket_no": active["ticket_no"],
                "category_code": active["category_code"],
                "category_name": active["category_name"],
                "counter_no": ctr,
                "completed_at": done_at,
            },
            "worker_pid": os.getpid(),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def display_state() -> dict[str, Any]:
    conn = get_db()
    try:
        qdate = today_str()
        latest_row = conn.execute(
            """SELECT id, ticket_no, category_code, category_name, counter_no, called_at, last_called_at, recall_count
               FROM tickets
               WHERE queue_date = ? AND status = 'CALLED'
               ORDER BY COALESCE(NULLIF(last_called_at, ''), called_at) DESC, id DESC LIMIT 1""",
            (qdate,),
        ).fetchone()

        all_called_rows = conn.execute(
            """SELECT counter_no, ticket_no, category_code, category_name, called_at, last_called_at, recall_count
               FROM tickets
               WHERE queue_date = ? AND status = 'CALLED'
               ORDER BY id DESC""",
            (qdate,),
        ).fetchall()
        counter_map: dict[str, dict[str, Any] | None] = {c: None for c in COUNTERS}
        for r in all_called_rows:
            if r["counter_no"] in counter_map and counter_map[r["counter_no"]] is None:
                counter_map[r["counter_no"]] = dict(r)

        up_next_rows = conn.execute(
            """SELECT ticket_no, category_code, category_name, created_at
               FROM tickets
               WHERE queue_date = ? AND status = 'WAITING'
               ORDER BY id ASC LIMIT 6""",
            (qdate,),
        ).fetchall()

        count_rows = conn.execute(
            "SELECT category_code, COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'WAITING' GROUP BY category_code",
            (qdate,),
        ).fetchall()
        counts_map = {r["category_code"]: r["c"] for r in count_rows}
        counts = {code: counts_map.get(code, 0) for code in CATEGORIES}

        served_total = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'COMPLETED'",
            (qdate,),
        ).fetchone()["c"]

        recent_rows = conn.execute(
            """SELECT id, ticket_no, category_code, category_name, counter_no, status, called_at, last_called_at, recall_count
               FROM tickets
               WHERE queue_date = ? AND status IN ('CALLED', 'COMPLETED') AND called_at != ''
               ORDER BY COALESCE(NULLIF(last_called_at, ''), called_at) DESC, id DESC LIMIT 4""",
            (qdate,),
        ).fetchall()
        recent_calls = [dict(r) for r in recent_rows]
        latest_call = recent_calls[0] if recent_calls else None

        return {
            "ok": True,
            "latest_call": latest_call,
            "recent_calls": recent_calls,
            "counters": counter_map,
            "up_next": [dict(r) for r in up_next_rows],
            "counts": counts,
            "total_waiting": sum(counts.values()),
            "served_today": served_total,
            "udp_port": UDP_PORT,
            "tcp_port": TCP_PORT,
            "worker_pid": os.getpid(),
        }
    finally:
        conn.close()


def handle_tcp_client(client: socket.socket) -> dict[str, Any]:
    client.settimeout(25)
    t0 = time.perf_counter()
    udp_ev: dict[str, Any] | None = None
    action = "UNKNOWN"
    conflict = False
    try:
        peer_ip = str(client.getpeername()[0])
    except OSError:
        peer_ip = "127.0.0.1"
    client_ip = peer_ip
    try:
        buf = bytearray()
        while b"\n" not in buf:
            part = client.recv(4096)
            if not part:
                break
            buf.extend(part)
        req = json.loads(bytes(buf).split(b"\n", 1)[0].decode("utf-8"))
        action = str(req.get("action") or "UNKNOWN")
        if req.get("client_ip"):
            client_ip = str(req.get("client_ip")).strip()[:64]
        if action == "TAKE_TICKET":
            res = take_ticket(req.get("category_code", ""), req.get("priority", "NORMAL"), req.get("ic_number", ""), req.get("plate_no", ""))
            tk = res["ticket"]
            msg = f"Issued {tk['ticket_no']} ({tk['category_name']})"
            udp_ev = {"event": "TICKET", "ticket_no": tk["ticket_no"], "category_code": tk["category_code"], "ts": now_str()}
        elif action == "SUMMARY":
            res = kiosk_summary()
            msg = ""
        elif action == "DISPLAY_STATE":
            res = display_state()
            msg = ""
        elif action == "STAFF_LOGIN":
            res = staff_login(req.get("username", ""), req.get("password", ""), req.get("counter_no", ""))
            if res.get("ok"):
                msg = f"Staff login: {res['user']['username']} ({res['user']['counter_no']})"
            elif res.get("conflict"):
                conflict = True
                msg = f"Counter locked: {req.get('username', '')} blocked from {req.get('counter_no', '')}"
            else:
                msg = "Staff login failed"
        elif action == "MONITOR_LOGIN":
            res = monitor_login(req.get("username", ""), req.get("password", ""))
            msg = f"Monitor login: {res['user']['username']}" if res.get("ok") else "Monitor login failed"
        elif action == "COUNTER_OCCUPANCY":
            res = counter_occupancy()
            msg = ""
        elif action == "STAFF_LOGOUT":
            res = staff_logout(req.get("token", ""))
            msg = "Staff logout"
        elif action == "STAFF_STATE":
            res = staff_state(req.get("token", ""), req.get("counter_no", ""), req.get("category_filter", "ALL"))
            msg = ""
        elif action == "CALL_NEXT":
            res = staff_call_next(req.get("token", ""), req.get("counter_no", ""), req.get("category_filter", "ALL"))
            if res.get("ok"):
                tk = res["ticket"]
                msg = f"Called {tk['ticket_no']} -> {tk['counter_no']}"
                udp_ev = {
                    "event": "CALL",
                    "ticket_no": tk["ticket_no"],
                    "category_code": tk["category_code"],
                    "category_name": tk["category_name"],
                    "counter_no": tk["counter_no"],
                    "recall_count": 0,
                    "ts": tk["called_at"],
                }
            else:
                msg = ""
        elif action == "RECALL_TICKET":
            res = staff_recall(req.get("token", ""), req.get("counter_no", ""))
            if res.get("ok"):
                tk = res["ticket"]
                msg = f"Recalled {tk['ticket_no']} @ {tk['counter_no']} (#{tk['recall_count']})"
                udp_ev = {
                    "event": "RECALL",
                    "ticket_no": tk["ticket_no"],
                    "category_code": tk["category_code"],
                    "category_name": tk["category_name"],
                    "counter_no": tk["counter_no"],
                    "recall_count": tk["recall_count"],
                    "ts": tk["last_called_at"],
                }
            else:
                msg = ""
        elif action == "COMPLETE_TICKET":
            res = staff_complete(req.get("token", ""), req.get("counter_no", ""))
            if res.get("ok"):
                tk = res["ticket"]
                msg = f"Completed {tk['ticket_no']} @ {tk['counter_no']}"
                udp_ev = {
                    "event": "COMPLETE",
                    "ticket_no": tk["ticket_no"],
                    "counter_no": tk["counter_no"],
                    "ts": tk["completed_at"],
                }
            else:
                msg = ""
        else:
            res = {"ok": False, "error": "Unknown action"}
            msg = "Unknown action"
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}
        msg = f"Error: {exc}"

    try:
        client.sendall(json.dumps(res, ensure_ascii=False).encode("utf-8") + b"\n")
    except OSError:
        pass
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "pid": os.getpid(),
        "action": action,
        "msg": msg,
        "ms": dur_ms,
        "conflict": conflict,
        "client_ip": client_ip,
        "udp": udp_ev,
    }


def _win_worker(client: socket.socket, pipe_send) -> None:
    try:
        ev = handle_tcp_client(client)
        pipe_send.send(ev)
    except OSError:
        pass
    finally:
        client.close()
        pipe_send.close()


_TELEMETRY_LOCK = threading.Lock()
_METRICS = {
    "tcp_total": 0,
    "fork_total": 0,
    "pipe_total": 0,
    "udp_total": 0,
    "blocked_conflicts": 0,
}
_IPC_LOG: deque[dict[str, Any]] = deque(maxlen=40)
_PARENT_LOG: deque[dict[str, Any]] = deque(maxlen=20)
_CHILD_HISTORY: deque[dict[str, Any]] = deque(maxlen=20)
_POLL_ACTIONS = {"SUMMARY", "STAFF_STATE", "DISPLAY_STATE", "COUNTER_OCCUPANCY"}


def record_pipe_event(ev: dict[str, Any]) -> None:
    ts = datetime.now(MY_TZ).strftime("%H:%M:%S")
    pid = ev.get("pid", 0)
    action = ev.get("action", "")
    msg = ev.get("msg", "")
    ms = ev.get("ms", 0.0)
    conflict = bool(ev.get("conflict"))
    client_ip = str(ev.get("client_ip") or "127.0.0.1")
    udp_ev = ev.get("udp")

    with _TELEMETRY_LOCK:
        _METRICS["tcp_total"] += 1
        _METRICS["fork_total"] += 1
        _METRICS["pipe_total"] += 1
        if conflict:
            _METRICS["blocked_conflicts"] += 1
        child_ch = "LOCK" if conflict else ("AUTH" if "login" in msg.lower() or "logout" in msg.lower() else "TCP")
        if action not in _POLL_ACTIONS or msg:
            _CHILD_HISTORY.appendleft(
                {
                    "pid": pid,
                    "channel": child_ch,
                    "action": action,
                    "detail": msg or action,
                    "client_ip": client_ip,
                    "ms": ms,
                    "time": ts,
                    "status": "Reaped",
                }
            )
        if msg:
            channel = "LOCK" if conflict else ("AUTH" if "login" in msg.lower() or "logout" in msg.lower() else "PIPE")
            _IPC_LOG.appendleft(
                {
                    "time": ts,
                    "channel": channel,
                    "pid": pid,
                    "action": action,
                    "detail": msg,
                    "ms": ms,
                }
            )
            if not udp_ev:
                _PARENT_LOG.appendleft(
                    {
                        "time": ts,
                        "parent_pid": PARENT_PID,
                        "from_child": pid,
                        "channel": "LOCK" if conflict else "AUTH",
                        "action": action,
                        "detail": msg,
                    }
                )

    if msg:
        print(f"[PIPE] child={pid} | {msg}", flush=True)
    if udp_ev:
        send_udp_notify(udp_ev, pid)
    elif msg:
        # Notify /staff (counter occupancy) and /monitor live without polling
        roles = {"monitor", "staff"} if action in ("STAFF_LOGIN", "STAFF_LOGOUT") else {"monitor"}
        push_sse_event({"event": "LOCK" if conflict else "AUTH", "action": action, "ts": now_str()}, roles=roles)


def send_udp_notify(udp_ev: dict[str, Any] | None, child_pid: int = 0) -> None:
    """Emit a real connectionless UDP datagram on UDP_PORT when queue state changes."""
    if not udp_ev:
        return
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as usock:
            payload = json.dumps(udp_ev, ensure_ascii=False).encode("utf-8")
            usock.sendto(payload, ("127.0.0.1", UDP_PORT))
        ev_type = udp_ev.get("event", "EVENT")
        tk = udp_ev.get("ticket_no", "")
        ctr = udp_ev.get("counter_no", "")
        extra = f" → {ctr}" if ctr else ""
        ts_now = datetime.now(MY_TZ).strftime("%H:%M:%S")
        with _TELEMETRY_LOCK:
            _METRICS["udp_total"] += 1
            _IPC_LOG.appendleft(
                {
                    "time": ts_now,
                    "channel": "UDP",
                    "pid": PARENT_PID,
                    "from_child": child_pid,
                    "action": f"UDP_{ev_type}",
                    "detail": f"Broadcast UDP :{UDP_PORT} | {ev_type} {tk}{extra}",
                    "ms": 0.1,
                }
            )
            _PARENT_LOG.appendleft(
                {
                    "time": ts_now,
                    "parent_pid": PARENT_PID,
                    "from_child": child_pid,
                    "channel": "UDP",
                    "action": f"UDP_{ev_type}",
                    "detail": f"Broadcast UDP :{UDP_PORT} → {ev_type} {tk}{extra}",
                }
            )
        print(f"[UDP :{UDP_PORT}] -> {ev_type} {tk}{extra}", flush=True)
        if ev_type in ("CALL", "RECALL") and tk and ctr:
            phrase = build_call_phrase_ms(tk, ctr)
            threading.Thread(target=fetch_tts_ms, args=(phrase,), daemon=True).start()
        elif ev_type == "TICKET" and tk:
            threading.Thread(target=_prewarm_ticket_tts, args=(tk,), daemon=True).start()
    except OSError:
        pass


def _prewarm_ticket_tts(ticket_no: str) -> None:
    """Pre-synthesize Yasmin voice for active counters while ticket waits so CALL is instant."""
    try:
        conn = get_db()
        try:
            rows = conn.execute(
                "SELECT DISTINCT counter_no FROM staff_sessions WHERE counter_no != '' ORDER BY counter_no ASC"
            ).fetchall()
            ctrs = [r["counter_no"] for r in rows]
        finally:
            conn.close()
        for ctr in ctrs[:4]:
            fetch_tts_ms(build_call_phrase_ms(ticket_no, ctr))
    except Exception:
        pass


def get_monitor_snapshot(token: str) -> dict[str, Any]:
    conn = get_db()
    try:
        sess = _get_session(conn, token)
        if not sess:
            return {"ok": False, "auth_error": True, "error": "Sila log masuk untuk melihat IPC & Network Monitor."}

        qdate = today_str()
        waiting = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'WAITING'", (qdate,)
        ).fetchone()["c"]
        called = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'CALLED'", (qdate,)
        ).fetchone()["c"]
        completed = conn.execute(
            "SELECT COUNT(*) AS c FROM tickets WHERE queue_date = ? AND status = 'COMPLETED'", (qdate,)
        ).fetchone()["c"]
        active_staff = [
            dict(r)
            for r in conn.execute(
                "SELECT username, full_name, counter_no, created_at FROM staff_sessions WHERE counter_no != '' ORDER BY counter_no ASC"
            ).fetchall()
        ]
    finally:
        conn.close()

    with _SSE_LOCK:
        sse_clients = sum(1 for e in _SSE_SUBSCRIBERS if e["role"] == "display")
        connected_clients = [
            {"ip": e["ip"], "role": e["role"], "connected_at": e["connected_at"]}
            for e in _SSE_SUBSCRIBERS
        ]
        udp_seq = _UDP_SEQ
    with _TELEMETRY_LOCK:
        metrics = dict(_METRICS)
        ipc_log = list(_IPC_LOG)
        parent_log = list(_PARENT_LOG)
        children = list(_CHILD_HISTORY)

    return {
        "ok": True,
        "user": {"username": sess["username"], "full_name": sess["full_name"], "counter_no": sess["counter_no"]},
        "server": {
            "parent_pid": PARENT_PID,
            "mode": "os.fork() + os.pipe() + select()" if HAS_FORK else "multiprocessing.Process + Pipe (Windows)",
            "tcp_port": TCP_PORT,
            "udp_port": UDP_PORT,
            "web_port": WEB_PORT,
            "uptime_sec": int(time.time() - START_TIME),
            "sse_clients": sse_clients,
            "udp_seq": udp_seq,
        },
        "metrics": metrics,
        "queue": {"waiting": waiting, "serving": called, "completed": completed},
        "active_staff": active_staff,
        "connected_clients": connected_clients,
        "ipc_log": ipc_log,
        "parent_log": parent_log,
        "child_history": children,
    }


_SSE_LOCK = threading.Lock()
_SSE_SUBSCRIBERS: list[dict[str, Any]] = []
_UDP_SEQ = 0


def push_sse_event(ev: dict[str, Any], roles: set[str] | None = None) -> None:
    wire = json.dumps(ev, ensure_ascii=False)
    with _SSE_LOCK:
        dead: list[dict[str, Any]] = []
        for entry in _SSE_SUBSCRIBERS:
            if roles is not None and entry["role"] not in roles:
                continue
            try:
                entry["q"].put_nowait(wire)
            except queue.Full:
                dead.append(entry)
        for entry in dead:
            if entry in _SSE_SUBSCRIBERS:
                _SSE_SUBSCRIBERS.remove(entry)


def run_udp_listener() -> None:
    """Listen on UDP_PORT for instant queue datagrams and push live to connected SSE clients."""
    global _UDP_SEQ
    usock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    usock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    usock.bind(("0.0.0.0", UDP_PORT))
    try:
        while True:
            raw, addr = usock.recvfrom(4096)
            try:
                ev = json.loads(raw.decode("utf-8"))
            except Exception:
                continue
            _UDP_SEQ += 1
            ev["udp_seq"] = _UDP_SEQ
            ev["udp_port"] = UDP_PORT
            ev["from_ip"] = addr[0]
            push_sse_event(ev)
    finally:
        usock.close()


def send_tcp(payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    with socket.create_connection(("127.0.0.1", TCP_PORT), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
        buf = bytearray()
        while b"\n" not in buf:
            part = sock.recv(4096)
            if not part:
                break
            buf.extend(part)
    return json.loads(bytes(buf).split(b"\n", 1)[0].decode("utf-8"))


def run_concurrent_kiosk_test(token: str, count: int = 5, category: str = "L", client_ip: str = "127.0.0.1") -> dict[str, Any]:
    """Fire N simultaneous TCP :6050 TAKE_TICKET connections at the exact same millisecond via threading.Barrier."""
    conn = get_db()
    try:
        sess = _get_session(conn, token)
    finally:
        conn.close()
    if not sess:
        return {"ok": False, "auth_error": True, "error": "Sila log masuk Monitor dahulu."}

    try:
        n = int(count)
    except (TypeError, ValueError):
        n = 5
    n = max(2, min(15, n))

    cat_opt = str(category or "L").strip().upper()
    if cat_opt not in (*CATEGORIES.keys(), "MIX"):
        cat_opt = "L"
    cat_cycle = list(CATEGORIES.keys())

    barrier = threading.Barrier(n)
    results: list[dict[str, Any] | None] = [None] * n

    def _fire(idx: int) -> None:
        cat = cat_cycle[idx % len(cat_cycle)] if cat_opt == "MIX" else cat_opt
        try:
            barrier.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        t1 = time.perf_counter()
        try:
            res = send_tcp({"action": "TAKE_TICKET", "category_code": cat, "client_ip": client_ip}, timeout=25.0)
            elapsed = round((time.perf_counter() - t1) * 1000.0, 1)
            if res.get("ok"):
                tk = res["ticket"]
                results[idx] = {
                    "index": idx + 1,
                    "ok": True,
                    "ticket_no": tk["ticket_no"],
                    "category_code": tk["category_code"],
                    "worker_pid": res.get("worker_pid", 0),
                    "ms": elapsed,
                }
            else:
                results[idx] = {
                    "index": idx + 1,
                    "ok": False,
                    "ticket_no": "",
                    "category_code": cat,
                    "worker_pid": res.get("worker_pid", 0),
                    "ms": elapsed,
                    "error": res.get("error", "Failed"),
                }
        except Exception as exc:
            results[idx] = {
                "index": idx + 1,
                "ok": False,
                "ticket_no": "",
                "category_code": cat,
                "worker_pid": 0,
                "ms": round((time.perf_counter() - t1) * 1000.0, 1),
                "error": str(exc),
            }

    t_start = time.perf_counter()
    threads = [threading.Thread(target=_fire, args=(i,), daemon=True) for i in range(n)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)
    total_ms = round((time.perf_counter() - t_start) * 1000.0, 1)

    done = [r for r in results if r is not None]
    ok_items = [r for r in done if r.get("ok")]
    tickets = [r["ticket_no"] for r in ok_items]
    pids = [r["worker_pid"] for r in ok_items if r.get("worker_pid")]
    ok_items_sorted = sorted(ok_items, key=lambda x: x["ticket_no"])
    fail_items = [r for r in done if not r.get("ok")]

    return {
        "ok": True,
        "requested": n,
        "category": cat_opt,
        "succeeded": len(ok_items),
        "failed": len(fail_items),
        "duplicates": len(tickets) - len(set(tickets)),
        "unique_pids": len(set(pids)),
        "total_ms": total_ms,
        "items": ok_items_sorted + fail_items,
    }


def run_tcp_loop() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", TCP_PORT))
    srv.listen(50)

    if HAS_FORK:
        r_fd, w_fd = os.pipe()
        srv.setblocking(False)
        buf = bytearray()
        try:
            while True:
                ready, _, _ = select.select([srv, r_fd], [], [], 0.5)
                if r_fd in ready:
                    chunk = os.read(r_fd, 4096)
                    if chunk:
                        buf.extend(chunk)
                        while b"\n" in buf:
                            line, _, rest = buf.partition(b"\n")
                            buf = bytearray(rest)
                            ev = json.loads(line.decode("utf-8"))
                            record_pipe_event(ev)
                if srv in ready:
                    client, _ = srv.accept()
                    pid = os.fork()
                    if pid == 0:
                        srv.close()
                        os.close(r_fd)
                        try:
                            ev = handle_tcp_client(client)
                            os.write(w_fd, (json.dumps(ev) + "\n").encode("utf-8"))
                        finally:
                            client.close()
                            os.close(w_fd)
                        os._exit(0)
                    client.close()
                while True:
                    try:
                        done, _ = os.waitpid(-1, os.WNOHANG)
                        if done == 0:
                            break
                    except ChildProcessError:
                        break
        finally:
            srv.close()
            os.close(r_fd)
            os.close(w_fd)
    else:
        srv.settimeout(0.25)
        workers = []
        try:
            while True:
                alive = []
                for proc, r_conn in workers:
                    try:
                        while r_conn.poll():
                            ev = r_conn.recv()
                            record_pipe_event(ev)
                    except (EOFError, OSError):
                        pass
                    if proc.is_alive():
                        alive.append((proc, r_conn))
                    else:
                        proc.join(timeout=0.1)
                        try:
                            r_conn.close()
                        except OSError:
                            pass
                workers = alive

                try:
                    client, _ = srv.accept()
                except socket.timeout:
                    continue
                r_conn, s_conn = multiprocessing.Pipe(duplex=False)
                proc = multiprocessing.Process(target=_win_worker, args=(client, s_conn), daemon=True)
                proc.start()
                s_conn.close()
                client.close()
                workers.append((proc, r_conn))
        finally:
            srv.close()


TTS_CACHE: dict[str, bytes] = {}
_TTS_LOCK = threading.Lock()
_TTS_INFLIGHT: dict[str, threading.Event] = {}
TTS_VOICE_SINGLE = "ms-MY-YasminNeural"


def build_call_phrase_ms(ticket_no: str, counter_no: str) -> str:
    digits_ms = {"0": "kosong", "1": "satu", "2": "dua", "3": "tiga", "4": "empat", "5": "lima", "6": "enam", "7": "tujuh", "8": "lapan", "9": "sembilan"}
    spelled = " ".join(digits_ms.get(ch, ch) for ch in str(ticket_no or "").upper())
    ctr_num = "".join(ch for ch in str(counter_no or "") if ch.isdigit()) or "1"
    ctr_word = {"1": "satu", "2": "dua", "3": "tiga", "4": "empat"}.get(ctr_num, ctr_num)
    return f"{spelled}, Kaunter {ctr_word}."


async def _edge_tts_synth(text: str, voice: str) -> bytes:
    import edge_tts

    comm = edge_tts.Communicate(text, voice=voice)
    chunks: list[bytes] = []
    async for ch in comm.stream():
        if ch.get("type") == "audio" and ch.get("data"):
            chunks.append(ch["data"])
    return b"".join(chunks)


def fetch_tts_ms(text: str) -> bytes | None:
    """Synthesize Malay voice strictly using ONE consistent voice (ms-MY-YasminNeural)."""
    q = str(text or "").strip()[:160]
    if not q:
        return None

    with _TTS_LOCK:
        cached = TTS_CACHE.get(q)
        if cached:
            return cached
        inflight = _TTS_INFLIGHT.get(q)
        if inflight is None:
            inflight = threading.Event()
            _TTS_INFLIGHT[q] = inflight
            is_owner = True
        else:
            is_owner = False

    if not is_owner:
        inflight.wait(timeout=18.0)
        with _TTS_LOCK:
            return TTS_CACHE.get(q)

    data: bytes | None = None
    try:
        # Strictly ONE consistent female Malaysian voice (ms-MY-YasminNeural) — never switch voice
        for attempt in range(2):
            try:
                data = asyncio.run(asyncio.wait_for(_edge_tts_synth(q, TTS_VOICE_SINGLE), timeout=12.0))
                if data:
                    break
            except Exception:
                data = None
            if attempt < 1:
                time.sleep(0.25)

        if data:
            with _TTS_LOCK:
                if len(TTS_CACHE) > 250:
                    TTS_CACHE.clear()
                TTS_CACHE[q] = data
            return data
        return None
    finally:
        with _TTS_LOCK:
            ev = _TTS_INFLIGHT.pop(q, None)
        if ev is not None:
            ev.set()


class KioskHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _cookie_value(self, name: str) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        jar = SimpleCookie()
        jar.load(raw)
        morsel = jar.get(name)
        return morsel.value if morsel else ""

    def _session_token(self) -> str:
        return self._cookie_value("mdq_session")

    def _monitor_token(self) -> str:
        return self._cookie_value("mdq_monitor_session")

    def _client_ip(self) -> str:
        xff = str(self.headers.get("X-Forwarded-For", "") or "").split(",")[0].strip()
        if xff:
            return xff
        return str(self.client_address[0] if self.client_address else "127.0.0.1")

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        return json.loads(raw or "{}")

    def _send(self, code: int, data: bytes, ctype: str, extra_headers: list[tuple[str, str]] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, code: int, payload: dict[str, Any], extra_headers: list[tuple[str, str]] | None = None) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", extra_headers)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if path == "/api/summary":
            res = send_tcp({"action": "SUMMARY"})
            self._send_json(200, res)
            return
        if path == "/api/display/state":
            res = send_tcp({"action": "DISPLAY_STATE"})
            self._send_json(200, res)
            return
        if path == "/api/monitor/state":
            res = get_monitor_snapshot(self._monitor_token())
            self._send_json(200 if res.get("ok") else 401, res)
            return
        if path == "/api/display/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            req_role = (qs.get("role") or ["display"])[0]
            role = req_role if req_role in ("display", "kiosk", "staff", "monitor") else "display"
            cid = str((qs.get("cid") or [""])[0])[:24]
            sub_q: queue.Queue[str] = queue.Queue(maxsize=32)
            entry = {
                "q": sub_q,
                "role": role,
                "cid": cid,
                "ip": self._client_ip(),
                "connected_at": datetime.now(MY_TZ).strftime("%H:%M:%S"),
            }
            with _SSE_LOCK:
                if cid:
                    for old in list(_SSE_SUBSCRIBERS):
                        if old.get("cid") == cid and old.get("role") == role:
                            _SSE_SUBSCRIBERS.remove(old)
                            try:
                                old["q"].put_nowait("__CLOSE__")
                            except queue.Full:
                                pass
                _SSE_SUBSCRIBERS.append(entry)
            if role != "monitor":
                push_sse_event({"event": "CLIENT_CHANGE", "role": role, "ip": entry["ip"]}, roles={"monitor"})
            try:
                # 2KB comment padding flushes ngrok / reverse-proxy buffers immediately
                self.wfile.write((":" + (" " * 2048) + "\n\n").encode("ascii"))
                hello = json.dumps({"event": "CONNECTED", "udp_port": UDP_PORT, "udp_seq": _UDP_SEQ})
                self.wfile.write(f"data: {hello}\n\n".encode("utf-8"))
                self.wfile.flush()
                while True:
                    try:
                        payload = sub_q.get(timeout=3)
                        if payload == "__CLOSE__":
                            break
                        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                with _SSE_LOCK:
                    if entry in _SSE_SUBSCRIBERS:
                        _SSE_SUBSCRIBERS.remove(entry)
                if role != "monitor":
                    push_sse_event({"event": "CLIENT_CHANGE", "role": role, "ip": entry["ip"]}, roles={"monitor"})
            return
        if path == "/api/tts":
            q = (qs.get("q") or [""])[0]
            audio = fetch_tts_ms(q)
            if audio:
                self._send(200, audio, "audio/mpeg")
            else:
                self._send(503, b"TTS unavailable", "text/plain")
            return
        if path == "/api/staff/counters":
            res = send_tcp({"action": "COUNTER_OCCUPANCY"})
            self._send_json(200, res)
            return
        if path == "/api/staff/state":
            res = send_tcp(
                {
                    "action": "STAFF_STATE",
                    "token": self._session_token(),
                    "counter_no": (qs.get("counter") or [""])[0],
                    "category_filter": (qs.get("category") or ["ALL"])[0],
                }
            )
            status = 200 if res.get("ok") else (401 if res.get("auth_error") else 400)
            self._send_json(status, res)
            return
        if path in ("/", "/kiosk"):
            self._send(200, KIOSK_HTML.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/staff":
            self._send(200, STAFF_HTML.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/display":
            self._send(200, DISPLAY_HTML.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/monitor":
            self._send(200, MONITOR_HTML.read_bytes(), "text/html; charset=utf-8")
            return
        self._send(404, b"Not Found", "text/plain")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        body = self._read_json()
        cip = self._client_ip()

        if path == "/api/ticket":
            res = send_tcp({"action": "TAKE_TICKET", "client_ip": cip, **body})
            self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/api/staff/login":
            res = send_tcp({"action": "STAFF_LOGIN", "client_ip": cip, **body})
            if res.get("ok"):
                tok = res.pop("token")
                cookie = f"mdq_session={tok}; Path=/; HttpOnly; SameSite=Lax"
                self._send_json(200, res, [("Set-Cookie", cookie)])
            else:
                self._send_json(409 if res.get("conflict") else 401, res)
            return
        if path == "/api/monitor/login":
            res = send_tcp({"action": "MONITOR_LOGIN", "client_ip": cip, **body})
            if res.get("ok"):
                tok = res.pop("token")
                cookie = f"mdq_monitor_session={tok}; Path=/; HttpOnly; SameSite=Lax"
                self._send_json(200, res, [("Set-Cookie", cookie)])
            else:
                self._send_json(401, res)
            return
        if path == "/api/monitor/logout":
            res = send_tcp({"action": "STAFF_LOGOUT", "token": self._monitor_token(), "client_ip": cip})
            self._send_json(200, res, [("Set-Cookie", "mdq_monitor_session=; Path=/; HttpOnly; Max-Age=0; SameSite=Lax")])
            return
        if path == "/api/monitor/concurrent-test":
            res = run_concurrent_kiosk_test(
                self._monitor_token(),
                body.get("count", 5),
                body.get("category", "L"),
                client_ip=cip,
            )
            status = 200 if res.get("ok") else (401 if res.get("auth_error") else 400)
            self._send_json(status, res)
            return
        if path == "/api/staff/logout":
            res = send_tcp({"action": "STAFF_LOGOUT", "token": self._session_token(), "client_ip": cip})
            self._send_json(200, res, [("Set-Cookie", "mdq_session=; Path=/; HttpOnly; Max-Age=0; SameSite=Lax")])
            return
        if path == "/api/staff/next":
            res = send_tcp({"action": "CALL_NEXT", "token": self._session_token(), "client_ip": cip, **body})
            status = 200 if res.get("ok") else (401 if res.get("auth_error") else 400)
            self._send_json(status, res)
            return
        if path == "/api/staff/recall":
            res = send_tcp({"action": "RECALL_TICKET", "token": self._session_token(), "client_ip": cip, **body})
            status = 200 if res.get("ok") else (401 if res.get("auth_error") else 400)
            self._send_json(status, res)
            return
        if path == "/api/staff/complete":
            res = send_tcp({"action": "COMPLETE_TICKET", "token": self._session_token(), "client_ip": cip, **body})
            status = 200 if res.get("ok") else (401 if res.get("auth_error") else 400)
            self._send_json(status, res)
            return

        self._send(404, b"Not Found", "text/plain")


def main() -> None:
    init_db()
    threading.Thread(target=run_udp_listener, daemon=True).start()
    threading.Thread(target=run_tcp_loop, daemon=True).start()
    httpd = ThreadingHTTPServer(("0.0.0.0", WEB_PORT), KioskHandler)
    print(
        f"MyDrive-Q running (Parent PID {PARENT_PID} | TCP :{TCP_PORT} | UDP :{UDP_PORT})\n"
        f"  Kiosk   : http://localhost:{WEB_PORT}/kiosk\n"
        f"  Staff   : http://localhost:{WEB_PORT}/staff\n"
        f"  Display : http://localhost:{WEB_PORT}/display\n"
        f"  Monitor : http://localhost:{WEB_PORT}/monitor",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    if not HAS_FORK:
        multiprocessing.freeze_support()
    main()
