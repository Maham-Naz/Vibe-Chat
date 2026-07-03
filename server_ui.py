import tkinter as tk
from tkinter import scrolledtext, messagebox
from config import *
from server import VibeChatServer

class ServerGUI:
    """
    Tkinter-based server control panel.
    Lets the admin start/stop the server, see logs, and broadcast messages.
    """

    def __init__(self, root: tk.Tk):
        self.root   = root
        self.server = None
        self._build_ui()

    def _build_ui(self):
        self.root.title("VibeChat — Server Dashboard")
        self.root.geometry("700x540")
        self.root.configure(bg="#f4f7fb")
        self.root.resizable(False, False)

        # ── Title bar ────────────────────────────────────────────
        title_frame = tk.Frame(self.root, bg="#e2e8f0")
        title_frame.pack(fill="x")

        tk.Label(title_frame, text="⚡ VIBECHAT SERVER",
                 font=("Courier New", 18, "bold"),
                 fg="#0284c7", bg="#e2e8f0",
                 pady=10).pack()

        # ── Status strip ─────────────────────────────────────────
        self.status_var = tk.StringVar(value="● OFFLINE")
        status_lbl = tk.Label(self.root, textvariable=self.status_var,
                              font=("Courier New", 11, "bold"),
                              fg="#e11d48", bg="#f4f7fb")
        status_lbl.pack(pady=(6, 0))
        self.status_lbl = status_lbl

        # ── Log panel ────────────────────────────────────────────
        log_frame = tk.Frame(self.root, bg="#f4f7fb")
        log_frame.pack(fill="both", expand=True, padx=12, pady=8)

        tk.Label(log_frame, text="Server Logs",
                 font=("Courier New", 9), fg="#64748b", bg="#f4f7fb").pack(anchor="w")

        self.log_box = scrolledtext.ScrolledText(
            log_frame,
            state="disabled",
            height=18,
            font=("Courier New", 9),
            bg="#ffffff",
            fg="#0f172a",
            insertbackground="#0f172a",
            relief="flat",
            borderwidth=1
        )
        self.log_box.pack(fill="both", expand=True)

        # ── Broadcast bar ────────────────────────────────────────
        bc_frame = tk.Frame(self.root, bg="#f4f7fb")
        bc_frame.pack(fill="x", padx=12, pady=(0, 6))

        tk.Label(bc_frame, text="Broadcast:",
                 font=("Courier New", 9), fg="#64748b", bg="#f4f7fb").pack(side="left")

        self.bc_entry = tk.Entry(bc_frame,
                                 font=("Courier New", 9),
                                 bg="#ffffff", fg="#0f172a",
                                 insertbackground="#0f172a",
                                 relief="flat")
        self.bc_entry.pack(side="left", fill="x", expand=True, padx=(6, 6))
        self.bc_entry.bind("<Return>", lambda e: self._broadcast_msg())

        tk.Button(bc_frame, text="Send",
                  font=("Courier New", 9, "bold"),
                  bg="#0ea5e9", fg="#ffffff",
                  relief="flat", cursor="hand2",
                  command=self._broadcast_msg).pack(side="left")

        # ── Control buttons ──────────────────────────────────────
        btn_frame = tk.Frame(self.root, bg="#f4f7fb")
        btn_frame.pack(pady=8)

        self.start_btn = tk.Button(btn_frame, text="▶  START SERVER",
                                   font=("Courier New", 10, "bold"),
                                   bg="#0ea5e9", fg="#ffffff",
                                   relief="flat", cursor="hand2",
                                   padx=16, pady=6,
                                   command=self._start_server)
        self.start_btn.pack(side="left", padx=8)

        self.stop_btn = tk.Button(btn_frame, text="■  STOP SERVER",
                                  font=("Courier New", 10, "bold"),
                                  bg="#f43f5e", fg="#ffffff",
                                  relief="flat", cursor="hand2",
                                  padx=16, pady=6,
                                  state="disabled",
                                  command=self._stop_server)
        self.stop_btn.pack(side="left", padx=8)

        # ── Footer ───────────────────────────────────────────────
        tk.Label(self.root,
                 text=f"Listening on  {SERVER_HOST}:{SERVER_PORT}  |  "
                      f"Voice:{VOICE_PORT}  |  Video:{VIDEO_PORT}  |  "
                      f"Max clients: {MAX_CLIENTS}",
                 font=("Courier New", 8), fg="#94a3b8", bg="#f4f7fb"
                 ).pack(pady=(0, 6))

    def _append_log(self, line: str):
        def _do():
            self.log_box.config(state="normal")
            self.log_box.insert("end", line + "\n")
            self.log_box.see("end")
            self.log_box.config(state="disabled")
        self.root.after(0, _do)

    def _start_server(self):
        self.server = VibeChatServer(log_callback=self._append_log)
        try:
            self.server.start()
        except OSError as e:
            messagebox.showerror("Error", f"Cannot start server:\n{e}")
            return

        self.status_var.set("● ONLINE")
        self.status_lbl.config(fg="#0284c7")
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")

    def _stop_server(self):
        if self.server:
            self.server.stop()
            self.server = None

        self.status_var.set("● OFFLINE")
        self.status_lbl.config(fg="#e11d48")
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")

    def _broadcast_msg(self):
        if not self.server:
            messagebox.showwarning("Warning", "Server is not running.")
            return
        text = self.bc_entry.get().strip()
        if not text:
            return
        self.server.broadcast({"type": "system",
                                "msg": f"[SERVER] {text}"})
        self._append_log(f"[BROADCAST] {text}")
        self.bc_entry.delete(0, "end")
