"""SmartQ public digital queue display board."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox
import os

from common import DEFAULT_HOST, DEFAULT_PORT, send_request


class DisplayApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("SmartQ - Digital Queue Display")
        root.geometry("1100x720")
        root.minsize(850, 600)
        root.configure(bg="#101b2d")

        self.host = os.environ.get("SMARTQ_HOST", DEFAULT_HOST)
        self.header = tk.Frame(root, bg="#153b68", pady=16)
        self.header.pack(fill="x")
        tk.Label(self.header, text="SmartQ", font=("Arial", 29, "bold"), bg="#153b68", fg="white").pack()
        tk.Label(self.header, text="QUEUE STATUS  |  PLEASE PROCEED WHEN YOUR NUMBER IS CALLED", font=("Arial", 10, "bold"), bg="#153b68", fg="#d8e8fb").pack(pady=(4, 0))

        self.body = tk.Frame(root, bg="#101b2d", padx=18, pady=18)
        self.body.pack(fill="both", expand=True)
        self.panels: dict[str, dict[str, tk.Label]] = {}
        for col, code in enumerate(("A", "B", "C")):
            panel = tk.Frame(self.body, bg="#ffffff", padx=14, pady=14, highlightbackground="#34465f", highlightthickness=2)
            panel.grid(row=0, column=col, sticky="nsew", padx=8)
            self.body.columnconfigure(col, weight=1)
            tk.Label(panel, text={"A": "STUDENT AFFAIRS", "B": "IT SUPPORT", "C": "FINANCE"}[code], font=("Arial", 13, "bold"), bg="white", fg="#253b55").pack(pady=(8, 14))
            tk.Label(panel, text="NOW SERVING", font=("Arial", 9, "bold"), bg="white", fg="#7a899b").pack()
            current = tk.Label(panel, text="---", font=("Arial", 35, "bold"), bg="white", fg="#1769aa")
            current.pack(pady=4)
            counter = tk.Label(panel, text="No active call", font=("Arial", 10), bg="white", fg="#53657a")
            counter.pack(pady=(0, 16))
            tk.Frame(panel, height=1, bg="#e4eaf1").pack(fill="x", pady=8)
            tk.Label(panel, text="WAITING", font=("Arial", 9, "bold"), bg="white", fg="#7a899b").pack()
            waiting = tk.Label(panel, text="0", font=("Arial", 27, "bold"), bg="white", fg="#18804a")
            waiting.pack(pady=2)
            tk.Label(panel, text="CUSTOMERS", font=("Arial", 8, "bold"), bg="white", fg="#7a899b").pack()
            tk.Frame(panel, height=1, bg="#e4eaf1").pack(fill="x", pady=12)
            tk.Label(panel, text="UP NEXT", font=("Arial", 9, "bold"), bg="white", fg="#7a899b").pack()
            upcoming = tk.Label(panel, text="—", font=("Arial", 15, "bold"), bg="white", fg="#253b55", justify="center")
            upcoming.pack(pady=8)
            self.panels[code] = {"current": current, "counter": counter, "waiting": waiting, "upcoming": upcoming}

        footer = tk.Frame(root, bg="#101b2d", padx=22, pady=10)
        footer.pack(fill="x")
        self.updated_label = tk.Label(footer, text="Connecting to SmartQ server...", font=("Arial", 9), bg="#101b2d", fg="#c6d2e0")
        self.updated_label.pack(side="left")
        tk.Button(footer, text="Exit Display", command=root.destroy, bg="#34465f", fg="white", relief="flat", padx=12, pady=6).pack(side="right")

        self.refresh()
        self.root.after(2500, self.auto_refresh)

    def refresh(self) -> None:
        try:
            response = send_request(self.host, DEFAULT_PORT, {"action": "GET_DISPLAY"})
            if not response.get("ok"):
                self.updated_label.config(text=response.get("error", "Unable to load display"))
                return
            serving_by_service: dict[str, list[dict]] = {"A": [], "B": [], "C": []}
            for ticket in response.get("serving", []):
                serving_by_service[ticket["service_code"]].append(ticket)
            for service in response.get("services", []):
                code = service["service_code"]
                panel = self.panels[code]
                current_tickets = serving_by_service.get(code, [])
                if current_tickets:
                    panel["current"].config(text="\n".join(ticket["ticket_number"] for ticket in current_tickets[:2]))
                    panel["counter"].config(text=" · ".join(ticket["counter_name"] for ticket in current_tickets[:2]))
                else:
                    panel["current"].config(text="---")
                    panel["counter"].config(text="No active call")
                panel["waiting"].config(text=str(service["waiting_count"]))
                upcoming = service.get("up_next", [])
                panel["upcoming"].config(text="   ·   ".join(upcoming) if upcoming else "—")
            self.updated_label.config(text=f"Live update · {response.get('updated_at', '')}")
        except Exception as exc:
            self.updated_label.config(text=f"Server connection error: {exc}")

    def auto_refresh(self) -> None:
        self.refresh()
        self.root.after(2500, self.auto_refresh)


def main() -> None:
    root = tk.Tk()
    DisplayApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
