"""SmartQ customer kiosk GUI."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk, messagebox
import os

from common import DEFAULT_HOST, DEFAULT_PORT, SERVICES, send_request, service_label


class KioskApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("SmartQ - Customer Kiosk")
        root.geometry("680x520")
        root.minsize(600, 460)
        root.configure(bg="#f3f6fb")

        self.host_var = tk.StringVar(value=os.environ.get("SMARTQ_HOST", DEFAULT_HOST))
        self.service_var = tk.StringVar(value=service_label("A"))

        header = tk.Frame(root, bg="#153b68", height=100)
        header.pack(fill="x")
        tk.Label(header, text="SmartQ", font=("Arial", 28, "bold"), fg="white", bg="#153b68").pack(pady=(17, 0))
        tk.Label(header, text="Take a queue ticket", font=("Arial", 11), fg="#d8e8fb", bg="#153b68").pack()

        body = tk.Frame(root, bg="#f3f6fb", padx=34, pady=26)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Select your service", font=("Arial", 17, "bold"), bg="#f3f6fb", fg="#1b2b40").pack(anchor="w", pady=(0, 12))

        self.service_combo = ttk.Combobox(body, textvariable=self.service_var, state="readonly", font=("Arial", 13), values=[service_label(code) for code in SERVICES])
        self.service_combo.pack(fill="x", ipady=8)

        self.take_button = tk.Button(body, text="GET QUEUE NUMBER", command=self.take_ticket, font=("Arial", 14, "bold"), bg="#1769aa", fg="white", activebackground="#0f568f", activeforeground="white", relief="flat", cursor="hand2", pady=14)
        self.take_button.pack(fill="x", pady=22)

        result_card = tk.Frame(body, bg="white", padx=18, pady=15, highlightbackground="#dce4ee", highlightthickness=1)
        result_card.pack(fill="both", expand=True)
        tk.Label(result_card, text="YOUR QUEUE NUMBER", font=("Arial", 10, "bold"), bg="white", fg="#6b7b8e").pack(pady=(4, 0))
        self.ticket_label = tk.Label(result_card, text="---", font=("Arial", 46, "bold"), bg="white", fg="#1769aa")
        self.ticket_label.pack(pady=4)
        self.service_label = tk.Label(result_card, text="Select a service and take a ticket", font=("Arial", 11), bg="white", fg="#42546a")
        self.service_label.pack()
        self.waiting_label = tk.Label(result_card, text="", font=("Arial", 11, "bold"), bg="white", fg="#18804a")
        self.waiting_label.pack(pady=(10, 4))

        footer = tk.Frame(root, bg="#f3f6fb", padx=34, pady=12)
        footer.pack(fill="x")
        tk.Label(footer, text="Server IP:", bg="#f3f6fb", fg="#66778a").pack(side="left")
        tk.Entry(footer, textvariable=self.host_var, width=22).pack(side="left", padx=7)
        tk.Label(footer, text=f"Port: {DEFAULT_PORT}", bg="#f3f6fb", fg="#66778a").pack(side="left")

    def take_ticket(self) -> None:
        selected = self.service_var.get().split(" - ", 1)[0]
        try:
            response = send_request(self.host_var.get().strip(), DEFAULT_PORT, {"action": "TAKE_TICKET", "service_code": selected})
            if not response.get("ok"):
                messagebox.showerror("SmartQ", response.get("error", "Unable to create ticket."))
                return
            ticket = response["ticket"]
            self.ticket_label.config(text=ticket["ticket_number"])
            self.service_label.config(text=ticket["service_name"])
            self.waiting_label.config(text=f"{response['waiting_count']} customer(s) currently waiting")
        except Exception as exc:
            messagebox.showerror("Connection error", f"Could not contact SmartQ server.\n\n{exc}")


def main() -> None:
    root = tk.Tk()
    KioskApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
