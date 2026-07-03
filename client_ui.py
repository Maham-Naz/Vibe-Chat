import tkinter as tk
from tkinter import filedialog, scrolledtext, messagebox, simpledialog, ttk
import os
import cv2
try:
    from PIL import Image, ImageTk
except ImportError:
    pass

from config import *
from utils import get_timestamp, send_json
from client import VibeChatClient

# ─────────────────────────────────────────────
# SECTION 5 — CLIENT GUI (Tkinter)
# ─────────────────────────────────────────────

class ClientGUI:
    """
    Full-featured Tkinter GUI for VibeChat client.
    Matches the server's dark cyberpunk aesthetic.
    """

    def __init__(self, root: tk.Tk):
        self.root   = root
        self.client = VibeChatClient(
            log_callback=self._append_log,
            status_callback=self._set_status,
            user_list_callback=self._refresh_users,
            call_request_callback=self._on_incoming_call
        )
        self.users: list[dict] = []   # [{id, username}, …]

        # Hook group callbacks
        self.client.group_list_callback        = self._refresh_groups
        self.client.group_members_callback     = self._refresh_group_members
        self.client.group_call_invite_callback = self._on_group_call_invite

        # Hook call UI callbacks
        self.client.call_started_callback      = self._on_call_started
        self.client.call_ended_callback        = self._on_call_ended
        self.client.local_video_callback       = self._on_local_video
        self.client.remote_video_callback      = self._on_remote_video

        # Call UI State
        self.call_window = None
        self.call_main_vid_lbl = None
        self.call_pip_vid_lbl = None
        self.call_is_video = False

        self.chat_images = []  # Keep references to prevent GC

        # Per-conversation history: key = "dm_{id}" or "group_{gid}" or "broadcast"
        # Each entry: list of (sender_name, text, is_me, photo, timestamp)
        self.chat_history: dict = {}
        self.active_convo: str  = "broadcast"  # Currently visible conversation

        self.client.file_received_callback = self._on_file_received
        self.client.chat_message_callback   = self._on_chat_message_received

        self._build_ui()

    # ── UI Construction ──────────────────────────────────────────

    def _build_ui(self):
        self.root.title("VibeChat — Client")
        self.root.geometry("800x600")
        self.root.minsize(700, 500)
        self.root.configure(bg="#f4f7fb")
        self.root.resizable(True, True)

        # ── Title bar ────────────────────────────────────────────
        title_frame = tk.Frame(self.root, bg="#e2e8f0")
        title_frame.pack(fill="x")

        tk.Label(title_frame, text="⚡ VIBECHAT",
                 font=("Courier New", 18, "bold"),
                 fg="#0284c7", bg="#e2e8f0",
                 pady=10).pack()

        # ── Status strip ─────────────────────────────────────────
        self.status_var = tk.StringVar(value="● OFFLINE")
        self.status_lbl = tk.Label(
            self.root, textvariable=self.status_var,
            font=("Courier New", 11, "bold"),
            fg="#e11d48", bg="#f4f7fb"
        )
        self.status_lbl.pack(pady=(4, 0))

        # ── Main area (chat + sidebar) ───────────────────────────
        main = tk.Frame(self.root, bg="#f4f7fb")
        main.pack(fill="both", expand=True, padx=10, pady=6)

        # Chat area
        chat_frame = tk.Frame(main, bg="#f0f4f8")
        chat_frame.pack(side="left", fill="both", expand=True)

        # Conversation header
        self.convo_header_var = tk.StringVar(value="💬  Broadcast")
        tk.Label(
            chat_frame, textvariable=self.convo_header_var,
            font=("Courier New", 10, "bold"), fg="#0284c7", bg="#e2e8f0",
            anchor="w", padx=10, pady=6
        ).pack(fill="x")

        # Bubble canvas
        canvas_frame = tk.Frame(chat_frame, bg="#f0f4f8")
        canvas_frame.pack(fill="both", expand=True)

        self.chat_canvas = tk.Canvas(canvas_frame, bg="#f0f4f8",
                                     highlightthickness=0, bd=0)
        chat_vsb = ttk.Scrollbar(canvas_frame, orient="vertical",
                                  command=self.chat_canvas.yview)
        self.chat_canvas.configure(yscrollcommand=chat_vsb.set)
        chat_vsb.pack(side="right", fill="y")
        self.chat_canvas.pack(side="left", fill="both", expand=True)

        # Inner frame that holds the bubble widgets
        self.bubble_frame = tk.Frame(self.chat_canvas, bg="#f0f4f8")
        self._bubble_window = self.chat_canvas.create_window(
            (0, 0), window=self.bubble_frame, anchor="nw"
        )

        # Keep inner frame width == canvas width
        def _on_canvas_resize(event):
            self.chat_canvas.itemconfig(self._bubble_window, width=event.width)
        self.chat_canvas.bind("<Configure>", _on_canvas_resize)

        # Update scroll region whenever bubble_frame grows
        def _on_frame_resize(event):
            self.chat_canvas.configure(
                scrollregion=self.chat_canvas.bbox("all")
            )
        self.bubble_frame.bind("<Configure>", _on_frame_resize)

        # Mouse-wheel scroll
        def _on_mousewheel(event):
            self.chat_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        self.chat_canvas.bind_all("<MouseWheel>", _on_mousewheel)

        # Sidebar Notebook (users + group)
        side = tk.Frame(main, bg="#f4f7fb", width=200)
        side.pack(side="right", fill="y", padx=(8, 0))
        side.pack_propagate(False)

        notebook = ttk.Notebook(side)
        notebook.pack(fill="both", expand=True)

        # Tab 1: Direct Messaging
        tab_dm = tk.Frame(notebook, bg="#f4f7fb")
        notebook.add(tab_dm, text="Direct")

        tk.Label(tab_dm, text="Online Users",
                 font=("Courier New", 9), fg="#64748b", bg="#f4f7fb"
                 ).pack(anchor="w", pady=(4, 0))

        self.user_listbox = tk.Listbox(
            tab_dm,
            font=("Courier New", 9),
            bg="#ffffff", fg="#0f172a",
            selectbackground="#cbd5e1",
            relief="flat", borderwidth=1,
            height=12
        )
        self.user_listbox.pack(fill="x")
        self.user_listbox.bind("<<ListboxSelect>>", self._on_user_select)

        tk.Label(tab_dm, text="DM Target ID:",
                 font=("Courier New", 8), fg="#64748b", bg="#f4f7fb"
                 ).pack(anchor="w", pady=(6, 0))

        self.dm_id_var = tk.StringVar(value="all")
        tk.Entry(tab_dm,
                 textvariable=self.dm_id_var,
                 font=("Courier New", 9),
                 bg="#ffffff", fg="#0f172a",
                 insertbackground="#0f172a",
                 relief="flat", width=10
                 ).pack(anchor="w")

        tk.Label(tab_dm, text="('all' or numeric ID)",
                 font=("Courier New", 7), fg="#94a3b8", bg="#f4f7fb"
                 ).pack(anchor="w")

        # Call buttons
        for label, cmd in [
            ("🎙  Voice Call",        self._voice_call),
            ("📷  Video Call",        self._video_call),
            ("📞  End Call",          self._end_call),
            ("📎  Send File",         self._send_file_dialog),
            ("↻  Refresh",           self._refresh_user_list),
        ]:
            tk.Button(
                tab_dm, text=label,
                font=("Courier New", 9, "bold"),
                bg="#0ea5e9", fg="#ffffff",
                relief="flat", cursor="hand2",
                anchor="w", padx=8,
                command=cmd
            ).pack(fill="x", pady=2)

        # Tab 2: Group
        tab_group = tk.Frame(notebook, bg="#f4f7fb")
        notebook.add(tab_group, text="Group")

        # Current group indicator
        self.group_var = tk.StringVar(value="No group")
        tk.Label(tab_group, textvariable=self.group_var,
                 font=("Courier New", 8, "italic"),
                 fg="#0284c7", bg="#f4f7fb", wraplength=170
                 ).pack(anchor="w", pady=(8, 4))

        for label, cmd in [
            ("👥  Create Group",       self._create_group),
            ("🔍  Browse Groups",      self._browse_groups),
            ("➕  Join Group",         self._join_group),
            ("🚪  Leave Group",        self._leave_group),
            ("💬  Group Message",      self._send_group_message),
            ("🎙  Group Voice",        self._group_voice_call),
            ("📷  Group Video",        self._group_video_call),
            ("📵  End Group Call",     self._end_group_call),
            ("📎  Send Group File",    lambda: self._send_file_dialog(is_group=True)),
        ]:
            tk.Button(
                tab_group, text=label,
                font=("Courier New", 9, "bold"),
                bg="#cbd5e1", fg="#0f172a",
                relief="flat", cursor="hand2",
                anchor="w", padx=8,
                command=cmd
            ).pack(fill="x", pady=1)

        # Group members listbox
        tk.Label(tab_group, text="Group Members:",
                 font=("Courier New", 8), fg="#64748b", bg="#f4f7fb"
                 ).pack(anchor="w", pady=(4, 0))

        self.group_listbox = tk.Listbox(
            tab_group, font=("Courier New", 8),
            bg="#ffffff", fg="#0f172a",
            selectbackground="#cbd5e1",
            relief="flat", borderwidth=1,
            height=7
        )
        self.group_listbox.pack(fill="x")
        self.group_listbox.bind("<<ListboxSelect>>", self._on_group_select)

        # ── Message input bar ─────────────────────────────────────
        input_frame = tk.Frame(self.root, bg="#f4f7fb")
        input_frame.pack(fill="x", padx=10, pady=(0, 6))

        # Add radio buttons for send mode
        mode_frame = tk.Frame(input_frame, bg="#f4f7fb")
        mode_frame.pack(side="top", fill="x", pady=(0, 2))
        
        self.send_mode_var = tk.StringVar(value="dm")
        
        tk.Radiobutton(mode_frame, text="Direct Message", variable=self.send_mode_var, value="dm", bg="#f4f7fb", font=("Courier New", 8)).pack(side="left")
        tk.Radiobutton(mode_frame, text="Group Message", variable=self.send_mode_var, value="group", bg="#f4f7fb", font=("Courier New", 8)).pack(side="left")

        self.msg_entry = tk.Entry(
            input_frame,
            font=("Courier New", 10),
            bg="#ffffff", fg="#0f172a",
            insertbackground="#0f172a",
            relief="flat"
        )
        self.msg_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.msg_entry.bind("<Return>", lambda e: self._send_message())

        tk.Button(
            input_frame, text="Send",
            font=("Courier New", 9, "bold"),
            bg="#0ea5e9", fg="#ffffff",
            relief="flat", cursor="hand2",
            command=self._send_message
        ).pack(side="left")

        # ── Connect / Disconnect buttons ──────────────────────────
        btn_frame = tk.Frame(self.root, bg="#f4f7fb")
        btn_frame.pack(pady=6)

        self.connect_btn = tk.Button(
            btn_frame, text="▶  CONNECT",
            font=("Courier New", 10, "bold"),
            bg="#0ea5e9", fg="#ffffff",
            relief="flat", cursor="hand2",
            padx=16, pady=6,
            command=self._connect
        )
        self.connect_btn.pack(side="left", padx=8)

        self.disconnect_btn = tk.Button(
            btn_frame, text="■  DISCONNECT",
            font=("Courier New", 10, "bold"),
            bg="#f43f5e", fg="#ffffff",
            relief="flat", cursor="hand2",
            padx=16, pady=6,
            state="disabled",
            command=self._disconnect
        )
        self.disconnect_btn.pack(side="left", padx=8)

        # ── Footer ───────────────────────────────────────────────
        tk.Label(
            self.root,
            text=f"Server: {SERVER_HOST}:{SERVER_PORT}  |  "
                 f"Voice:{VOICE_PORT}  |  Video:{VIDEO_PORT}",
            font=("Courier New", 8), fg="#94a3b8", bg="#f4f7fb"
        ).pack(pady=(0, 4))

    # ── GUI Callbacks ─────────────────────────────────────────────

    # ── Bubble Chat Helpers ───────────────────────────────────────

    def _ensure_convo(self, key: str):
        if key not in self.chat_history:
            self.chat_history[key] = []

    def _switch_convo(self, key: str, title: str):
        """Switch the visible conversation and rebuild the bubble view."""
        self._ensure_convo(key)
        self.active_convo = key
        self.convo_header_var.set(title)
        self._rebuild_chat()

    def _rebuild_chat(self):
        """Clear and re-draw all bubbles for the active conversation."""
        for w in self.bubble_frame.winfo_children():
            w.destroy()
        self.chat_images.clear()
        for entry in self.chat_history.get(self.active_convo, []):
            self._render_bubble(*entry)
        # Scroll to bottom
        self.chat_canvas.update_idletasks()
        self.chat_canvas.yview_moveto(1.0)

    def _render_bubble(self, sender: str, text: str, is_me: bool,
                        photo=None, timestamp: str = ""):
        """Add one chat bubble widget to bubble_frame."""
        BG_ME    = "#0ea5e9"   # blue  – sent
        BG_OTHER = "#e2e8f0"   # grey  – received
        FG_ME    = "#ffffff"
        FG_OTHER = "#0f172a"

        side   = "right" if is_me else "left"
        bg     = BG_ME  if is_me else BG_OTHER
        fg     = FG_ME  if is_me else FG_OTHER
        anchor = "e"    if is_me else "w"
        pad_l  = 60     if is_me else 6
        pad_r  = 6      if is_me else 60

        row = tk.Frame(self.bubble_frame, bg="#f0f4f8")
        row.pack(fill="x", padx=4, pady=2)

        bubble = tk.Frame(row, bg=bg, padx=10, pady=6)

        if not is_me and sender:
            tk.Label(bubble, text=sender, font=("Courier New", 7, "bold"),
                     fg="#64748b", bg=bg).pack(anchor="w")

        if photo:
            self.chat_images.append(photo)
            img_lbl = tk.Label(bubble, image=photo, bg=bg)
            img_lbl.pack(anchor="w")

        if text:
            tk.Label(
                bubble, text=text,
                font=("Courier New", 9),
                fg=fg, bg=bg,
                wraplength=320, justify="left" if not is_me else "right",
                anchor="w"
            ).pack(anchor="w" if not is_me else "e")

        if timestamp:
            tk.Label(bubble, text=timestamp, font=("Courier New", 7),
                     fg="#94a3b8" if is_me else "#94a3b8", bg=bg
                     ).pack(anchor="e" if is_me else "w")

        bubble.pack(in_=row, side=side, anchor=anchor,
                    padx=(pad_l, pad_r))

    def _post_message(self, convo_key: str, sender: str, text: str,
                       is_me: bool, photo=None, timestamp: str = "",
                       title: str = ""):
        """Thread-safe: store message and re-render if this convo is active."""
        self._ensure_convo(convo_key)
        self.chat_history[convo_key].append(
            (sender, text, is_me, photo, timestamp or get_timestamp())
        )
        if self.active_convo == convo_key:
            def _do():
                self._render_bubble(sender, text, is_me, photo,
                                    timestamp or get_timestamp())
                self.chat_canvas.update_idletasks()
                self.chat_canvas.yview_moveto(1.0)
            self.root.after(0, _do)

    def _append_log(self, line: str, photo=None):
        """Legacy shim: system/unknown messages go to broadcast."""
        self._post_message("broadcast", "System", line, False, photo)
        # Make broadcast visible if nothing else is active
        def _maybe_switch():
            if self.active_convo == "broadcast":
                self.chat_canvas.update_idletasks()
                self.chat_canvas.yview_moveto(1.0)
        self.root.after(0, _maybe_switch)

    def _set_status(self, status: str):
        def _do():
            self.status_var.set(f"● {status}")
            online = status == "ONLINE"
            self.status_lbl.config(fg="#0284c7" if online else "#e11d48")
            self.connect_btn.config(state="disabled" if online else "normal")
            self.disconnect_btn.config(state="normal" if online else "disabled")
        self.root.after(0, _do)

    def _refresh_users(self, users: list):
        """Populate the user listbox from a user_list packet."""
        self.users = users
        def _do():
            self.user_listbox.delete(0, "end")
            for u in users:
                marker = " ← you" if u["id"] == self.client.client_id else ""
                self.user_listbox.insert(
                    "end", f"[{u['id']}] {u['username']}{marker}"
                )
        self.root.after(0, _do)

    def _on_user_select(self, event):
        if hasattr(self, 'send_mode_var'):
            self.send_mode_var.set("dm")
        sel = self.user_listbox.curselection()
        if sel:
            user_str = self.user_listbox.get(sel[0])
            import re
            m = re.match(r"^\[(\d+)\]", user_str)
            if m:
                uid = m.group(1)
                self.dm_id_var.set(uid)
                # Find username for header
                uname = next(
                    (u["username"] for u in self.users
                     if str(u["id"]) == uid), f"User {uid}"
                )
                self.root.after(0, lambda: self._switch_convo(
                    f"dm_{uid}", f"💬  {uname}"
                ))

    def _on_group_select(self, event):
        if self.client.group_id and hasattr(self, 'send_mode_var'):
            self.send_mode_var.set("group")
            gid = str(self.client.group_id)
            self.root.after(0, lambda: self._switch_convo(
                f"group_{gid}", f"👥  Group {gid}"
            ))

    def _on_incoming_call(self, pkt: dict):
        """Show a dialog when another client calls us."""
        from_id   = pkt.get("from_id")
        from_name = pkt.get("from_name", "?")
        call_type = pkt.get("call_type", "voice")

        def _ask():
            answer = messagebox.askyesno(
                "Incoming Call",
                f"{from_name} is calling you ({call_type}).\nAccept?"
            )
            self.client.respond_call(from_id, call_type, answer)
            if answer:
                if call_type == "voice":
                    self.client._start_voice_call()
                else:
                    self.client._start_video_call()

        self.root.after(0, _ask)

    # ── Action Handlers ───────────────────────────────────────────

    def _connect(self):
        host = simpledialog.askstring(
            "Server IP", "Enter server IP address:",
            parent=self.root, initialvalue=SERVER_HOST
        )
        if not host:
            return
        username = simpledialog.askstring(
            "Username", "Choose your username:",
            parent=self.root
        )
        if not username or not username.strip():
            return
        if not self.client.connect(host, SERVER_PORT, username.strip()):
            messagebox.showerror("Error", "Could not connect to server.")

    def _disconnect(self):
        self.client.disconnect()

    def _send_message(self):
        if getattr(self, 'send_mode_var', None) and self.send_mode_var.get() == 'group' and self.client.group_id:
            self._send_group_message()
            return

        text = self.msg_entry.get().strip()
        if not text:
            return
        to = self.dm_id_var.get().strip() or "all"
        try:
            to_int = int(to)
            convo_key = f"dm_{to_int}"
        except ValueError:
            to_int = "all"
            convo_key = "broadcast"
        self.client.send_message(text, to=to_int)
        self._post_message(convo_key, "You", text, True,
                            timestamp=get_timestamp())
        self.msg_entry.delete(0, "end")
        # Make sure we're showing the right convo
        if self.active_convo != convo_key:
            uname = next(
                (u["username"] for u in self.users
                 if str(u["id"]) == str(to_int)), f"User {to_int}"
            ) if to_int != "all" else "Broadcast"
            header = f"💬  {uname}" if to_int != "all" else "💬  Broadcast"
            self.root.after(0, lambda: self._switch_convo(convo_key, header))

    def _send_file_dialog(self, is_group=False):
        if not self.client.connected:
            messagebox.showwarning("Not connected", "Connect to the server first.")
            return
        path = filedialog.askopenfilename(
            title="Select file to send",
            filetypes=[
                ("All Files", "*.*"),
                ("Images", "*.jpg *.jpeg *.png"),
                ("Videos", "*.mp4 *.avi *.mov *.mkv"),
                ("Documents", "*.pdf *.docx *.txt")
            ]
        )
        if path:
            self._show_file_preview(path, is_group)

    def _show_file_preview(self, filepath: str, is_group: bool = False):
        """Show a preview dialog before sending."""
        win = tk.Toplevel(self.root)
        win.title("Preview File")
        win.geometry("350x450")
        win.configure(bg="#f4f7fb")
        win.resizable(False, False)
        
        filename = os.path.basename(filepath)
        tk.Label(win, text="Send File?", font=("Courier New", 12, "bold"), fg="#0f172a", bg="#f4f7fb").pack(pady=10)
        tk.Label(win, text=filename, font=("Courier New", 9), fg="#64748b", bg="#f4f7fb", wraplength=300).pack(pady=5)
        
        # Thumbnail rendering
        preview_lbl = tk.Label(win, bg="#cbd5e1", width=250, height=200)
        preview_lbl.pack(pady=10)
        
        photo = self._generate_thumbnail(filepath, 250, 200)
        if photo:
            preview_lbl.config(image=photo, width=photo.width(), height=photo.height())
            preview_lbl.image = photo  # keep ref
        else:
            preview_lbl.config(text="📄 File\nPreview not available", font=("Courier New", 12))
            
        def _on_send():
            ts = get_timestamp()
            if is_group:
                if not self.client.group_id:
                    messagebox.showinfo("No Group", "Join a group first.")
                    return
                gid = str(self.client.group_id)
                convo_key = f"group_{gid}"
                self.client.send_group_file(filepath)
            else:
                to = self.dm_id_var.get().strip() or "all"
                try:
                    to = int(to)
                    convo_key = f"dm_{to}"
                except ValueError:
                    to = "all"
                    convo_key = "broadcast"
                self.client.send_file(filepath, to=to)

            # Generate thumbnail in main thread (Tkinter images must be created here)
            chat_photo = self._generate_thumbnail(filepath, 200, 200)
            caption = f"📎 {filename}"
            self._post_message(convo_key, "You", caption, True,
                               photo=chat_photo, timestamp=ts)
            win.destroy()
            
        def _on_cancel():
            win.destroy()
            
        btn_frame = tk.Frame(win, bg="#f4f7fb")
        btn_frame.pack(side="bottom", pady=20)
        
        tk.Button(btn_frame, text="Cancel", font=("Courier New", 9, "bold"), bg="#f43f5e", fg="#ffffff", cursor="hand2", width=10, command=_on_cancel).pack(side="left", padx=10)
        tk.Button(btn_frame, text="Send", font=("Courier New", 9, "bold"), bg="#0ea5e9", fg="#ffffff", cursor="hand2", width=10, command=_on_send).pack(side="left", padx=10)

    def _generate_thumbnail(self, filepath: str, max_w: int, max_h: int):
        """Generate a Tkinter PhotoImage thumbnail for an image or video."""
        ext = os.path.splitext(filepath)[1].lower()
        try:
            if ext in (".jpg", ".jpeg", ".png"):
                img = Image.open(filepath)
                img.thumbnail((max_w, max_h))
                return ImageTk.PhotoImage(img)
            elif ext in (".mp4", ".avi", ".mov", ".mkv"):
                cap = cv2.VideoCapture(filepath)
                ret, frame = cap.read()
                cap.release()
                if ret:
                    frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    img = Image.fromarray(frame_rgb)
                    img.thumbnail((max_w, max_h))
                    return ImageTk.PhotoImage(img)
        except Exception as e:
            print(f"Thumbnail error: {e}")
        return None

    def _on_file_received(self, sender_name: str, filepath: str, timestamp: str, is_group: bool):
        """Callback from client.py when a file is saved locally — shows thumbnail bubble."""
        filename = os.path.basename(filepath)
        caption  = f"📎 {filename}"

        # Resolve the conversation key from sender name or group flag
        if is_group and self.client.group_id:
            convo_key = f"group_{self.client.group_id}"
        else:
            # Try to match sender_name back to a user id
            uid = next(
                (str(u["id"]) for u in self.users
                 if u["username"] in sender_name), None
            )
            convo_key = f"dm_{uid}" if uid else "broadcast"

        def _do():
            photo = self._generate_thumbnail(filepath, 200, 200)
            self._post_message(convo_key, sender_name, caption, False,
                               photo=photo, timestamp=timestamp)
        self.root.after(0, _do)

    def _voice_call(self):
        target = self._get_call_target()
        if target is not None:
            self.client.request_call(target, "voice")

    def _video_call(self):
        target = self._get_call_target()
        if target is not None:
            self.client.request_call(target, "video")

    def _end_call(self):
        self.client.end_call()
        self._append_log(f"[{get_timestamp()}] Call ended.")

    def _get_call_target(self):
        """Read target client ID from DM field or ask via dialog."""
        val = self.dm_id_var.get().strip()
        try:
            tid = int(val)
            return tid
        except ValueError:
            pass
        val = simpledialog.askstring(
            "Call Target", "Enter target client ID:",
            parent=self.root
        )
        try:
            return int(val)
        except (TypeError, ValueError):
            messagebox.showwarning("Invalid ID", "Please enter a valid numeric client ID.")
            return None

    def _refresh_user_list(self):
        if self.client.connected:
            send_json(self.client.sock, {"type": "list_users"})

    # ── Group GUI Callbacks ───────────────────────────────────────

    def _refresh_groups(self, groups: list):
        """Called when server sends a group_list packet."""
        def _do():
            win = tk.Toplevel(self.root)
            win.title("Available Groups")
            win.configure(bg="#f4f7fb")
            win.geometry("300x250")

            tk.Label(win, text="Active Groups",
                     font=("Courier New", 11, "bold"),
                     fg="#0284c7", bg="#f4f7fb").pack(pady=6)

            lb = tk.Listbox(win, font=("Courier New", 10),
                            bg="#ffffff", fg="#0f172a",
                            relief="flat", height=10)
            lb.pack(fill="both", expand=True, padx=10)

            group_ids = []
            for g in groups:
                gid = g.get("id")
                gname = g.get("name", "Unknown")
                count = g.get("member_count", 0)
                group_ids.append(gid)
                lb.insert("end", f"[{gid}] {gname} ({count} users)")

            def join_selected():
                sel = lb.curselection()
                if sel:
                    gid = group_ids[sel[0]]
                    self.client.join_group(gid)
                win.destroy()

            tk.Button(win, text="Join Selected",
                      font=("Courier New", 9, "bold"),
                      bg="#0ea5e9", fg="#ffffff",
                      relief="flat", cursor="hand2",
                      command=join_selected).pack(pady=6)

        self.root.after(0, _do)

    def _refresh_group_members(self, members: list):
        """Update the group members listbox and group label."""
        def _do():
            self.group_listbox.delete(0, "end")
            for m in members:
                self.group_listbox.insert("end", m)
            gid = self.client.group_id or "No group"
            self.group_var.set(f"Group: {gid}")
        self.root.after(0, _do)

    def _on_group_call_invite(self, pkt: dict):
        """Pop a dialog for incoming group call invites."""
        from_name = pkt.get("from_name", "?")
        group_id  = pkt.get("group_id", "?")
        call_type = pkt.get("call_type", "voice")

        def _ask():
            answer = messagebox.askyesno(
                "Group Call Invite",
                f"{from_name} started a group {call_type} call "
                f"in [{group_id}].\n\nJoin?"
            )
            if answer:
                self.client.accept_group_call(group_id, call_type)
            else:
                self._append_log(
                    f"[{get_timestamp()}] Declined group {call_type} "
                    f"call in '{group_id}'."
                )

        self.root.after(0, _ask)

    # ── Group Action Handlers ─────────────────────────────────────

    def _create_group(self):
        if not self.client.connected:
            messagebox.showwarning("Not connected", "Connect to the server first.")
            return

        # Dialog to enter group name
        gname = simpledialog.askstring(
            "Create Group", "Enter a group name:",
            parent=self.root
        )
        if not gname or not gname.strip():
            return

        # Dialog to enter comma-separated member IDs
        ids_raw = simpledialog.askstring(
            "Add Members",
            "Enter member client IDs (comma-separated).\n"
            "Leave blank to create a group with just yourself:",
            parent=self.root
        )
        member_ids = []
        if ids_raw:
            for tok in ids_raw.split(","):
                tok = tok.strip()
                try:
                    member_ids.append(int(tok))
                except ValueError:
                    pass

        self.client.create_group(gname.strip(), member_ids)

    def _browse_groups(self):
        if not self.client.connected:
            messagebox.showwarning("Not connected", "Connect to the server first.")
            return
        self.client.list_groups()

    def _join_group(self):
        if not self.client.connected:
            messagebox.showwarning("Not connected", "Connect to the server first.")
            return
        gid_str = simpledialog.askstring(
            "Join Group", "Enter the numeric Group ID to join:",
            parent=self.root
        )
        if gid_str and gid_str.strip():
            try:
                gid = int(gid_str.strip())
                self.client.join_group(gid)
            except ValueError:
                messagebox.showerror("Invalid ID", "Group ID must be a number.")

    def _leave_group(self):
        if not self.client.group_id:
            messagebox.showinfo("No Group", "You are not in any group.")
            return
        self.client.leave_group()
        self.group_var.set("No group")
        self.group_listbox.delete(0, "end")
        self._append_log(f"[{get_timestamp()}] Left the group.")

    def _on_chat_message_received(self, from_id, name, text, ts,
                                   is_group=False, group_id=None):
        """Route incoming chat/group messages to the correct conversation."""
        if is_group and group_id is not None:
            key   = f"group_{group_id}"
            title = f"👥  Group {group_id}"
        elif from_id is not None:
            key   = f"dm_{from_id}"
            title = f"💬  {name}"
        else:
            key   = "broadcast"
            title = "💬  Broadcast"
        self._post_message(key, name, text, False, timestamp=ts)

    def _send_group_message(self):
        if not self.client.group_id:
            messagebox.showinfo("No Group", "Join a group first.")
            return
        text = self.msg_entry.get().strip()
        if not text:
            return
        gid = str(self.client.group_id)
        self.client.send_group_message(text)
        self._post_message(f"group_{gid}", "You", text, True,
                           timestamp=get_timestamp())
        self.msg_entry.delete(0, "end")
        # Switch to group convo if not already there
        if self.active_convo != f"group_{gid}":
            self.root.after(0, lambda: self._switch_convo(
                f"group_{gid}", f"👥  Group {gid}"
            ))

    def _group_voice_call(self):
        if not self.client.connected:
            messagebox.showwarning("Not connected", "Connect to the server first.")
            return
        if not self.client.group_id:
            messagebox.showinfo("No Group", "Join or create a group first.")
            return
        self.client.start_group_call("voice")
        self._append_log(
            f"[{get_timestamp()}] Group voice call initiated in "
            f"'{self.client.group_id}'."
        )

    def _group_video_call(self):
        if not self.client.connected:
            messagebox.showwarning("Not connected", "Connect to the server first.")
            return
        if not self.client.group_id:
            messagebox.showinfo("No Group", "Join or create a group first.")
            return
        self.client.start_group_call("video")
        self._append_log(
            f"[{get_timestamp()}] Group video call initiated in "
            f"'{self.client.group_id}'."
        )

    def _end_group_call(self):
        if not self.client.in_group_call:
            messagebox.showinfo("No Active Call", "No group call in progress.")
            return
        self.client.end_group_call()
        self._append_log(f"[{get_timestamp()}] Group call ended.")

    # ── Call UI Callbacks ─────────────────────────────────────────

    def _on_call_started(self, is_video: bool):
        def _do():
            if self.call_window is not None:
                return
            
            self.call_is_video = is_video
            self.call_window = tk.Toplevel(self.root)
            title = "VibeChat — Video Call" if is_video else "VibeChat — Voice Call"
            self.call_window.title(title)
            self.call_window.geometry("640x520" if is_video else "300x400")
            self.call_window.configure(bg="#0f172a") # dark slate for calls
            
            # End call when window is closed
            def _close_win():
                if self.client.in_group_call:
                    self._end_group_call()
                else:
                    self._end_call()
            self.call_window.protocol("WM_DELETE_WINDOW", _close_win)

            # Main Video Area
            main_frame = tk.Frame(self.call_window, bg="#0f172a")
            main_frame.pack(fill="both", expand=True)

            self.call_main_vid_lbl = tk.Label(main_frame, bg="#0f172a")
            self.call_main_vid_lbl.pack(fill="both", expand=True)

            if not is_video:
                self.call_main_vid_lbl.config(
                    text="👤", font=("Courier New", 72), fg="#64748b"
                )

            # PiP Video Area
            if is_video:
                self.call_pip_vid_lbl = tk.Label(main_frame, bg="#1e293b", bd=2, relief="solid")
                self.call_pip_vid_lbl.place(relx=0.98, rely=0.98, anchor="se", width=160, height=120)

            # Controls Bar
            ctrl_frame = tk.Frame(self.call_window, bg="#1e293b", pady=10)
            ctrl_frame.pack(fill="x", side="bottom")

            # Mute Button
            self.mute_btn = tk.Button(
                ctrl_frame, text="🎤 Mute", font=("Courier New", 10, "bold"),
                bg="#334155", fg="#ffffff", relief="flat", cursor="hand2",
                command=self._toggle_mute, width=10
            )
            self.mute_btn.pack(side="left", expand=True)

            # Camera Button (Only if video call)
            if is_video:
                self.cam_btn = tk.Button(
                    ctrl_frame, text="📷 Cam Off", font=("Courier New", 10, "bold"),
                    bg="#334155", fg="#ffffff", relief="flat", cursor="hand2",
                    command=self._toggle_camera, width=10
                )
                self.cam_btn.pack(side="left", expand=True)

            # End Call Button
            end_btn = tk.Button(
                ctrl_frame, text="📞 End", font=("Courier New", 10, "bold"),
                bg="#e11d48", fg="#ffffff", relief="flat", cursor="hand2",
                command=_close_win, width=10
            )
            end_btn.pack(side="left", expand=True)

        self.root.after(0, _do)

    def _on_call_ended(self):
        def _do():
            if self.call_window:
                self.call_window.destroy()
                self.call_window = None
            self.call_main_vid_lbl = None
            self.call_pip_vid_lbl = None
            self.client.mic_muted = False
            self.client.camera_off = False
        self.root.after(0, _do)

    def _toggle_mute(self):
        self.client.mic_muted = not self.client.mic_muted
        if self.client.mic_muted:
            self.mute_btn.config(text="🔇 Unmute", bg="#e11d48")
        else:
            self.mute_btn.config(text="🎤 Mute", bg="#334155")

    def _toggle_camera(self):
        self.client.camera_off = not self.client.camera_off
        if self.client.camera_off:
            self.cam_btn.config(text="📷 Cam On", bg="#e11d48")
            if self.call_pip_vid_lbl:
                self.call_pip_vid_lbl.config(image="", text="📷 Off", fg="white")
        else:
            self.cam_btn.config(text="📷 Cam Off", bg="#334155")
            if self.call_pip_vid_lbl:
                self.call_pip_vid_lbl.config(text="")

    def _on_local_video(self, frame):
        def _do():
            if not self.call_window or not self.call_pip_vid_lbl or self.client.camera_off:
                return
            try:
                frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                frame_resized = cv2.resize(frame_rgb, (160, 120))
                img = Image.fromarray(frame_resized)
                photo = ImageTk.PhotoImage(image=img)
                self.call_pip_vid_lbl.config(image=photo)
                self.call_pip_vid_lbl.image = photo
            except Exception:
                pass
        self.root.after(0, _do)

    def _on_remote_video(self, frame):
        def _do():
            if not self.call_window or not self.call_main_vid_lbl:
                return
            try:
                frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                frame_resized = cv2.resize(frame_rgb, (640, 480))
                img = Image.fromarray(frame_resized)
                photo = ImageTk.PhotoImage(image=img)
                self.call_main_vid_lbl.config(image=photo, text="")
                self.call_main_vid_lbl.image = photo
            except Exception:
                pass
        self.root.after(0, _do)
