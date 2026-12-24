# SmartQ – Smart Queue Management System

A Python client-server group project starter for ITT440 Network Programming.

## Applications

- `server.py` – TCP server; forks one child process per request and receives child audit messages through a pipe.
- `kiosk.py` – customer ticket kiosk.
- `staff.py` – staff counter dashboard (call next, recall, complete, skip).
- `display.py` – public digital queue display.
- `common.py` – shared settings and newline-delimited JSON TCP client helper.
- `smartq.db` – created automatically when the server first starts.

## Requirements

- Ubuntu on WSL (recommended; `os.fork()` is not available in native Windows Python).
- Python 3.10 or later.
- Tkinter (`python3-tk`).
- No third-party Python packages are required.

## 1. Install tools in Ubuntu / WSL

In the Ubuntu terminal:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-tk git
```

If you want a virtual environment:

```bash
cd ~/SmartQ
python3 -m venv .venv
source .venv/bin/activate
```

Tkinter is provided by the Ubuntu `python3-tk` package. The project otherwise uses Python's standard library.

## 2. Copy or clone the project

Place this `SmartQ` folder inside your WSL Linux home directory, for example `~/SmartQ`.

```bash
cd ~/SmartQ
```

## 3. Start the server

Open Terminal 1:

```bash
cd ~/SmartQ
python3 server.py
```

The server listens on TCP port `5050` and creates `smartq.db` automatically. Keep this terminal open.

## 4. Start the three client applications

Open three additional Ubuntu terminals. Run one command in each:

```bash
cd ~/SmartQ && python3 kiosk.py
```

```bash
cd ~/SmartQ && python3 staff.py
```

```bash
cd ~/SmartQ && python3 display.py
```

For a first test, keep the Server IP as `127.0.0.1` in Kiosk and Staff. The Display also defaults to `127.0.0.1`.

## 5. Suggested demonstration

1. In Kiosk, select Student Affairs and press **GET QUEUE NUMBER** twice.
2. In Staff, select Student Affairs and Counter 1, then press **CALL NEXT**.
3. Confirm the Display shows the ticket under **NOW SERVING** and the queue count decreases.
4. Press **COMPLETE** in Staff. The current ticket should disappear from the display.
5. Repeat with IT Support and Finance.
6. Open more than one Kiosk window and create tickets close together to demonstrate concurrent client requests.
7. Watch the server terminal for `[PIPE]` messages from child processes.

## Queue rules in this starter version

- Service A: Student Affairs; B: IT Support; C: Finance.
- Ticket numbers restart daily for each service (A001, B001, C001, etc.).
- Each counter can have one active ticket at a time.
- A counter must complete or skip its current ticket before calling another.
- SQLite uses a write transaction when allocating ticket numbers and calling the next ticket to protect against duplicate allocation during concurrent requests.

## Network notes

The server binds to `0.0.0.0:5050`. Clients default to `127.0.0.1` for local testing. To connect a client running on another machine, enter the server's reachable IP address in the client's **Server IP** field and allow inbound TCP port `5050` through the relevant firewall. WSL2 networking and Windows firewall/port forwarding may need extra configuration for physical LAN devices; validate this separately before the presentation.

## Important limitations for the first prototype

- This is a classroom prototype, not a production-ready public queue system.
- There is no user authentication or encrypted transport yet.
- Ticket sequence numbers are daily, based on the Ubuntu server's local date.
- The initial interface uses synchronous client requests; keep the server on the same machine or a responsive LAN during the demo.

## GitHub collaboration suggestion

Create a private or public GitHub repository and let each group member own a component. Commit the working version of each phase. Do not share one GitHub login; add all members as collaborators so the contribution history is visible.

## WSL GUI note

Tkinter opens desktop windows through WSLg. Microsoft documents Linux GUI app support for WSL 2 on Windows 11 and Windows 10 Build 19044 or later. In PowerShell, check the distro version with `wsl -l -v`. If WSL GUI support is not working, update WSL with `wsl --update`, then run `wsl --shutdown` and reopen Ubuntu. See the official [Microsoft WSL GUI apps guide](https://learn.microsoft.com/en-us/windows/wsl/tutorials/gui-apps).

For best file performance, keep the project under the Ubuntu Linux home directory (for example `~/SmartQ`) rather than inside `/mnt/c`. Microsoft also recommends using the Linux file system for Linux development projects.

## Protocol summary

SmartQ uses one JSON object per TCP connection. Every request and response ends with a newline (`\\n`). Supported actions are:

- `TAKE_TICKET` – requires `service_code`.
- `GET_QUEUE` – requires `service_code` and `counter_name`.
- `CALL_NEXT` – requires `service_code` and `counter_name`.
- `RECALL`, `COMPLETE`, `SKIP` – require `counter_name`.
- `GET_DISPLAY` – returns all service summaries and currently called tickets.

The ticket date and timestamps use the `Asia/Kuala_Lumpur` timezone.
