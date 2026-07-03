import socket
import struct
import json
import threading
from datetime import datetime
from plyer import notification

# ── TIME UTILITIES ──────────────────────────────────────────────
def get_timestamp() -> str:
    """Return current time in HH:MM:SS format."""
    return datetime.now().strftime("%H:%M:%S")

# ── NOTIFICATION UTILITIES ──────────────────────────────────────
def show_notification(title: str, message: str, app_name: str = "VibeChat"):
    """
    Shows a system tray notification using plyer.
    """
    try:
        notification.notify(
            title=title,
            message=message,
            app_name=app_name,
            timeout=5
        )
    except Exception as e:
        print(f"[NOTIFICATION ERROR] {e}")

# ── PACKET FRAMING UTILITIES ────────────────────────────────────

send_locks = {}

def send_packet(sock: socket.socket, data: bytes):
    """
    Prefix-length framing: send a 4-byte big-endian length header
    followed by the actual data. Uses threading.Lock to prevent partial writes.
    """
    length = struct.pack(">I", len(data))
    if sock not in send_locks:
        send_locks[sock] = threading.Lock()
    with send_locks[sock]:
        sock.sendall(length + data)

def _recv_exact(sock: socket.socket, n: int) -> bytes:
    """Read exactly n bytes from the socket."""
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            return b""
        data += chunk
    return data

def recv_packet(sock: socket.socket) -> bytes:
    """
    Receive a length-prefixed packet. Reads the 4-byte header first,
    then reads exactly that many bytes of payload.
    """
    raw_len = _recv_exact(sock, 4)
    if not raw_len:
        return b""
    length = struct.unpack(">I", raw_len)[0]
    return _recv_exact(sock, length)

def send_json(sock: socket.socket, obj: dict):
    """Serialize a Python dict to JSON and send it as a packet."""
    raw = json.dumps(obj).encode("utf-8")
    send_packet(sock, raw)

def recv_json(sock: socket.socket) -> dict:
    """Receive a packet and deserialize it from JSON."""
    raw = recv_packet(sock)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))
