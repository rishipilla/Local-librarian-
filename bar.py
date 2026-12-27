import threading
import tkinter as tk
from tkinter import scrolledtext
import requests

API_BASE = "http://127.0.0.1:8000"


class LibrarianBar:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("Librarian")
        self.root.overrideredirect(True)          # frameless bar
        self.root.attributes("-topmost", True)     # stays above apps
        self.root.configure(bg="#0B0B0B")

        # Top-right compact pill bar
        sw = self.root.winfo_screenwidth()
        self.root.geometry(f"220x38+{sw - 240}+18")

        self.status_dot = tk.Label(self.root, text="●", fg="#22c55e", bg="#0B0B0B", font=("Segoe UI", 11))
        self.status_dot.pack(side="left", padx=(10, 4))

        self.toggle_btn = tk.Button(
            self.root,
            text="Librarian  ▲",
            command=self.toggle_drawer,
            bg="#141414",
            fg="#FFFFFF",
            activebackground="#E50914",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=10,
            cursor="hand2",
        )
        self.toggle_btn.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=5)

        self.drawer: tk.Toplevel | None = None
        self.ping_health()
        self.root.mainloop()

    def ping_health(self) -> None:
        def _check() -> None:
            try:
                r = requests.get(f"{API_BASE}/api/health", timeout=2).json()
                ok = bool(r.get("ok"))
            except Exception:
                ok = False
            self.root.after(0, lambda: self.status_dot.config(fg="#22c55e" if ok else "#ef4444"))
            self.root.after(8000, self.ping_health)

        threading.Thread(target=_check, daemon=True).start()

    def toggle_drawer(self) -> None:
        if self.drawer and self.drawer.winfo_exists():
            self.drawer.destroy()
            self.drawer = None
            self.toggle_btn.config(text="Librarian  ▲")
            return

        sw = self.root.winfo_screenwidth()
        d = tk.Toplevel(self.root)
        d.overrideredirect(True)
        d.attributes("-topmost", True)
        d.configure(bg="#0B0B0B", highlightbackground="#2a2a2a", highlightthickness=1)
        d.geometry(f"380x460+{sw - 400}+64")

        header = tk.Frame(d, bg="#121212", height=36)
        header.pack(fill="x")
        tk.Label(header, text="LIBRARIAN // OFFLINE VAULT", bg="#121212", fg="#FFFFFF", font=("Segoe UI", 9, "bold")).pack(
            side="left", padx=10, pady=8
        )
        tk.Button(header, text="✕", command=self.toggle_drawer, bg="#121212", fg="#aaa", relief="flat", cursor="hand2").pack(
            side="right", padx=8
        )

        chat = scrolledtext.ScrolledText(d, bg="#0B0B0B", fg="#F3F4F6", insertbackground="#fff", relief="flat", wrap="word", font=("Segoe UI", 9))
        chat.pack(fill="both", expand=True, padx=8, pady=8)
        chat.configure(state="disabled")

        row = tk.Frame(d, bg="#0B0B0B")
        row.pack(fill="x", padx=8, pady=(0, 8))
        entry = tk.Entry(row, bg="#161616", fg="#FFFFFF", insertbackground="#fff", relief="flat", font=("Segoe UI", 10))
        entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 6))
        entry.focus_set()

        def append(sender: str, text: str) -> None:
            chat.configure(state="normal")
            chat.insert("end", f"{sender}: {text}\n\n")
            chat.see("end")
            chat.configure(state="disabled")

        def send(_event=None) -> None:
            q = entry.get().strip()
            if not q:
                return
            entry.delete(0, "end")
            append("You", q)

            def _ask() -> None:
                try:
                    res = requests.post(f"{API_BASE}/api/ask", json={"question": q}, timeout=120).json()
                    ans = res.get("answer", "No response.")
                    srcs = res.get("sources") or []
                    if srcs:
                        tags = ", ".join(f"[{s['filename']} • p.{s['page']}]" for s in srcs[:2])
                        ans = f"{ans}\nSources: {tags}"
                except Exception as exc:
                    ans = f"Error: {exc}"
                self.root.after(0, lambda: append("Librarian", ans))

            threading.Thread(target=_ask, daemon=True).start()

        tk.Button(row, text="Ask", command=send, bg="#E50914", fg="#FFFFFF", relief="flat", padx=12, cursor="hand2").pack(side="right")
        entry.bind("<Return>", send)

        self.drawer = d
        self.toggle_btn.config(text="Librarian  ▼")


if __name__ == "__main__":
    LibrarianBar()