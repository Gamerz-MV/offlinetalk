"""Networking only (no UI). TCP for chat and call signals, UDP for voice."""
import json
import socket
import threading

CONTROL_PORT = 50006
AUDIO_PORT = 50007


class Peer:
    def __init__(self, on_message, bind_ip="0.0.0.0"):
        """on_message(sender_ip, dict) is called from a background thread."""
        self.on_message = on_message
        self.bind_ip = bind_ip
        self.running = True

        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((bind_ip, CONTROL_PORT))
        self.server.listen(5)

        self.audio = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.audio.bind((bind_ip, AUDIO_PORT))
        self.audio.settimeout(0.5)

        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self):
        while self.running:
            try:
                conn, addr = self.server.accept()
            except OSError:
                break
            threading.Thread(target=self._read, args=(conn, addr[0]),
                             daemon=True).start()

    def _read(self, conn, ip):
        data = b""
        try:
            with conn:
                conn.settimeout(5)
                while len(data) < 65536:
                    part = conn.recv(4096)
                    if not part:
                        break
                    data += part
            message = json.loads(data.decode("utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(message, dict):
            self.on_message(ip, message)

    def send(self, ip, kind, text=""):
        """Send one message. Returns True if the other phone received it."""
        payload = json.dumps({"type": kind, "text": text}).encode("utf-8")
        source = None if self.bind_ip == "0.0.0.0" else (self.bind_ip, 0)
        try:
            with socket.create_connection((ip, CONTROL_PORT), timeout=4,
                                          source_address=source) as conn:
                conn.sendall(payload)
            return True
        except OSError:
            return False

    def send_audio(self, ip, chunk):
        try:
            self.audio.sendto(chunk, (ip, AUDIO_PORT))
        except OSError:
            pass  # a lost voice packet is not a problem

    def receive_audio(self):
        """Returns (sender_ip, bytes), or (None, b'') if nothing arrived."""
        try:
            chunk, addr = self.audio.recvfrom(4096)
            return addr[0], chunk
        except OSError:
            return None, b""

    def close(self):
        self.running = False
        self.server.close()
        self.audio.close()
