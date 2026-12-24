"""Shared settings and TCP JSON helpers for SmartQ."""
from __future__ import annotations

import json
import socket
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5050
SOCKET_TIMEOUT = 5.0

SERVICES = {
    "A": "Student Affairs",
    "B": "IT Support",
    "C": "Finance",
}


def send_request(host: str, port: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Send one newline-delimited JSON request and receive one response."""
    message = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
    if len(message) > 64 * 1024:
        raise ValueError("Request is too large.")

    chunks = bytearray()
    with socket.create_connection((host, port), timeout=SOCKET_TIMEOUT) as sock:
        sock.settimeout(SOCKET_TIMEOUT)
        sock.sendall(message)
        while b"\n" not in chunks:
            part = sock.recv(4096)
            if not part:
                raise ConnectionError("Server closed the connection without a response.")
            chunks.extend(part)
            if len(chunks) > 64 * 1024:
                raise ValueError("Server response is too large.")

    line = bytes(chunks).split(b"\n", 1)[0]
    response = json.loads(line.decode("utf-8"))
    if not isinstance(response, dict):
        raise ValueError("Invalid response received from server.")
    return response


def service_label(code: str) -> str:
    return f"{code} - {SERVICES.get(code, 'Unknown Service')}"
