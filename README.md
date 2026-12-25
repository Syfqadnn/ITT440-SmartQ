# MyDrive-Q — Smart Vehicle & Licensing Queue Management System

**Course:** ITT440 – Network Programming (Group Project)  
**Simulated Centre:** Pusat Perkhidmatan Kenderaan & Lesen (*Vehicle & Licensing Service Centre*)

MyDrive-Q is a real-time client-server web queue management system built in Python with **TCP & UDP Sockets**, **`fork()` / Parallel Processing**, **Pipe (IPC)**, **SQLite WAL Atomic Locking**, and **PBKDF2-SHA256 Authentication**.

---

## Core ITT440 Architecture

| Component | Protocol / Mechanism | Role |
|---|---|---|
| **Queue Server** (`server.py`) | **TCP `:6050`** + `fork()` / `multiprocessing.Process` | Handles ticket issuance, staff authentication, exclusive counter locking, and queue transitions concurrently with SQLite `BEGIN IMMEDIATE` atomic locking (zero duplicate/skipped numbers). |
| **IPC Channel** | **Pipe** (`os.pipe()` / `multiprocessing.Pipe`) | Forked child workers report completed transactions back to the parent process before exiting (`Reaped`, zero zombie processes). |
| **Real-Time Broadcast** | **UDP `:6051`** (`SOCK_DGRAM`) → SSE Push | Parent broadcasts connectionless UDP datagrams on every queue change so `/display`, `/kiosk`, `/staff`, and `/monitor` update instantaneously (event-driven, zero polling). |
| **Web Gateway** | **HTTP `:8080`** (`ThreadingHTTPServer`) | Serves the 4 web interfaces and bridges browser requests to the backend TCP/UDP server. |
| **Security** | **PBKDF2-SHA256** + `HttpOnly` Cookie + Atomic Lock | Protects `/staff` and `/monitor` with salted password hashes, separate session cookies, and exclusive counter locking (`409 Conflict`). |

---

## Project Structure

- `server.py` — Single-file backend (TCP `:6050`, UDP `:6051`, HTTP `:8080`, `fork()` + `Pipe` IPC, SQLite WAL, Malaysian neural TTS endpoint).
- `kiosk.html` — Touchscreen ticketing kiosk (`/kiosk`) with thermal receipt slip & bilingual `BM | EN` support.
- `staff.html` — Staff counter control panel (`/staff`) with exclusive counter lock, live handling timer, and Ding-Dong + Malaysian voice callout (`Next`, `Recall`, `Complete`).
- `display.html` — Fullscreen waiting-area TV display (`/display`) powered by live UDP `:6051` push.
- `monitor.html` — Live ITT440 IPC & Network Monitor (`/monitor`) showing Parent PID, Forked Child Processes, Pipe IPC, UDP broadcasts, and a built-in **Concurrent Kiosk Stress Test** (`threading.Barrier`).

---

## Quick Start

### 1. Prerequisites
- Python 3.10+ (standard library only required to run the core server)
- Optional (for Malaysian neural voice callouts):
  ```bash
  pip install edge-tts
  ```

### 2. Run the Server
```bash
python server.py
```

### 3. Open the 4 Interfaces
- **Kiosk:** `http://localhost:8080/kiosk`
- **Staff Counter:** `http://localhost:8080/staff`
- **Display TV:** `http://localhost:8080/display`
- **IPC & Network Monitor:** `http://localhost:8080/monitor`

---

## Demo Accounts

| Role | Username | Password |
|---|---|---|
| Supervisor / Monitor | `admin` | `admin123` |
| Counter Staff 1–4 | `staff1` .. `staff4` | `mydrive123` |
