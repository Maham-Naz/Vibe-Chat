"""
╔══════════════════════════════════════════════════════════════════╗
║              VIBECHAT SERVER - Python Socket Programming         ║
╚══════════════════════════════════════════════════════════════════╝
"""

# ─────────────────────────────────────────────
# SECTION 1 — IMPORTS
# ─────────────────────────────────────────────
import socket
import threading
import os
import struct
import time
import pickle
import base64
import json
from datetime import datetime

import cv2                          # pip install opencv-python
import pyaudio                      # pip install pyaudio
import tkinter as tk
from tkinter import scrolledtext, messagebox, ttk
from plyer import notification      # pip install plyer


from config import *
from utils import get_timestamp, send_packet, recv_packet, send_json, recv_json, show_notification


# ─────────────────────────────────────────────
# SECTION 4 — CLIENT HANDLER CLASS
# ─────────────────────────────────────────────

class ClientHandler:
    """
    Represents one connected client.
    Stores the socket, address, username, and state flags.
    """

    def __init__(self, conn: socket.socket, addr: tuple, client_id: int):
        self.conn       = conn
        self.addr       = addr
        self.client_id  = client_id
        self.username   = f"Client-{client_id}"
        self.in_call    = False          # True while a call is active
        self.call_peer_id = None         # ID of the user this client is in a P2P call with
        self.connected  = True

    def send(self, obj: dict):
        """Thread-safe JSON send to this client."""
        try:
            send_json(self.conn, obj)
        except Exception as e:
            print(f"[SEND ERROR → {self.username}] {e}")
            self.connected = False

    def __repr__(self):
        return f"<ClientHandler {self.username} @ {self.addr}>"


# ─────────────────────────────────────────────
# SECTION 5 — CORE SERVER CLASS
# ─────────────────────────────────────────────

class VibeChatServer:
    """
    The main server class.
    Manages client connections, message routing, image transfer,
    voice calls, video calls, and desktop notifications.
    """

    def __init__(self, log_callback=None):
        # ── Sockets ──────────────────────────────────────────────
        self.server_sock  = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.voice_sock   = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.video_sock   = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.group_voice_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.group_video_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        # ── State ────────────────────────────────────────────────
        self.clients: dict[int, ClientHandler] = {}   # {client_id: ClientHandler}
        self.client_id_counter = 0
        self.lock = threading.Lock()
        self.running = False

        # ── Groups ───────────────────────────────────────────────
        # {group_id: {"name": str, "members": set[int], "owner": int}}
        self.groups: dict[int, dict] = {}
        self.group_id_counter = 0

        # ── UDP Registries ──────────────────────────────────────────
        self.voice_registry = {}         # {client_id: addr}
        self.video_registry = {}         # {client_id: addr}
        self.group_voice_registry = {}   # {group_id: {client_id: addr}}
        self.group_video_registry = {}   # {group_id: {client_id: addr}}

        # ── Audio (PyAudio) ──────────────────────────────────────
        self.audio = pyaudio.PyAudio()

        # ── Logging callback (for GUI log panel) ─────────────────
        self.log_callback = log_callback or print

    # ── Logging ─────────────────────────────────────────────────

    def log(self, msg: str):
        """Write a timestamped log line."""
        line = f"[{get_timestamp()}] {msg}"
        self.log_callback(line)

    # ─────────────────────────────────────────────────────────────
    # SECTION 5A — SERVER START / STOP
    # ─────────────────────────────────────────────────────────────

    def start(self):
        """Bind all ports and start accepting threads."""
        # Reuse address to avoid TIME_WAIT delays during dev
        for s in (self.server_sock, self.voice_sock, self.video_sock, self.group_voice_sock, self.group_video_sock):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        self.server_sock.bind((SERVER_HOST, SERVER_PORT))
        self.server_sock.listen(MAX_CLIENTS)

        self.voice_sock.bind((SERVER_HOST, VOICE_PORT))
        self.video_sock.bind((SERVER_HOST, VIDEO_PORT))
        self.group_voice_sock.bind((SERVER_HOST, GROUP_VOICE_PORT))
        self.group_video_sock.bind((SERVER_HOST, GROUP_VIDEO_PORT))

        self.running = True
        self.log(f"VibeChat Server started on port {SERVER_PORT}")
        self.log(f"Voice port: {VOICE_PORT} | Video port: {VIDEO_PORT}")
        self.log(f"Group Voice: {GROUP_VOICE_PORT} | Group Video: {GROUP_VIDEO_PORT}")
        self.log(f"Max clients: {MAX_CLIENTS}")

        # Accept loops run in separate daemon threads
        threading.Thread(target=self._accept_clients,  daemon=True).start()
        threading.Thread(target=self._udp_p2p_relay_loop, args=(self.voice_sock, self.voice_registry, "Voice"), daemon=True).start()
        threading.Thread(target=self._udp_p2p_relay_loop, args=(self.video_sock, self.video_registry, "Video"), daemon=True).start()
        threading.Thread(target=self._udp_group_relay_loop, args=(self.group_voice_sock, self.group_voice_registry, "Group Voice"), daemon=True).start()
        threading.Thread(target=self._udp_group_relay_loop, args=(self.group_video_sock, self.group_video_registry, "Group Video"), daemon=True).start()

    def stop(self):
        """Gracefully shut down the server."""
        self.running = False
        self.broadcast({"type": "server_shutdown",
                        "msg": "Server is shutting down."})
        with self.lock:
            for client in self.clients.values():
                try:
                    client.conn.close()
                except Exception:
                    pass
            self.clients.clear()

        for s in (self.server_sock, self.voice_sock, self.video_sock, self.group_voice_sock, self.group_video_sock):
            try:
                s.close()
            except Exception:
                pass

        self.audio.terminate()
        self.log("Server stopped.")

    # ─────────────────────────────────────────────────────────────
    # SECTION 5B — ACCEPT LOOPS
    # ─────────────────────────────────────────────────────────────

    def _accept_clients(self):
        """Main accept loop — handles chat/image/signalling connections."""
        self.log("Waiting for clients on main port…")
        while self.running:
            try:
                conn, addr = self.server_sock.accept()
            except OSError:
                break

            with self.lock:
                if len(self.clients) >= MAX_CLIENTS:
                    # Reject connection — server full
                    send_json(conn, {"type": "error",
                                     "msg": "Server full (max 3 clients)."})
                    conn.close()
                    self.log(f"Rejected {addr} — server full.")
                    continue

                self.client_id_counter += 1
                cid = self.client_id_counter
                handler = ClientHandler(conn, addr, cid)
                self.clients[cid] = handler

            self.log(f"New connection: {addr}  (ID={cid})")

            # Welcome packet
            handler.send({"type": "welcome",
                           "client_id": cid,
                           "msg": "Connected to VibeChat Server!"})

            # Notify all other clients
            self.broadcast({"type": "system",
                             "msg": f"{handler.username} has joined the chat."},
                            exclude=cid)
            self._broadcast_user_list()

            show_notification("VibeChat", f"{handler.username} connected!")

            # Each client gets its own receive thread
            t = threading.Thread(target=self._handle_client,
                                  args=(handler,), daemon=True)
            t.start()

    def _udp_p2p_relay_loop(self, sock: socket.socket, registry: dict, name: str):
        """UDP relay loop for P2P voice and video."""
        self.log(f"Started UDP relay for {name}")
        while self.running:
            try:
                data, addr = sock.recvfrom(65535)
                if not data: continue
                if len(data) == 4:
                    cid = struct.unpack(">I", data)[0]
                    with self.lock:
                        registry[cid] = addr
                    self.log(f"[{name}] Registered client {cid} @ {addr}")
                else:
                    sender_id = struct.unpack(">I", data[:4])[0]
                    with self.lock:
                        registry[sender_id] = addr # Auto-register
                        client = self.clients.get(sender_id)
                        if client and client.call_peer_id:
                            peer_addr = registry.get(client.call_peer_id)
                            peers = [peer_addr] if peer_addr else []
                        else:
                            peers = []
                    for p in peers:
                        try:
                            sock.sendto(data, p)
                        except Exception:
                            pass
            except OSError:
                break
            except Exception as e:
                self.log(f"UDP {name} relay error: {e}")

    def _udp_group_relay_loop(self, sock: socket.socket, registry: dict, name: str):
        """UDP relay loop for Group voice and video."""
        self.log(f"Started UDP relay for {name}")
        while self.running:
            try:
                data, addr = sock.recvfrom(65535)
                if not data: continue
                if len(data) == 8:
                    gid, cid = struct.unpack(">II", data)
                    with self.lock:
                        if gid not in registry:
                            registry[gid] = {}
                        registry[gid][cid] = addr
                    self.log(f"[{name}] Registered client {cid} in group {gid} @ {addr}")
                else:
                    gid, sender_id = struct.unpack(">II", data[:8])
                    with self.lock:
                        if gid not in registry:
                            registry[gid] = {}
                        registry[gid][sender_id] = addr # Auto-register
                        peers = [a for cid, a in registry.get(gid, {}).items() if cid != sender_id]
                    for p in peers:
                        try:
                            sock.sendto(data, p)
                        except Exception:
                            pass
            except OSError:
                break
            except Exception as e:
                self.log(f"UDP {name} relay error: {e}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 5C — PER-CLIENT MESSAGE HANDLING
    # ─────────────────────────────────────────────────────────────

    def _handle_client(self, handler: ClientHandler):
        """
        Runs in a dedicated thread for each client.
        Receives JSON packets and dispatches to the right handler.
        """
        while self.running and handler.connected:
            try:
                pkt = recv_json(handler.conn)
            except Exception:
                break

            if not pkt:
                break

            ptype = pkt.get("type", "")

            if ptype == "set_username":
                self._handle_set_username(handler, pkt)

            elif ptype == "chat_message":
                self._handle_chat_message(handler, pkt)

            elif ptype == "file":
                self._handle_file(handler, pkt)

            elif ptype == "call_request":
                self._handle_call_request(handler, pkt)

            elif ptype == "call_response":
                self._handle_call_response(handler, pkt)

            elif ptype == "call_end":
                self._handle_call_end(handler, pkt)

            elif ptype == "list_users":
                self._send_user_list(handler)

            # ── Group packets ─────────────────────────────────────
            elif ptype == "create_group":
                self._handle_create_group(handler, pkt)

            elif ptype == "join_group":
                self._handle_join_group(handler, pkt)

            elif ptype == "leave_group":
                self._handle_leave_group(handler, pkt)

            elif ptype == "group_message":
                self._handle_group_message(handler, pkt)

            elif ptype == "group_file":
                self._handle_group_file(handler, pkt)

            elif ptype == "list_groups":
                self._send_group_list(handler)

            elif ptype == "group_call_request":
                self._handle_group_call_request(handler, pkt)

            elif ptype == "group_call_accept":
                self._handle_group_call_accept(handler, pkt)

            elif ptype == "group_call_end":
                self._handle_group_call_end(handler, pkt)

            else:
                self.log(f"Unknown packet type '{ptype}' from {handler.username}")

        self._disconnect_client(handler)

    # ─────────────────────────────────────────────────────────────
    # SECTION 5D — CHAT MESSAGE FUNCTIONS
    # ─────────────────────────────────────────────────────────────

    def _handle_set_username(self, handler: ClientHandler, pkt: dict):
        """
        Client sends: {"type": "set_username", "username": "Alice"}
        Server updates the display name and notifies everyone.
        """
        old_name = handler.username
        new_name = pkt.get("username", "").strip()
        if not new_name:
            return

        handler.username = new_name
        self.log(f"{old_name} renamed to {new_name}")
        self.broadcast({"type": "system",
                        "msg": f"{old_name} is now known as {new_name}."})
        self._broadcast_user_list()

    def _handle_chat_message(self, handler: ClientHandler, pkt: dict):
        """
        Client sends: {"type": "chat_message", "to": <id or "all">, "text": "…"}
        Server relays to the intended recipient(s).
        """
        text    = pkt.get("text", "").strip()
        to      = pkt.get("to", "all")    # "all"  OR  a numeric client_id

        if not text:
            return

        self.log(f"MSG [{handler.username}→{to}]: {text}")

        relay_pkt = {
            "type":      "chat_message",
            "from_id":   handler.client_id,
            "from_name": handler.username,
            "text":      text,
            "timestamp": get_timestamp()
        }

        if to == "all":
            self.broadcast(relay_pkt, exclude=handler.client_id)
        else:
            self._send_to(int(to), relay_pkt)
            # Notification for private message
            target = self.clients.get(int(to))
            if target:
                show_notification(
                    f"VibeChat — Private from {handler.username}",
                    text[:80]
                )

    # ─────────────────────────────────────────────────────────────
    # SECTION 5E-GROUP — GROUP CHAT MANAGEMENT
    # ─────────────────────────────────────────────────────────────

    def _handle_create_group(self, handler: ClientHandler, pkt: dict):
        """
        Client sends: {"type": "create_group", "name": "My Group"}
        Server creates a group, adds the creator as owner & first member,
        and replies with the new group_id.

        Protocol reply to creator:
          {"type": "group_created", "group_id": <int>, "name": <str>}
        Broadcast to all:
          {"type": "system", "msg": "Alice created group 'My Group' (id=1)"}
        """
        name = pkt.get("name", "").strip()
        if not name:
            handler.send({"type": "error", "msg": "Group name cannot be empty."})
            return

        with self.lock:
            self.group_id_counter += 1
            gid = self.group_id_counter
            self.groups[gid] = {
                "name":    name,
                "owner":   handler.client_id,
                "members": {handler.client_id}
            }

        self.log(f"GROUP CREATED: '{name}' (id={gid}) by {handler.username}")

        # Confirm to creator
        handler.send({
            "type":     "group_created",
            "group_id": gid,
            "name":     name,
            "msg":      f"Group '{name}' created. You are the owner."
        })

        # Inform all connected clients so they can join
        self.broadcast({
            "type": "system",
            "msg":  f"{handler.username} created group '{name}' (id={gid}). "
                    f"Send {{\"type\":\"join_group\",\"group_id\":{gid}}} to join."
        }, exclude=handler.client_id)

    def _handle_join_group(self, handler: ClientHandler, pkt: dict):
        """
        Client sends: {"type": "join_group", "group_id": <int>}
        Adds the client to the group's member set.

        Reply to joiner:
          {"type": "group_joined", "group_id": <int>, "name": <str>,
           "members": [{"id": .., "username": ..}, ...]}
        Broadcast to existing members:
          {"type": "system", "msg": "Bob joined group 'My Group'"}
        """
        gid = pkt.get("group_id")
        if gid is None:
            handler.send({"type": "error", "msg": "group_id required."})
            return

        with self.lock:
            group = self.groups.get(int(gid))
            if not group:
                handler.send({"type": "error",
                               "msg": f"Group {gid} does not exist."})
                return
            if handler.client_id in group["members"]:
                handler.send({"type": "error",
                               "msg": f"You are already in group '{group['name']}'."})
                return
            group["members"].add(handler.client_id)
            member_ids = set(group["members"])   # snapshot under lock

        # Notify existing members (before the new member is confirmed)
        self._broadcast_to_group(int(gid), {
            "type": "system",
            "msg":  f"{handler.username} joined group '{group['name']}'."
        }, exclude=handler.client_id)

        self._broadcast_to_group(int(gid), {
            "type": "group_member_joined",
            "username": handler.username
        }, exclude=handler.client_id)

        # Build member list for the reply
        members_list = self._group_member_list(member_ids)

        handler.send({
            "type":     "group_joined",
            "group_id": int(gid),
            "name":     group["name"],
            "members":  members_list,
            "msg":      f"You joined group '{group['name']}'."
        })

        self.log(f"GROUP JOIN: {handler.username} → group '{group['name']}' (id={gid})")

    def _handle_leave_group(self, handler: ClientHandler, pkt: dict):
        """
        Client sends: {"type": "leave_group", "group_id": <int>}
        Removes the client from the group. If the owner leaves, ownership
        transfers to the next member (or the group is deleted if empty).
        """
        gid = pkt.get("group_id")
        if gid is None:
            handler.send({"type": "error", "msg": "group_id required."})
            return

        with self.lock:
            group = self.groups.get(int(gid))
            if not group:
                handler.send({"type": "error",
                               "msg": f"Group {gid} not found."})
                return
            if handler.client_id not in group["members"]:
                handler.send({"type": "error",
                               "msg": "You are not a member of this group."})
                return

            group["members"].discard(handler.client_id)
            group_name = group["name"]

            if not group["members"]:
                # Last member left — delete the group
                del self.groups[int(gid)]
                self.log(f"GROUP DELETED (empty): '{group_name}' (id={gid})")
                handler.send({"type": "group_left",
                               "group_id": int(gid),
                               "msg": f"You left '{group_name}'. Group deleted (no members)."})
                return

            # Transfer ownership if needed
            if group["owner"] == handler.client_id:
                new_owner = next(iter(group["members"]))
                group["owner"] = new_owner
                new_owner_name = self.clients.get(new_owner, None)
                owner_display = new_owner_name.username if new_owner_name else f"id={new_owner}"
                self.log(f"GROUP OWNER TRANSFER: '{group_name}' → {owner_display}")

        handler.send({"type": "group_left",
                       "group_id": int(gid),
                       "msg": f"You left group '{group_name}'."})

        self._broadcast_to_group(int(gid), {
            "type": "system",
            "msg":  f"{handler.username} left group '{group_name}'."
        })

        self._broadcast_to_group(int(gid), {
            "type": "group_member_left",
            "username": handler.username
        })

        self.log(f"GROUP LEAVE: {handler.username} ← group '{group_name}' (id={gid})")

    def _handle_group_message(self, handler: ClientHandler, pkt: dict):
        """
        Client sends:
          {"type": "group_message", "group_id": <int>, "text": "Hello group!"}
        Relays to all group members except sender.

        Relay packet to members:
          {"type": "group_message", "group_id": <int>, "group_name": <str>,
           "from_id": .., "from_name": .., "text": .., "timestamp": ..}
        """
        gid  = pkt.get("group_id")
        text = pkt.get("text", "").strip()

        if gid is None or not text:
            handler.send({"type": "error",
                           "msg": "group_id and text are required."})
            return

        with self.lock:
            group = self.groups.get(int(gid))

        if not group:
            handler.send({"type": "error", "msg": f"Group {gid} not found."})
            return

        if handler.client_id not in group["members"]:
            handler.send({"type": "error",
                           "msg": "You are not a member of this group."})
            return

        self.log(f"GROUP MSG [{handler.username} → '{group['name']}']: {text}")

        relay_pkt = {
            "type":       "group_message",
            "group_id":   int(gid),
            "group_name": group["name"],
            "from_id":    handler.client_id,
            "from_name":  handler.username,
            "text":       text,
            "timestamp":  get_timestamp()
        }

        self._broadcast_to_group(int(gid), relay_pkt, exclude=handler.client_id)

    def _handle_group_file(self, handler: ClientHandler, pkt: dict):
        """
        Client sends:
          {"type": "group_file", "group_id": <int>,
           "filename": "document.pdf", "data": "<base64>"}
        Relays to all group members except sender.
        """
        gid      = pkt.get("group_id")
        filename = pkt.get("filename", "file.dat")

        if gid is None:
            handler.send({"type": "error", "msg": "group_id required."})
            return

        with self.lock:
            group = self.groups.get(int(gid))

        if not group:
            handler.send({"type": "error", "msg": f"Group {gid} not found."})
            return

        if handler.client_id not in group["members"]:
            handler.send({"type": "error",
                           "msg": "You are not a member of this group."})
            return

        b64_data = pkt.get("data", "")
        self.log(f"GROUP FILE [{handler.username} → '{group['name']}']: {filename}")

        relay_pkt = {
            "type":       "group_file",
            "group_id":   int(gid),
            "group_name": group["name"],
            "from_id":    handler.client_id,
            "from_name":  handler.username,
            "filename":   filename,
            "data":       b64_data,
            "timestamp":  get_timestamp()
        }

        self._broadcast_to_group(int(gid), relay_pkt, exclude=handler.client_id)
        show_notification("VibeChat",
                          f"{handler.username} sent a file to '{group['name']}'!")

    def _send_group_list(self, handler: ClientHandler):
        """
        Client sends: {"type": "list_groups"}
        Reply: {"type": "group_list", "groups": [{"id":.., "name":.., "members":..}, ...]}
        """
        with self.lock:
            groups_snapshot = {
                gid: {"name": g["name"], "member_count": len(g["members"])}
                for gid, g in self.groups.items()
            }

        handler.send({
            "type":   "group_list",
            "groups": [
                {"id": gid, "name": g["name"], "member_count": g["member_count"]}
                for gid, g in groups_snapshot.items()
            ]
        })

    # ── Group helpers ──────────────────────────────────────────────

    def _broadcast_to_group(self, group_id: int, pkt: dict, exclude: int = None):
        """Send a packet to every member of a group, optionally skipping one."""
        with self.lock:
            group = self.groups.get(group_id)
            if not group:
                return
            member_ids = set(group["members"])

        for cid in member_ids:
            if cid == exclude:
                continue
            with self.lock:
                client = self.clients.get(cid)
            if client:
                client.send(pkt)

    def _handle_group_call_request(self, handler: ClientHandler, pkt: dict):
        gid = pkt.get("group_id")
        call_type = pkt.get("call_type", "voice")
        if not gid: return
        self.log(f"GROUP CALL REQUEST [{call_type}]: {handler.username} → group '{gid}'")
        self._broadcast_to_group(int(gid), {
            "type": "group_call_invite",
            "group_id": gid,
            "call_type": call_type,
            "from_id": handler.client_id,
            "from_name": handler.username
        }, exclude=handler.client_id)

    def _handle_group_call_accept(self, handler: ClientHandler, pkt: dict):
        gid = pkt.get("group_id")
        call_type = pkt.get("call_type", "voice")
        if not gid: return
        self.log(f"GROUP CALL ACCEPT [{call_type}]: {handler.username} joined group '{gid}'")
        self._broadcast_to_group(int(gid), {
            "type": "group_call_started",
            "group_id": gid,
            "call_type": call_type,
            "from_id": handler.client_id,
            "from_name": handler.username
        })

    def _handle_group_call_end(self, handler: ClientHandler, pkt: dict):
        gid = pkt.get("group_id")
        if not gid: return
        self.log(f"GROUP CALL END: {handler.username} left group '{gid}'")
        self._broadcast_to_group(int(gid), {
            "type": "group_call_ended",
            "group_id": gid,
            "from_id": handler.client_id,
            "from_name": handler.username
        })

    def _group_member_list(self, member_ids: set) -> list:
        """Convert a set of client IDs to a list of {id, username} dicts."""
        result = []
        with self.lock:
            for cid in member_ids:
                c = self.clients.get(cid)
                if c:
                    result.append({"id": c.client_id, "username": c.username})
        return result

    # ─────────────────────────────────────────────────────────────
    # SECTION 5E — IMAGE TRANSFER FUNCTIONS
    # ─────────────────────────────────────────────────────────────

    def _handle_file(self, handler: ClientHandler, pkt: dict):
        """
        Client sends:
        {
          "type":      "file",
          "to":        <id or "all">,
          "filename":  "photo.jpg",
          "data":      "<base64-encoded file bytes>"
        }
        Server validates the size and relays to recipient(s).
        """
        filename = pkt.get("filename", "file.dat")
        b64_data = pkt.get("data", "")
        to       = pkt.get("to", "all")

        # Check payload size
        if len(b64_data) > (MAX_FILE_SIZE * 1.5): # Approx base64 overhead
            handler.send({"type": "error", "msg": "File too large."})
            return

        # Optionally save received file on the server side
        save_dir = "received_files"
        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(save_dir,
                                 f"{get_timestamp().replace(':','-')}"
                                 f"_{handler.username}_{filename}")
        try:
            file_bytes = base64.b64decode(b64_data)
            with open(save_path, "wb") as f:
                f.write(file_bytes)
            self.log(f"File saved: {save_path}")
        except Exception as e:
            self.log(f"Could not save file: {e}")

        relay_pkt = {
            "type":      "file",
            "from_id":   handler.client_id,
            "from_name": handler.username,
            "filename":  filename,
            "data":      b64_data,
            "timestamp": get_timestamp()
        }

        if to == "all":
            self.broadcast(relay_pkt, exclude=handler.client_id)
            show_notification("VibeChat", f"{handler.username} sent a file!")
        else:
            self._send_to(int(to), relay_pkt)
            show_notification("VibeChat",
                              f"{handler.username} sent you a file!")

        self.log(f"FILE [{handler.username}→{to}]: {filename}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 5F — VOICE & VIDEO CALL SIGNALLING
    # ─────────────────────────────────────────────────────────────

    def _handle_call_request(self, handler: ClientHandler, pkt: dict):
        """
        Client sends:
        {"type": "call_request", "call_type": "voice"/"video", "to": <client_id>}

        Server forwards the invitation to the target client.
        """
        call_type = pkt.get("call_type", "voice")   # "voice" or "video"
        to_id     = pkt.get("to")

        if to_id is None:
            handler.send({"type": "error", "msg": "No recipient specified."})
            return

        target = self.clients.get(int(to_id))
        if not target:
            handler.send({"type": "error", "msg": "Recipient not found."})
            return

        self.log(f"CALL REQUEST [{call_type}]: {handler.username} → "
                 f"{target.username}")

        # Forward invite to target
        target.send({
            "type":      "call_request",
            "call_type": call_type,
            "from_id":   handler.client_id,
            "from_name": handler.username
        })

        # Notify via desktop
        show_notification(
            f"VibeChat — Incoming {call_type.capitalize()} Call",
            f"{handler.username} is calling {target.username}…"
        )

    def _handle_call_response(self, handler: ClientHandler, pkt: dict):
        """
        Client sends:
        {"type": "call_response", "accepted": true/false,
         "call_type": "voice"/"video", "to": <caller_id>}

        Server relays the accept/reject back to the caller.
        """
        accepted  = pkt.get("accepted", False)
        call_type = pkt.get("call_type", "voice")
        to_id     = pkt.get("to")

        caller = self.clients.get(int(to_id))
        if not caller:
            return

        relay_pkt = {
            "type":      "call_response",
            "call_type": call_type,
            "accepted":  accepted,
            "from_id":   handler.client_id,
            "from_name": handler.username
        }

        if accepted:
            handler.in_call = True
            handler.call_peer_id = caller.client_id
            caller.in_call  = True
            caller.call_peer_id = handler.client_id
            relay_pkt["voice_port"] = VOICE_PORT
            relay_pkt["video_port"] = VIDEO_PORT
            self.log(f"CALL ACCEPTED [{call_type}]: "
                     f"{caller.username} ↔ {handler.username}")
            show_notification("VibeChat",
                              f"{handler.username} accepted the {call_type} call!")
        else:
            self.log(f"CALL REJECTED: {handler.username} → {caller.username}")

        caller.send(relay_pkt)

    def _handle_call_end(self, handler: ClientHandler, pkt: dict):
        """
        Client sends: {"type": "call_end", "to": <other_client_id>}
        Server relays the hang-up signal.
        """
        to_id  = pkt.get("to")
        target = self.clients.get(int(to_id)) if to_id else None

        handler.in_call = False
        handler.call_peer_id = None
        if target:
            target.in_call = False
            target.call_peer_id = None
            target.send({"type": "call_end",
                         "from_id":   handler.client_id,
                         "from_name": handler.username})
            show_notification("VibeChat",
                              f"{handler.username} ended the call.")

        self.log(f"CALL ENDED: {handler.username}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 5G — VOICE STREAM RELAY
    # ─────────────────────────────────────────────────────────────

    def _relay_voice(self, conn: socket.socket):
        """
        Receives raw PCM audio chunks from one client and broadcasts
        them to all other clients on the voice port.

        HOW IT WORKS
        ─────────────
        A shared registry (self.voice_clients) maps each TCP voice
        connection to a socket object. When a new client connects, it
        is added to the registry. Every received chunk is forwarded to
        ALL other sockets in the registry (fan-out relay, no mixing).
        Stale / closed sockets are pruned on send failure.

        The first packet sent by the client must be a 4-byte big-endian
        client_id so the server can associate the voice socket with the
        correct ClientHandler (used only for logging here).
        """
        # ── Step 1: read the client_id registration header ───────
        try:
            raw_id = _recv_exact(conn, 4)
            if not raw_id:
                conn.close()
                return
            client_id = struct.unpack(">I", raw_id)[0]
        except Exception as e:
            self.log(f"Voice handshake failed: {e}")
            conn.close()
            return

        with self.lock:
            handler = self.clients.get(client_id)
        username = handler.username if handler else f"id={client_id}"
        self.log(f"Voice relay connected: {username}")

        # ── Step 2: register this socket ─────────────────────────
        voice_lock  = threading.Lock()   # module-level would be cleaner, but
        # we use self.video_lock as a convenient second lock here; for voice
        # we protect the set with a local approach via self.lock.
        with self.lock:
            if not hasattr(self, "_voice_socks"):
                self._voice_socks: set[socket.socket] = set()
            self._voice_socks.add(conn)

        # ── Step 3: relay loop ────────────────────────────────────
        try:
            while self.running:
                chunk = recv_packet(conn)
                if not chunk:
                    break

                with self.lock:
                    others = set(self._voice_socks) - {conn}

                dead = set()
                for peer in others:
                    try:
                        send_packet(peer, chunk)
                    except Exception:
                        dead.add(peer)

                if dead:
                    with self.lock:
                        self._voice_socks -= dead
                    for d in dead:
                        try:
                            d.close()
                        except Exception:
                            pass

        except Exception as e:
            self.log(f"Voice relay error ({username}): {e}")
        finally:
            with self.lock:
                self._voice_socks.discard(conn)
            try:
                conn.close()
            except Exception:
                pass
            self.log(f"Voice relay disconnected: {username}")

    # ─────────────────────────────────────────────────────────────
    # SECTION 5H — VIDEO STREAM RELAY
    # ─────────────────────────────────────────────────────────────

    def _relay_video(self, conn: socket.socket, addr: tuple):
        """
        Receives JPEG-encoded video frames from one client and
        forwards them to all other connected video clients (fan-out).

        CLIENT → SERVER HANDSHAKE
        ──────────────────────────
        The very first thing a client must send over the video socket is
        a 4-byte big-endian client_id (same as the main chat client_id).
        This ties the video stream to the right ClientHandler for logging
        and for future targeted routing (e.g., 1-to-1 video calls).

        After the handshake every subsequent send_packet() contains one
        JPEG-encoded frame. The server forwards each frame to all OTHER
        registered video sockets instantly (zero re-encoding overhead).

        ENCODING PIPELINE (client side)
        ─────────────────────────────────
          raw frame  →  cv2.imencode('.jpg', frame, [quality])
                     →  send_packet(video_sock, jpeg_bytes)

        DECODING PIPELINE (receiving client side)
        ───────────────────────────────────────────
          recv_packet(video_sock)
                     →  np.frombuffer(data, np.uint8)
                     →  cv2.imdecode(arr, cv2.IMREAD_COLOR)
                     →  cv2.imshow('Remote', frame)

        CALL TARGETING
        ───────────────
        Currently all connected video sockets receive all frames (group
        video call / broadcast mode). For 1-to-1 calls, the client can
        include a 4-byte target_client_id immediately after the frame
        data — extend this method to read and honour that field.
        """
        # ── Step 1: registration handshake ───────────────────────
        try:
            raw_id = _recv_exact(conn, 4)
            if not raw_id:
                conn.close()
                return
            client_id = struct.unpack(">I", raw_id)[0]
        except Exception as e:
            self.log(f"Video handshake failed from {addr}: {e}")
            conn.close()
            return

        with self.lock:
            handler = self.clients.get(client_id)
        username = handler.username if handler else f"id={client_id}"
        self.log(f"Video relay connected: {username} @ {addr}")

        # ── Step 2: register in the shared video socket registry ─
        with self.video_lock:
            self.video_clients[client_id] = conn

        # Notify all chat clients that video is live
        self.broadcast({
            "type": "system",
            "msg":  f"{username} started video streaming."
        }, exclude=client_id)

        # ── Step 3: frame relay loop ──────────────────────────────
        try:
            while self.running:
                frame_data = recv_packet(conn)
                if not frame_data:
                    break   # client disconnected / hung up

                # Fan-out: send this frame to every OTHER video client
                with self.video_lock:
                    peers = {
                        cid: sock
                        for cid, sock in self.video_clients.items()
                        if cid != client_id
                    }

                dead_cids = []
                for cid, peer_sock in peers.items():
                    try:
                        send_packet(peer_sock, frame_data)
                    except Exception:
                        dead_cids.append(cid)

                # Prune any dead video sockets
                if dead_cids:
                    with self.video_lock:
                        for cid in dead_cids:
                            dead_sock = self.video_clients.pop(cid, None)
                            if dead_sock:
                                try:
                                    dead_sock.close()
                                except Exception:
                                    pass
                    self.log(f"Pruned {len(dead_cids)} dead video peer(s).")

        except Exception as e:
            self.log(f"Video relay error ({username}): {e}")
        finally:
            # ── Step 4: clean up on disconnect ───────────────────
            with self.video_lock:
                self.video_clients.pop(client_id, None)
            try:
                conn.close()
            except Exception:
                pass

            self.log(f"Video relay disconnected: {username}")

            # Notify chat clients
            self.broadcast({
                "type": "system",
                "msg":  f"{username} stopped video streaming."
            }, exclude=client_id)

    # ─────────────────────────────────────────────────────────────
    # SECTION 5X — GROUP MEDIA RELAY
    # ─────────────────────────────────────────────────────────────

    def _relay_group_voice(self, conn: socket.socket, addr: tuple):
        try:
            reg = recv_json(conn)
            gid = int(reg.get("group_id", 0))
        except Exception:
            conn.close()
            return
        
        with self.lock:
            if not hasattr(self, "_group_voice_socks"):
                self._group_voice_socks = {}
            if gid not in self._group_voice_socks:
                self._group_voice_socks[gid] = set()
            self._group_voice_socks[gid].add(conn)
            
        try:
            while self.running:
                chunk = recv_packet(conn)
                if not chunk: break
                
                with self.lock:
                    peers = set(self._group_voice_socks.get(gid, set())) - {conn}
                
                dead = set()
                for p in peers:
                    try: send_packet(p, chunk)
                    except Exception: dead.add(p)
                
                if dead:
                    with self.lock:
                        self._group_voice_socks[gid] -= dead
                    for d in dead:
                        try: d.close()
                        except Exception: pass
        finally:
            with self.lock:
                if gid in getattr(self, "_group_voice_socks", {}):
                    self._group_voice_socks[gid].discard(conn)
            try: conn.close()
            except Exception: pass

    def _relay_group_video(self, conn: socket.socket, addr: tuple):
        try:
            reg = recv_json(conn)
            gid = int(reg.get("group_id", 0))
            client_id = reg.get("client_id")
        except Exception:
            conn.close()
            return
        
        with self.lock:
            if not hasattr(self, "_group_video_socks"):
                self._group_video_socks = {}
            if gid not in self._group_video_socks:
                self._group_video_socks[gid] = set()
            self._group_video_socks[gid].add(conn)
            handler = self.clients.get(client_id)
            username = handler.username if handler else "Unknown"
            
        username_bytes = username.encode("utf-8")[:16].ljust(16, b"\x00")
            
        try:
            while self.running:
                chunk = recv_packet(conn)
                if not chunk: break
                
                with self.lock:
                    peers = set(self._group_video_socks.get(gid, set())) - {conn}
                
                dead = set()
                for p in peers:
                    try: 
                        length = struct.pack(">I", len(chunk))
                        if p not in send_locks:
                            send_locks[p] = threading.Lock()
                        with send_locks[p]:
                            p.sendall(username_bytes + length + chunk)
                    except Exception:
                        dead.add(p)
                
                if dead:
                    with self.lock:
                        self._group_video_socks[gid] -= dead
                    for d in dead:
                        try: d.close()
                        except Exception: pass
        finally:
            with self.lock:
                if gid in getattr(self, "_group_video_socks", {}):
                    self._group_video_socks[gid].discard(conn)
            try: conn.close()
            except Exception: pass

    # ─────────────────────────────────────────────────────────────
    # SECTION 5I — BROADCAST & UNICAST HELPERS
    # ─────────────────────────────────────────────────────────────

    def broadcast(self, pkt: dict, exclude: int = None):
        """Send a packet to every connected client, optionally skipping one."""
        with self.lock:
            targets = list(self.clients.values())
        for client in targets:
            if client.client_id != exclude:
                client.send(pkt)

    def _send_to(self, client_id: int, pkt: dict):
        """Send a packet to one specific client by ID."""
        with self.lock:
            target = self.clients.get(client_id)
        if target:
            target.send(pkt)
        else:
            self.log(f"_send_to: client {client_id} not found.")

    def _send_user_list(self, handler: ClientHandler):
        """Respond with the list of currently online users."""
        with self.lock:
            users = [
                {"id": c.client_id, "username": c.username}
                for c in self.clients.values()
            ]
        handler.send({"type": "user_list", "users": users})

    def _broadcast_user_list(self):
        """Broadcast the updated user list to all clients."""
        with self.lock:
            users = [
                {"id": c.client_id, "username": c.username}
                for c in self.clients.values()
            ]
        self.broadcast({"type": "user_list", "users": users})

    # ─────────────────────────────────────────────────────────────
    # SECTION 5J — CLIENT DISCONNECT CLEANUP
    # ─────────────────────────────────────────────────────────────

    def _disconnect_client(self, handler: ClientHandler):
        """Remove a client, close its socket, notify others, clean up groups."""
        with self.lock:
            self.clients.pop(handler.client_id, None)
        try:
            handler.conn.close()
        except Exception:
            pass
        handler.connected = False
        self.log(f"{handler.username} disconnected.")
        self.broadcast({"type": "system",
                        "msg": f"{handler.username} has left the chat."})
        self._broadcast_user_list()
        show_notification("VibeChat", f"{handler.username} disconnected.")

        # Notify peer if in a call
        if handler.in_call and handler.call_peer_id:
            peer = self.clients.get(handler.call_peer_id)
            if peer:
                peer.in_call = False
                peer.call_peer_id = None
                peer.send({"type": "call_end", "from_name": handler.username})

        # Purge from UDP Registries
        with self.lock:
            self.voice_registry.pop(handler.client_id, None)
            self.video_registry.pop(handler.client_id, None)
            for gid in self.group_voice_registry:
                self.group_voice_registry[gid].pop(handler.client_id, None)
            for gid in self.group_video_registry:
                self.group_video_registry[gid].pop(handler.client_id, None)

        # ── Remove from all groups ────────────────────────────────
        with self.lock:
            empty_groups = []
            for gid, group in self.groups.items():
                if handler.client_id in group["members"]:
                    group["members"].discard(handler.client_id)
                    # Transfer ownership if needed
                    if group["owner"] == handler.client_id and group["members"]:
                        group["owner"] = next(iter(group["members"]))
                    if not group["members"]:
                        empty_groups.append(gid)
            for gid in empty_groups:
                del self.groups[gid]
                self.log(f"Group {gid} deleted (all members left).")


# ─────────────────────────────────────────────
# SECTION 6 — ENTRY POINT
# ─────────────────────────────────────────────

if __name__ == "__main__":
    import tkinter as tk
    from server_ui import ServerGUI
    
    root = tk.Tk()
    app  = ServerGUI(root)

    def on_close():
        if app.server:
            app.server.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()