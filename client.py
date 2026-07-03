"""
--------------------------------------------------------------------
║              VIBECHAT CLIENT - Python Socket Programming         ║
--------------------------------------------------------------------
"""

# ─────────────────────────────────────────────
# SECTION 1 — IMPORTS
# ─────────────────────────────────────────────
import socket
import threading
import os
import struct
import time
import base64
import jso
import numpy as np
from datetime import datetime

# Absolute directory for received files (always next to this script)
_SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
_RECEIVED_DIR = os.path.join(_SCRIPT_DIR, "received_files")
from tkinter import filedialog, scrolledtext, messagebox, simpledialog, ttk

import cv2                          # pip install opencv-python
import pyaudio                      # pip install pyaudio
import tkinter as tk
from plyer import notification      # pip install plyer

try:
    from PIL import Image, ImageTk  # pip install pillow
except ImportError:
    pass


from config import *
from utils import get_timestamp, send_packet, recv_packet, send_json, recv_json, show_notification


# ─────────────────────────────────────────────
# SECTION 4 — CORE CLIENT CLASS
# ─────────────────────────────────────────────

class VibeChatClient:
    """
    Manages all three connections (chat, voice, video),
    packet dispatch, and media capture/playback.
    """

    def __init__(self, log_callback=None, status_callback=None,
                 user_list_callback=None, call_request_callback=None):
        # ── Sockets ──────────────────────────────────────────────
        self.sock       = None   # main chat socket
        self.voice_sock = None
        self.video_sock = None

        # ── State ────────────────────────────────────────────────
        self.client_id  = None
        self.username   = "Me"
        self.connected  = False
        self.in_call    = False
        self.call_type  = None   # "voice" or "video"
        self.call_peer  = None   # client_id of call partner

        # ── Group state ──────────────────────────────────────────
        self.group_id          = None   # name of group we belong to
        self.group_members     = []     # list of usernames in group
        self.group_voice_sock  = None   # UDP-style TCP relay socket
        self.group_video_sock  = None
        self.in_group_call     = False
        self.group_call_type   = None   # "voice" or "video"
        self.group_video_running = False

        # ── Call UI State & Callbacks ─────────────────────────────
        self.mic_muted = False
        self.camera_off = False
        self.call_started_callback = None
        self.call_ended_callback = None
        self.local_video_callback = None
        self.remote_video_callback = None

        # Callbacks for group events (set by GUI)
        self.group_list_callback       = None   # (groups: list[str]) → None
        self.group_members_callback    = None   # (members: list[str]) → None
        self.group_call_invite_callback = None  # (pkt: dict) → None

        # ── Audio ────────────────────────────────────────────────
        self.audio          = pyaudio.PyAudio()
        self.audio_stream_in  = None   # mic capture
        self.audio_stream_out = None   # speaker playback

        # ── Video ────────────────────────────────────────────────
        self.cap            = None     # cv2 VideoCapture
        self.video_running  = False

        # ── Callbacks (GUI hooks) ─────────────────────────────────
        self.log_callback          = log_callback          or print
        self.status_callback       = status_callback       or (lambda s: None)
        self.user_list_callback    = user_list_callback    or (lambda u: None)
        self.call_request_callback = call_request_callback or (lambda p: None)
        self.file_received_callback  = None  # To notify UI to render thumbnail
        self.chat_message_callback   = None  # (from_id, name, text, ts, is_group, group_id) → None

    # ── Logging ──────────────────────────────────────────────────

    def log(self, msg: str):
        line = f"[{get_timestamp()}] {msg}"
        self.log_callback(line)

    # ─────────────────────────────────────────────────────────────
    # SECTION 4A — CONNECT / DISCONNECT
    # ─────────────────────────────────────────────────────────────

    def connect(self, host: str, port: int, username: str) -> bool:
        """
        Open the main TCP connection, receive the welcome packet,
        then send the chosen username.
        Returns True on success.
        """
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.connect((host, port))
        except Exception as e:
            self.log(f"Connection failed: {e}")
            return False

        # First packet from server must be welcome or error
        pkt = recv_json(self.sock)
        if pkt.get("type") == "error":
            self.log(f"Server rejected: {pkt.get('msg')}")
            self.sock.close()
            return False

        if pkt.get("type") != "welcome":
            self.log("Unexpected handshake packet.")
            self.sock.close()
            return False

        self.client_id = pkt.get("client_id")
        self.username  = username
        self.connected = True
        self.log(f"Connected! Your ID = {self.client_id}")
        self.status_callback("ONLINE")

        # Tell the server our chosen name
        send_json(self.sock, {"type": "set_username", "username": username})

        # Ask for current user list
        send_json(self.sock, {"type": "list_users"})

        # Start the receiver thread
        threading.Thread(target=self._receive_loop, daemon=True).start()
        return True

    def disconnect(self):
        """Close all sockets gracefully."""
        self.connected = False
        self._stop_call()
        for s in (self.sock, self.voice_sock, self.video_sock):
            try:
                if s:
                    s.close()
            except Exception:
                pass
        self.sock = self.voice_sock = self.video_sock = None
        self.status_callback("OFFLINE")
        self.log("Disconnected from server.")

    # ─────────────────────────────────────────────────────────────
    # SECTION 4B — RECEIVE LOOP & PACKET DISPATCH
    # ─────────────────────────────────────────────────────────────

    def _receive_loop(self):
        """Runs in its own thread — reads every incoming JSON packet."""
        while self.connected:
            try:
                pkt = recv_json(self.sock)
            except Exception:
                break

            if not pkt:
                break

            ptype = pkt.get("type", "")

            if ptype == "chat_message":
                self._on_chat_message(pkt)

            elif ptype == "file":
                self._on_file(pkt)

            elif ptype == "system":
                self.log(f"[SYSTEM] {pkt.get('msg', '')}")

            elif ptype == "user_list":
                self.user_list_callback(pkt.get("users", []))

            elif ptype == "call_request":
                if self.in_call or self.in_group_call:
                    from_id = pkt.get("from_id")
                    if from_id is not None:
                        self.respond_call(from_id, pkt.get("call_type", "voice"), False)
                else:
                    self.call_request_callback(pkt)

            elif ptype == "call_response":
                self._on_call_response(pkt)

            elif ptype == "call_end":
                self._on_call_end(pkt)

            # ── Group packets ─────────────────────────────────────
            elif ptype == "group_list":
                if self.group_list_callback:
                    self.group_list_callback(pkt.get("groups", []))

            elif ptype == "group_created":
                self.group_id = pkt.get("group_id")
                self.group_members = pkt.get("members", [])
                self.log(f"[GROUP] Group '{self.group_id}' created with members: "
                         f"{', '.join(self.group_members)}")
                if self.group_members_callback:
                    self.group_members_callback(self.group_members)

            elif ptype == "group_joined":
                self.group_id = pkt.get("group_id")
                raw_members = pkt.get("members", [])
                self.group_members = [m.get("username", "?") if isinstance(m, dict) else m for m in raw_members]
                self.log(f"[GROUP] Joined group '{self.group_id}'. "
                         f"Members: {', '.join(self.group_members)}")
                if self.group_members_callback:
                    self.group_members_callback(self.group_members)

            elif ptype == "group_member_joined":
                who = pkt.get("username", "?")
                if who not in self.group_members:
                    self.group_members.append(who)
                self.log(f"[GROUP] {who} joined the group.")
                if self.group_members_callback:
                    self.group_members_callback(self.group_members)

            elif ptype == "group_member_left":
                who = pkt.get("username", "?")
                if who in self.group_members:
                    self.group_members.remove(who)
                self.log(f"[GROUP] {who} left the group.")
                if self.group_members_callback:
                    self.group_members_callback(self.group_members)

            elif ptype == "group_message":
                self._on_group_message(pkt)

            elif ptype == "group_file":
                self._on_group_file(pkt)

            elif ptype == "group_call_invite":
                if self.in_call or self.in_group_call:
                    continue  # Ignore group call invites if already in a call
                if self.group_call_invite_callback:
                    self.group_call_invite_callback(pkt)
                else:
                    self.log(f"[GROUP CALL] Invite for {pkt.get('call_type')} call "
                             f"in group '{pkt.get('group_id')}'")

            elif ptype == "group_call_started":
                call_type = pkt.get("call_type", "voice")
                self.log(f"[GROUP CALL] {call_type.capitalize()} call starting in "
                         f"group '{pkt.get('group_id')}'")
                self.in_group_call = True
                self.group_call_type = call_type
                if call_type == "voice":
                    self._start_group_voice_call()
                elif call_type == "video":
                    self._start_group_video_call()

            elif ptype == "group_call_ended":
                self.log(f"[GROUP CALL] Group call ended.")
                self._stop_group_call()

            elif ptype == "group_error":
                self.log(f"[GROUP ERROR] {pkt.get('msg', '')}")

            elif ptype == "error":
                self.log(f"[ERROR] {pkt.get('msg', '')}")

            elif ptype == "server_shutdown":
                self.log("[SERVER] Server is shutting down.")
                self.connected = False
                self.status_callback("OFFLINE")
                break

            else:
                self.log(f"Unknown packet type: '{ptype}'")

        self.log("Connection closed.")
        self.connected = False
        self.status_callback("OFFLINE")

    # ─────────────────────────────────────────────────────────────
    # SECTION 4C — CHAT SEND / RECEIVE
    # ─────────────────────────────────────────────────────────────

    def send_message(self, text: str, to="all"):
        """
        Send a chat message.
        to = "all"  → broadcast
        to = <int>  → private message to that client_id
        """
        if not self.connected or not text.strip():
            return
        send_json(self.sock, {
            "type": "chat_message",
            "to":   to,
            "text": text.strip()
        })

    def _on_chat_message(self, pkt: dict):
        name    = pkt.get("from_name", "?")
        from_id = pkt.get("from_id")
        text    = pkt.get("text", "")
        ts      = pkt.get("timestamp", get_timestamp())
        show_notification(f"VibeChat — {name}", text[:80])
        if self.chat_message_callback:
            self.chat_message_callback(from_id, name, text, ts, is_group=False, group_id=None)
        else:
            self.log(f"[{ts}] {name}: {text}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 4D — FILE SEND / RECEIVE
    # ─────────────────────────────────────────────────────────────

    def send_file(self, filepath: str, to="all"):
        """
        Read any file, base64-encode it, and send it in a background thread.
        """
        if not self.connected:
            return
            
        def _send_thread():
            try:
                # Check size before reading
                if os.path.getsize(filepath) > MAX_FILE_SIZE:
                    self.log(f"File exceeds max size limit of {MAX_FILE_SIZE / (1024*1024):.1f} MB.")
                    return
                    
                with open(filepath, "rb") as f:
                    data = base64.b64encode(f.read()).decode("utf-8")
                    
                send_json(self.sock, {
                    "type":     "file",
                    "to":       to,
                    "filename": os.path.basename(filepath),
                    "data":     data
                })
                self.log(f"File sent: {os.path.basename(filepath)} → {to}")
            except Exception as e:
                self.log(f"Could not read/send file: {e}")
                
        threading.Thread(target=_send_thread, daemon=True).start()

    def send_group_file(self, filepath: str):
        """Send a file to the active group in a background thread."""
        if not self.connected or not self.group_id:
            return
            
        def _send_thread():
            try:
                if os.path.getsize(filepath) > MAX_FILE_SIZE:
                    self.log(f"File exceeds max size limit.")
                    return
                    
                with open(filepath, "rb") as f:
                    data = base64.b64encode(f.read()).decode("utf-8")
                    
                send_json(self.sock, {
                    "type":     "group_file",
                    "group_id": self.group_id,
                    "filename": os.path.basename(filepath),
                    "data":     data
                })
                self.log(f"Group file sent: {os.path.basename(filepath)}")
            except Exception as e:
                self.log(f"Could not read/send group file: {e}")
                
        threading.Thread(target=_send_thread, daemon=True).start()

    def _on_file(self, pkt: dict):
        name     = pkt.get("from_name", "?")
        filename = pkt.get("filename", "file.dat")
        ts       = pkt.get("timestamp", get_timestamp())
        b64data  = pkt.get("data", "")

        save_dir = _RECEIVED_DIR
        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(save_dir, f"{ts.replace(':','-')}_{name}_{filename}")
        
        try:
            file_bytes = base64.b64decode(b64data)
            with open(save_path, "wb") as f:
                f.write(file_bytes)
            self.log(f"[{ts}] {name} sent a file → saved: {save_path}")
            show_notification(f"VibeChat — File from {name}", filename)
            
            # Notify UI to render inline preview if supported
            if self.file_received_callback:
                self.file_received_callback(name, save_path, ts, False)
                
        except Exception as e:
            self.log(f"Could not save file from {name}: {e}")

    def _on_group_message(self, pkt: dict):
        group_name = pkt.get("group_name", "?")
        group_id   = pkt.get("group_id")
        name       = pkt.get("from_name", "?")
        text       = pkt.get("text", "")
        ts         = pkt.get("timestamp", get_timestamp())
        show_notification(f"VibeChat — {group_name}", f"{name}: {text}")
        if self.chat_message_callback:
            self.chat_message_callback(None, name, text, ts, is_group=True, group_id=group_id)
        else:
            self.log(f"[{ts}] {name} @ {group_name}: {text}")

    def _on_group_file(self, pkt: dict):
        group_name = pkt.get("group_name", "?")
        name = pkt.get("from_name", "?")
        filename = pkt.get("filename", "file.dat")
        ts = pkt.get("timestamp", get_timestamp())
        b64data = pkt.get("data", "")
        
        save_dir = _RECEIVED_DIR
        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(save_dir, f"{ts.replace(':','-')}_G_{name}_{filename}")
        
        try:
            file_bytes = base64.b64decode(b64data)
            with open(save_path, "wb") as f:
                f.write(file_bytes)
            self.log(f"[{ts}] {name} @ {group_name} sent a file → saved: {save_path}")
            show_notification(f"VibeChat — {group_name}", f"File from {name}")
            
            # Notify UI
            if self.file_received_callback:
                self.file_received_callback(f"{name} @ {group_name}", save_path, ts, True)
                
        except Exception as e:
            self.log(f"Could not save group file from {name}: {e}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 4E — CALL SIGNALLING (send side)
    # ─────────────────────────────────────────────────────────────

    def request_call(self, to_id: int, call_type: str = "voice"):
        """Initiate a voice or video call to another client."""
        if not self.connected:
            return
        if self.in_call or self.in_group_call:
            self.log("You are already in a call.")
            return
        self.call_type = call_type
        self.call_peer = to_id
        send_json(self.sock, {
            "type":      "call_request",
            "call_type": call_type,
            "to":        to_id
        })
        self.log(f"Call request ({call_type}) sent → client {to_id}")

    def respond_call(self, to_id: int, call_type: str, accepted: bool):
        """Accept or reject an incoming call."""
        send_json(self.sock, {
            "type":      "call_response",
            "call_type": call_type,
            "accepted":  accepted,
            "to":        to_id
        })
        if accepted:
            self.call_type = call_type
            self.call_peer = to_id
            self.log(f"{call_type.capitalize()} call accepted with client {to_id}")
        else:
            self.log(f"Call rejected from client {to_id}")

    def end_call(self):
        """Hang up the active call."""
        if not self.in_call or self.call_peer is None:
            return
        send_json(self.sock, {
            "type": "call_end",
            "to":   self.call_peer
        })
        self._stop_call()

    # ─────────────────────────────────────────────────────────────
    # SECTION 4F — CALL RESPONSE HANDLING (receive side)
    # ─────────────────────────────────────────────────────────────

    def _on_call_response(self, pkt: dict):
        accepted  = pkt.get("accepted", False)
        call_type = pkt.get("call_type", "voice")
        from_name = pkt.get("from_name", "?")

        if accepted:
            self.in_call   = True
            self.call_type = call_type
            self.log(f"{from_name} accepted your {call_type} call.")
            show_notification("VibeChat", f"{from_name} accepted your {call_type} call!")

            # Connect media sockets and start streaming
            if call_type == "voice":
                self._start_voice_call()
            elif call_type == "video":
                self._start_video_call()
        else:
            self.log(f"{from_name} declined your {call_type} call.")
            show_notification("VibeChat", f"{from_name} declined your call.")
            self.call_peer = None
            self.call_type = None

    def _on_call_end(self, pkt: dict):
        from_name = pkt.get("from_name", "?")
        self.log(f"{from_name} ended the call.")
        show_notification("VibeChat", f"{from_name} ended the call.")
        self._stop_call()

    # ─────────────────────────────────────────────────────────────
    # SECTION 4G — VOICE CALL (capture → send, recv → play)
    # ─────────────────────────────────────────────────────────────

    def _start_voice_call(self):
        """Open voice socket to server and start audio threads."""
        try:
            self.voice_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            # UDP Handshake
            self.voice_sock.sendto(struct.pack(">I", self.client_id), (SERVER_HOST, VOICE_PORT))
        except Exception as e:
            self.log(f"Voice socket error: {e}")
            return

        self.in_call = True

        if self.call_started_callback:
            self.call_started_callback(is_video=False)

        # Mic → server
        threading.Thread(target=self._send_audio, daemon=True).start()
        # Server → speaker
        threading.Thread(target=self._recv_audio, daemon=True).start()
        self.log("Voice call started.")

    def _send_audio(self):
        """Capture microphone and stream to server."""
        self.audio_stream_in = self.audio.open(
            format=AUDIO_FORMAT,
            channels=AUDIO_CHANNELS,
            rate=AUDIO_RATE,
            input=True,
            frames_per_buffer=AUDIO_CHUNK
        )
        try:
            header = struct.pack(">I", self.client_id)
            while self.in_call:
                sock = self.voice_sock
                if not sock: break
                chunk = self.audio_stream_in.read(
                    AUDIO_CHUNK, exception_on_overflow=False
                )
                if self.mic_muted:
                    chunk = b'\x00' * len(chunk)
                sock.sendto(header + chunk, (SERVER_HOST, VOICE_PORT))
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"Audio send error: {e}")
        finally:
            if self.audio_stream_in:
                self.audio_stream_in.stop_stream()
                self.audio_stream_in.close()
                self.audio_stream_in = None

    def _recv_audio(self):
        """Receive audio from server and play through speakers."""
        self.audio_stream_out = self.audio.open(
            format=AUDIO_FORMAT,
            channels=AUDIO_CHANNELS,
            rate=AUDIO_RATE,
            output=True,
            frames_per_buffer=AUDIO_CHUNK
        )
        try:
            while self.in_call and self.voice_sock:
                data, _ = self.voice_sock.recvfrom(65535)
                if not data or len(data) <= 4:
                    continue
                # Strip 4-byte client_id header
                self.audio_stream_out.write(data[4:])
        except OSError as e:
            if getattr(e, 'winerror', None) != 10038:
                self.log(f"Audio recv error: {e}")
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"Audio recv error: {e}")
        finally:
            if self.audio_stream_out:
                self.audio_stream_out.stop_stream()
                self.audio_stream_out.close()
                self.audio_stream_out = None

    # ─────────────────────────────────────────────────────────────
    # SECTION 4H — VIDEO CALL (capture frames → send, recv → display)
    # ─────────────────────────────────────────────────────────────

    def _start_video_call(self):
        """Open video socket to server and start video threads."""
        try:
            self.video_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            # UDP Handshake
            self.video_sock.sendto(struct.pack(">I", self.client_id), (SERVER_HOST, VIDEO_PORT))
            
            self.voice_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.voice_sock.sendto(struct.pack(">I", self.client_id), (SERVER_HOST, VOICE_PORT))
        except Exception as e:
            self.log(f"Video/Voice socket error: {e}")
            return

        self.in_call       = True
        self.video_running = True

        if self.call_started_callback:
            self.call_started_callback(is_video=True)

        threading.Thread(target=self._send_video, daemon=True).start()
        threading.Thread(target=self._recv_video, daemon=True).start()
        threading.Thread(target=self._send_audio, daemon=True).start()
        threading.Thread(target=self._recv_audio, daemon=True).start()
        self.log("Video call started.")

    def _send_video(self):
        """Capture webcam frames, JPEG-encode, and stream to server."""
        self.cap = cv2.VideoCapture(0)
        if not self.cap.isOpened():
            self.log("Could not open webcam.")
            return
        try:
            header = struct.pack(">I", self.client_id)
            while self.video_running:
                sock = self.video_sock
                if not sock: break
                ret, frame = self.cap.read()
                if not ret:
                    break

                if self.camera_off:
                    frame = np.zeros_like(frame)

                if self.local_video_callback:
                    self.local_video_callback(frame.copy())

                encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), VIDEO_QUALITY]
                _, buffer = cv2.imencode(".jpg", frame, encode_param)
                payload = buffer.tobytes()
                
                # Check MTU Limit
                if len(payload) > 60000:
                    self.log("Video frame exceeded 60KB, dropping frame.")
                    continue
                    
                sock.sendto(header + payload, (SERVER_HOST, VIDEO_PORT))
                time.sleep(1 / VIDEO_FPS)
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"Video send error: {e}")
        finally:
            if self.cap:
                self.cap.release()
                self.cap = None

    def _recv_video(self):
        """Receive JPEG frames from server and pass to UI callback."""
        try:
            while self.video_running and self.video_sock:
                data, _ = self.video_sock.recvfrom(65535)
                if not data or len(data) <= 4:
                    continue
                frame_data = data[4:]
                nparr = np.frombuffer(frame_data, np.uint8)
                frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                if frame is not None and self.remote_video_callback:
                    self.remote_video_callback(frame)
        except OSError as e:
            if getattr(e, 'winerror', None) != 10038:
                self.log(f"Video recv error: {e}")
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"Video recv error: {e}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 4I — CALL TEARDOWN
    # ─────────────────────────────────────────────────────────────

    def _stop_call(self):
        """Stop all call-related threads and close media sockets."""
        self.in_call       = False
        self.video_running = False
        self.call_peer     = None
        self.call_type     = None

        for s in (self.voice_sock, self.video_sock):
            try:
                if s:
                    s.close()
            except Exception:
                pass
        self.voice_sock = None
        self.video_sock = None

        if self.cap:
            self.cap.release()
            self.cap = None

        if self.call_ended_callback:
            self.call_ended_callback()


    # ─────────────────────────────────────────────────────────────
    # SECTION 4J — GROUP MANAGEMENT
    # ─────────────────────────────────────────────────────────────

    def create_group(self, group_name: str, member_ids: list):
        """
        Ask the server to create a named group containing this client
        plus the given list of client IDs.
        """
        if not self.connected:
            return
        if not group_name.strip():
            self.log("Group name cannot be empty.")
            return
        send_json(self.sock, {
            "type":       "create_group",
            "name":       group_name.strip(),
            "member_ids": member_ids
        })
        self.log(f"[GROUP] Requested creation of group '{group_name}' "
                 f"with IDs {member_ids}")

    def join_group(self, group_id: int):
        """Join an existing group by numeric ID."""
        if not self.connected:
            return
        send_json(self.sock, {"type": "join_group", "group_id": int(group_id)})
        self.log(f"[GROUP] Joining group {group_id} …")

    def leave_group(self):
        """Leave the current group."""
        if not self.connected or not self.group_id:
            return
        self._stop_group_call()
        send_json(self.sock, {"type": "leave_group", "group_id": self.group_id})
        self.log(f"[GROUP] Left group '{self.group_id}'.")
        self.group_id = None
        self.group_members = []

    def list_groups(self):
        """Request the server's list of active groups."""
        if self.connected:
            send_json(self.sock, {"type": "list_groups"})

    def send_group_message(self, text: str):
        """
        Broadcast a text message to all members of the current group.
        Falls back to a broadcast if no group is active.
        """
        if not self.connected or not text.strip():
            return
        if self.group_id:
            send_json(self.sock, {
                "type":     "group_message",
                "group_id": self.group_id,
                "text":     text.strip()
            })
        else:
            self.log("[GROUP] Not in a group — use regular chat instead.")

    def _on_group_chat(self, pkt: dict):
        name  = pkt.get("from_name", "?")
        text  = pkt.get("text", "")
        group = pkt.get("group_id", "?")
        ts    = pkt.get("timestamp", get_timestamp())
        self.log(f"[{ts}] [{group}] {name}: {text}")
        show_notification(f"VibeChat Group [{group}]", f"{name}: {text[:60]}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 4K — GROUP VOICE CALL
    # ─────────────────────────────────────────────────────────────

    def start_group_call(self, call_type: str = "voice"):
        """
        Initiate a group voice or video call.
        All members in the group receive an invite packet from the server.
        """
        if not self.connected:
            return
        if not self.group_id:
            self.log("[GROUP CALL] You must be in a group first.")
            return
        if self.in_call or self.in_group_call:
            self.log("You are already in a call.")
            return
        send_json(self.sock, {
            "type":      "group_call_request",
            "group_id":  self.group_id,
            "call_type": call_type
        })
        self.log(f"[GROUP CALL] {call_type.capitalize()} call invite sent to "
                 f"group '{self.group_id}'.")

    def accept_group_call(self, group_id: str, call_type: str):
        """Accept an incoming group call invite."""
        if not self.connected:
            return
        send_json(self.sock, {
            "type":      "group_call_accept",
            "group_id":  group_id,
            "call_type": call_type
        })
        self.group_id        = group_id
        self.in_group_call   = True
        self.group_call_type = call_type
        if call_type == "voice":
            self._start_group_voice_call()
        elif call_type == "video":
            self._start_group_video_call()

    def end_group_call(self):
        """Hang up / end the active group call."""
        if not self.connected or not self.group_id:
            return
        send_json(self.sock, {
            "type":     "group_call_end",
            "group_id": self.group_id
        })
        self._stop_group_call()
        self.log("[GROUP CALL] Group call ended.")

    def _start_group_voice_call(self):
        """Connect to the group voice relay and launch audio threads."""
        try:
            self.group_voice_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            # UDP Handshake: 8 bytes (group_id, client_id)
            gid = int(self.group_id)
            self.group_voice_sock.sendto(struct.pack(">II", gid, self.client_id), (SERVER_HOST, GROUP_VOICE_PORT))
        except Exception as e:
            self.log(f"[GROUP CALL] Voice relay connection failed: {e}")
            return

        self.in_group_call = True
        
        if self.call_started_callback:
            self.call_started_callback(is_video=False)

        threading.Thread(target=self._send_group_audio, daemon=True).start()
        threading.Thread(target=self._recv_group_audio, daemon=True).start()
        self.log("[GROUP CALL] Group voice call started.")

    def _send_group_audio(self):
        """Capture mic and send audio to group relay."""
        stream = self.audio.open(
            format=AUDIO_FORMAT, channels=AUDIO_CHANNELS,
            rate=AUDIO_RATE, input=True,
            frames_per_buffer=AUDIO_CHUNK
        )
        try:
            header = struct.pack(">II", int(self.group_id), self.client_id)
            while self.in_group_call:
                sock = self.group_voice_sock
                if not sock: break
                chunk = stream.read(AUDIO_CHUNK, exception_on_overflow=False)
                if self.mic_muted:
                    chunk = b'\x00' * len(chunk)
                sock.sendto(header + chunk, (SERVER_HOST, GROUP_VOICE_PORT))
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"[GROUP AUDIO SEND] {e}")
        finally:
            stream.stop_stream()
            stream.close()

    def _recv_group_audio(self):
        """Receive mixed audio from group relay and play it."""
        stream = self.audio.open(
            format=AUDIO_FORMAT, channels=AUDIO_CHANNELS,
            rate=AUDIO_RATE, output=True,
            frames_per_buffer=AUDIO_CHUNK
        )
        try:
            while self.in_group_call and self.group_voice_sock:
                data, _ = self.group_voice_sock.recvfrom(65535)
                if not data or len(data) <= 8:
                    continue
                stream.write(data[8:])
        except OSError as e:
            if getattr(e, 'winerror', None) != 10038:
                self.log(f"[GROUP AUDIO RECV] {e}")
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"[GROUP AUDIO RECV] {e}")
        finally:
            stream.stop_stream()
            stream.close()

    # ─────────────────────────────────────────────────────────────
    # SECTION 4L — GROUP VIDEO CALL
    # ─────────────────────────────────────────────────────────────

    def _start_group_video_call(self):
        """
        Connect to the group video relay and launch video threads.
        Also starts audio (group video call = audio + video).
        """
        try:
            self.group_video_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            gid = int(self.group_id)
            self.group_video_sock.sendto(struct.pack(">II", gid, self.client_id), (SERVER_HOST, GROUP_VIDEO_PORT))
        except Exception as e:
            self.log(f"[GROUP CALL] Video relay connection failed: {e}")
            return

        self.in_group_call       = True
        self.group_video_running = True

        if self.call_started_callback:
            self.call_started_callback(is_video=True)

        # Start audio on the voice relay too
        self._start_group_voice_call()

        threading.Thread(target=self._send_group_video, daemon=True).start()
        threading.Thread(target=self._recv_group_video, daemon=True).start()
        self.log("[GROUP CALL] Group video call started.")

    def _send_group_video(self):
        """Capture webcam frames and stream them to the group relay."""
        self.cap = cv2.VideoCapture(0)
        if not self.cap.isOpened():
            self.log("[GROUP VIDEO SEND] Could not open webcam.")
            return
        try:
            header = struct.pack(">II", int(self.group_id), self.client_id)
            while self.group_video_running:
                sock = self.group_video_sock
                if not sock: break
                ret, frame = self.cap.read()
                if not ret:
                    break

                if self.camera_off:
                    frame = np.zeros_like(frame)

                if self.local_video_callback:
                    self.local_video_callback(frame.copy())

                encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), VIDEO_QUALITY]
                _, buf = cv2.imencode(".jpg", frame, encode_param)
                payload = buf.tobytes()
                
                if len(payload) > 60000:
                    self.log("[GROUP VIDEO] Frame exceeded 60KB, dropping frame.")
                    continue
                    
                sock.sendto(header + payload, (SERVER_HOST, GROUP_VIDEO_PORT))
                time.sleep(1 / VIDEO_FPS)
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"[GROUP VIDEO SEND] {e}")
        finally:
            if self.cap:
                self.cap.release()
                self.cap = None

    def _recv_group_video(self):
        """
        Receive a multiplexed video stream from the relay and pass to UI callback.
        """
        try:
            while self.group_video_running and self.group_video_sock:
                data, _ = self.group_video_sock.recvfrom(65535)
                if not data or len(data) <= 8:
                    continue
                frame_data = data[8:]

                # Decode and display in a per-participant window
                nparr = np.frombuffer(frame_data, np.uint8)
                frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                if frame is not None and self.remote_video_callback:
                    self.remote_video_callback(frame)
        except OSError as e:
            if getattr(e, 'winerror', None) != 10038:
                self.log(f"[GROUP VIDEO RECV] {e}")
        except Exception as e:
            if "'NoneType' object" not in str(e):
                self.log(f"[GROUP VIDEO RECV] {e}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 4M — GROUP CALL TEARDOWN
    # ─────────────────────────────────────────────────────────────

    def _stop_group_call(self):
        """Tear down group media sockets and reset group-call state."""
        self.in_group_call       = False
        self.group_video_running = False
        self.group_call_type     = None

        for s in (self.group_voice_sock, self.group_video_sock):
            try:
                if s:
                    s.close()
            except Exception:
                pass
        self.group_voice_sock = None
        self.group_video_sock = None

        if hasattr(self, 'cap') and self.cap:
            self.cap.release()
            self.cap = None

        if self.call_ended_callback:
            self.call_ended_callback()


# ─────────────────────────────────────────────
# SECTION 6 — ENTRY POINT
# ─────────────────────────────────────────────

if __name__ == "__main__":
    import tkinter as tk
    from client_ui import ClientGUI
    
    root = tk.Tk()
    app  = ClientGUI(root)

    def on_close():
        if app.client.connected:
            app.client.disconnect()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()