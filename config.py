import pyaudio

# ── NETWORK CONFIGURATION ───────────────────────────────────────
SERVER_HOST        = "10.75.25.189"    # Server listens on "0.0.0.0", clients connect here
SERVER_PORT        = 9999           # Main JSON text/control socket
VOICE_PORT         = 9998           # P2P Voice relay port
VIDEO_PORT         = 9997           # P2P Video relay port
GROUP_VOICE_PORT   = 9996           # Group Voice relay port
GROUP_VIDEO_PORT   = 9995           # Group Video relay port
BUFFER_SIZE        = 4096           # Standard buffer size
MAX_CLIENTS        = 50             # Server max connections limit

# ── AUDIO CONFIGURATION (PyAudio) ───────────────────────────────
AUDIO_FORMAT       = pyaudio.paInt16
AUDIO_CHANNELS     = 1
AUDIO_RATE         = 44100
AUDIO_CHUNK        = 1024

# ── VIDEO CONFIGURATION (OpenCV) ────────────────────────────────
VIDEO_FPS          = 15             # Match server framerate
VIDEO_QUALITY      = 40             # JPEG compression quality

# ── FILE TRANSFER ───────────────────────────────────────────────
MAX_FILE_SIZE      = 25 * 1024 * 1024 # 25 MB limit for file transfers
