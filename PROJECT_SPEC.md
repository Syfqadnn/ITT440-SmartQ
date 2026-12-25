# MyDrive-Q — Smart Vehicle & Licensing Queue Management System (Project Specification)

**Workspace:** `clinic queue system 2/`  
**Subject:** ITT440 – Network Programming (Group Project)  
**Simulated Centre:** Pusat Perkhidmatan Kenderaan & Lesen (*Vehicle & Licensing Service Centre*)

---

## Locked Problem Statements

1. **Ruang menunggu sesak** *(Waiting-area & registration counter congestion during peak hours)*
2. **Nombor boleh dipanggil dua kali / terlangkau** *(Duplicate or skipped queue numbers when multiple service counters operate simultaneously)*
3. **Tiada paparan giliran real-time** *(No live queue status display for waiting customers)*
4. **Data pelanggan tak dilindungi** *(Sensitive customer details & counter controls are unprotected without access control / secure transmission)*

---

## Service Categories

| Code | Category | Ticket Prefix | Examples |
| :-: | :--- | :-: | :--- |
| **`L`** | **Lesen Memandu** | `L001+` | Renew lesen (CDL/PDL/GDL), gantian lesen |
| **`R`** | **Cukai Jalan (Roadtax)** | `R001+` | Renew LKM, tukar hak milik kenderaan |
| **`S`** | **Saman & Kompaun** | `S001+` | Semakan & pembayaran saman trafik |
| **`P`** | **Pendaftaran & Pertanyaan** | `P001+` | Daftar kenderaan baharu & khidmat pelanggan |

---

## Step-by-Step Build Roadmap

- [x] **Step 1:** Single-file TCP Server (`server.py` with `fork()`, `pipe()`, SQLite `mydriveq.db`) + **MyDrive-Q Touchscreen Kiosk** (`kiosk.html`)
- [x] **Step 2:** **Staff Counter Panel** (`staff.html`) with PBKDF2-SHA256 login, Exclusive Counter Lock (`409 Conflict`), live handling timer, and Malaysian neural voice callout
- [x] **Step 3:** **Waiting-Area TV Display** (`display.html`) powered by real **UDP `:6051`** event-driven push
- [x] **Step 4:** **IPC & Network Monitor** (`monitor.html`) with live side-by-side Parent vs Child view and Concurrent Kiosk Stress Test (`threading.Barrier`)
