"""SmartQ staff counter dashboard."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk, messagebox
import os

from common import DEFAULT_HOST, DEFAULT_PORT, SERVICES, send_request, service_label


class StaffApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("SmartQ - Staff Dashboard")
        root.geometry("850x650")
        root.minsize(720, 560)
        root.configure(bg="#f3f6fb")

        self.host_var = tk.StringVar(value=os.environ.get("SMARTQ_HOST", DEFAULT_HOST))
        self.service_var = tk.StringVar(value=service_label("A"))
        self.counter_var = tk.StringVar(value="Counter 1")

        header = tk.Frame(root, bg="#153b68", padx=22, pady=18)
        header.pack(fill="x")
        tk.Label(header, text="SmartQ Staff Dashboard", font=("Arial", 22, "bold"), bg="#153b68", fg="white").pack(anchor="w")
        tk.Label(header, text="Manage customer queue and counter activity", font=("Arial", 10), bg="#153b68", fg="#d8e8fb").pack(anchor="w", pady=(4, 0))

        controls = tk.Frame(root, bg="#f3f6fb", padx=22, pady=16)
        controls.pack(fill="x")
        tk.Label(controls, text="Service", bg="#f3f6fb", fg="#273b52", font=("Arial", 10, "bold")).grid(row=0, column=0, sticky="w")
        self.service_combo = ttk.Combobox(controls, textvariable=self.service_var, state="readonly", values=[service_label(code) for code in SERVICES], width=25)
        self.service_combo.grid(row=1, column=0, padx=(0, 16), pady=6, sticky="ew")
        tk.Label(controls, text="Counter", bg="#f3f6fb", fg="#273b52", font=("Arial", 10, "bold")).grid(row=0, column=1, sticky="w")
        ttk.Combobox(controls, textvariable=self.counter_var, state="readonly", values=["Counter 1", "Counter 2", "Counter 3"], width=18).grid(row=1, column=1, padx=(0, 16), pady=6, sticky="ew")
        tk.Label(controls, text="Server IP", bg="#f3f6fb", fg="#273b52", font=("Arial", 10, "bold")).grid(row=0, column=2, sticky="w")
        tk.Entry(controls, textvariable=self.host_var, width=18).grid(row=1, column=2, pady=6, sticky="ew")
        controls.columnconfigure(0, weight=2)
        controls.columnconfigure(1, weight=1)
        controls.columnconfigure(2, weight=1)

        current_card = tk.Frame(root, bg="white", padx=20, pady=15, highlightbackground="#dce4ee", highlightthickness=1)
        current_card.pack(fill="x", padx=22, pady=(0, 14))
        tk.Label(current_card, text="NOW SERVING", font=("Arial", 10, "bold"), bg="white", fg="#6b7b8e").pack()
        self.current_label = tk.Label(current_card, text="---", font=("Arial", 38, "bold"), bg="white", fg="#1769aa")
        self.current_label.pack(pady=2)
        self.current_service_label = tk.Label(current_card, text="No active customer", font=("Arial", 10), bg="white", fg="#53657a")
        self.current_service_label.pack()

        actions = tk.Frame(root, bg="#f3f6fb", padx=22)
        actions.pack(fill="x", pady=(0, 14))
        self._action_button(actions, "CALL NEXT", self.call_next, "#1769aa").pack(side="left", fill="x", expand=True, padx=(0, 6))
        self._action_button(actions, "RECALL", self.recall, "#53657a").pack(side="left", fill="x", expand=True, padx=6)
        self._action_button(actions, "COMPLETE", self.complete, "#18804a").pack(side="left", fill="x", expand=True, padx=6)
        self._action_button(actions, "SKIP", self.skip, "#b45309").pack(side="left", fill="x", expand=True, padx=(6, 0))

        queue_frame = tk.Frame(root, bg="white", padx=16, pady=12, highlightbackground="#dce4ee", highlightthickness=1)
        queue_frame.pack(fill="both", expand=True, padx=22, pady=(0, 14))
        top = tk.Frame(queue_frame, bg="white")
        top.pack(fill="x")
        tk.Label(top, text="Waiting Queue", font=("Arial", 14, "bold"), bg="white", fg="#1b2b40").pack(side="left")
        self.waiting_count_label = tk.Label(top, text="0 waiting", font=("Arial", 10, "bold"), bg="white", fg="#18804a")
        self.waiting_count_label.pack(side="right")

        self.tree = ttk.Treeview(queue_frame, columns=("ticket", "status", "created"), show="headings", height=10)
        self.tree.heading("ticket", text="Ticket Number")
        self.tree.heading("status", text="Status")
        self.tree.heading("created", text="Created At")
        self.tree.column("ticket", width=180, anchor="center")
        self.tree.column("status", width=150, anchor="center")
        self.tree.column("created", width=260, anchor="center")
        self.tree.pack(fill="both", expand=True, pady=(10, 0))

        bottom = tk.Frame(root, bg="#f3f6fb", padx=22, pady=12)
        bottom.pack(fill="x")
        self.status_label = tk.Label(bottom, text="Ready", bg="#f3f6fb", fg="#66778a")
        self.status_label.pack(side="left")
        tk.Button(bottom, text="Refresh", command=self.refresh, relief="flat", bg="#dce8f4", fg="#153b68", padx=14, pady=6).pack(side="right")

        self.service_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.refresh()
        self.root.after(4000, self.auto_refresh)

    @staticmethod
    def _action_button(parent: tk.Widget, text: str, command, color: str) -> tk.Button:
        return tk.Button(parent, text=text, command=command, bg=color, fg="white", activebackground=color, activeforeground="white", font=("Arial", 10, "bold"), relief="flat", cursor="hand2", pady=12)

    def selected_service(self) -> str:
        return self.service_var.get().split(" - ", 1)[0]

    def request(self, action: str) -> dict:
        return send_request(self.host_var.get().strip(), DEFAULT_PORT, {
            "action": action,
            "service_code": self.selected_service(),
            "counter_name": self.counter_var.get(),
        })

    def refresh(self) -> None:
        try:
            response = self.request("GET_QUEUE")
            if not response.get("ok"):
                self.status_label.config(text=response.get("error", "Refresh failed"))
                return
            current = response.get("current")
            self.current_label.config(text=current["ticket_number"] if current else "---")
            self.current_service_label.config(text=f"{self.counter_var.get()} · {current['service_name']}" if current else f"{self.counter_var.get()} · No active customer")
            self.waiting_count_label.config(text=f"{response['waiting_count']} waiting")
            for item in self.tree.get_children():
                self.tree.delete(item)
            for ticket in response.get("waiting", []):
                self.tree.insert("", "end", values=(ticket["ticket_number"], ticket["status"], ticket["created_at"]))
            self.status_label.config(text=f"Connected · {response['service_name']}")
        except Exception as exc:
            self.status_label.config(text=f"Connection error: {exc}")

    def run_action(self, action: str, success_prefix: str) -> None:
        try:
            response = self.request(action)
            if not response.get("ok"):
                messagebox.showwarning("SmartQ", response.get("error", "Action failed."))
                self.refresh()
                return
            ticket = response.get("ticket", {})
            self.status_label.config(text=f"{success_prefix}: {ticket.get('ticket_number', '')}")
            self.refresh()
        except Exception as exc:
            messagebox.showerror("Connection error", f"Could not contact SmartQ server.\n\n{exc}")

    def call_next(self) -> None:
        self.run_action("CALL_NEXT", "Called")

    def recall(self) -> None:
        self.run_action("RECALL", "Recalled")

    def complete(self) -> None:
        self.run_action("COMPLETE", "Completed")

    def skip(self) -> None:
        self.run_action("SKIP", "Skipped")

    def auto_refresh(self) -> None:
        self.refresh()
        self.root.after(4000, self.auto_refresh)


def main() -> None:
    root = tk.Tk()
    StaffApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
