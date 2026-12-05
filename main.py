import threading
import time

from kivy.app import App
from kivy.clock import Clock, mainthread
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.utils import escape_markup, platform

from net import Peer

RATE = 16000
CHUNK = 640  # 20 ms of 16-bit mono sound


class AndroidAudio:
    """Records from the mic and plays to the earpiece/speaker."""

    def __init__(self):
        from jnius import autoclass
        AudioRecord = autoclass("android.media.AudioRecord")
        AudioTrack = autoclass("android.media.AudioTrack")
        Format = autoclass("android.media.AudioFormat")
        Source = autoclass("android.media.MediaRecorder$AudioSource")
        Manager = autoclass("android.media.AudioManager")

        pcm = Format.ENCODING_PCM_16BIT
        in_size = AudioRecord.getMinBufferSize(RATE, Format.CHANNEL_IN_MONO, pcm)
        out_size = AudioTrack.getMinBufferSize(RATE, Format.CHANNEL_OUT_MONO, pcm)
        # VOICE_COMMUNICATION turns on echo cancellation on most phones
        self.recorder = AudioRecord(Source.VOICE_COMMUNICATION, RATE,
                                    Format.CHANNEL_IN_MONO, pcm,
                                    max(in_size, CHUNK * 4))
        self.player = AudioTrack(Manager.STREAM_VOICE_CALL, RATE,
                                 Format.CHANNEL_OUT_MONO, pcm,
                                 max(out_size, CHUNK * 4),
                                 AudioTrack.MODE_STREAM)
        self.recorder.startRecording()
        self.player.play()

    def read(self):
        buffer = bytearray(CHUNK)
        count = self.recorder.read(buffer, 0, CHUNK)
        return bytes(buffer[:count]) if count > 0 else b""

    def write(self, data):
        self.player.write(data, 0, len(data))

    def close(self):
        self.recorder.stop()
        self.recorder.release()
        self.player.stop()
        self.player.release()


class TalkApp(App):
    def build(self):
        self.title = "Offline Talk"
        self.state = "idle"  # idle, calling, ringing, in_call
        self.call_ip = None
        self.call_id = 0

        root = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))

        self.status = Label(text="Starting...", size_hint_y=None, height=dp(60),
                            halign="center", valign="middle")
        self.status.bind(size=lambda w, s: setattr(w, "text_size", s))
        root.add_widget(self.status)

        self.ip_box = TextInput(hint_text="Friend's IP, e.g. 192.168.43.25",
                                multiline=False, size_hint_y=None, height=dp(48))
        root.add_widget(self.ip_box)

        calls = BoxLayout(size_hint_y=None, height=dp(52), spacing=dp(8))
        self.call_btn = Button(text="Call", on_release=lambda *_: self.call_pressed())
        self.end_btn = Button(text="Hang up", on_release=lambda *_: self.hang_up())
        calls.add_widget(self.call_btn)
        calls.add_widget(self.end_btn)
        root.add_widget(calls)

        scroll = ScrollView()
        self.chat = Label(size_hint_y=None, markup=True, halign="left",
                          valign="top")
        self.chat.bind(width=lambda w, v: setattr(w, "text_size", (v, None)))
        self.chat.bind(texture_size=lambda w, s: setattr(w, "height", s[1]))
        scroll.add_widget(self.chat)
        self.scroll = scroll
        root.add_widget(scroll)

        bottom = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
        self.msg_box = TextInput(hint_text="Message", multiline=False,
                                 on_text_validate=lambda *_: self.send_chat())
        bottom.add_widget(self.msg_box)
        bottom.add_widget(Button(text="Send", size_hint_x=None, width=dp(80),
                                 on_release=lambda *_: self.send_chat()))
        root.add_widget(bottom)
        return root

    def on_start(self):
        if platform == "android":
            from android.permissions import request_permissions, Permission
            request_permissions([Permission.RECORD_AUDIO])
        try:
            self.peer = Peer(self.on_net_message)
        except OSError as error:
            self.peer = None
            self.status.text = f"Network error: {error}"
            return
        self.show_ready()
        Clock.schedule_interval(self.refresh_ip, 3)

    # ---------- helpers ----------
    def my_ip(self):
        """List this phone's local IP addresses (works without internet)."""
        if platform != "android":
            import socket
            return socket.gethostbyname(socket.gethostname())
        from jnius import autoclass
        interfaces = autoclass("java.net.NetworkInterface").getNetworkInterfaces()
        found = []
        while interfaces.hasMoreElements():
            card = interfaces.nextElement()
            name = card.getName()
            addresses = card.getInetAddresses()
            while addresses.hasMoreElements():
                ip = addresses.nextElement().getHostAddress()
                if "." in ip and ":" not in ip and not ip.startswith("127.") \
                        and name.startswith(("wlan", "ap", "swlan")):
                    found.append(ip)
        return " or ".join(found) or "not connected to Wi-Fi/hotspot"

    def show_ready(self):
        self.status.text = f"My IP: {self.my_ip()}"

    def refresh_ip(self, _dt):
        if self.state == "idle":
            self.show_ready()

    def log(self, who, text):
        self.chat.text += f"[b]{who}:[/b] {escape_markup(text)}\n"
        Clock.schedule_once(lambda _: setattr(self.scroll, "scroll_y", 0), 0.1)

    def friend_ip(self):
        ip = self.ip_box.text.strip()
        if not ip:
            self.log("App", "Type your friend's IP first.")
        return ip

    def send_async(self, ip, kind, text="", on_fail=None):
        def work():
            if not self.peer.send(ip, kind, text) and on_fail:
                Clock.schedule_once(lambda _: on_fail())
        threading.Thread(target=work, daemon=True).start()

    # ---------- chat ----------
    def send_chat(self):
        text = self.msg_box.text.strip()
        ip = self.friend_ip()
        if not text or not ip or not self.peer:
            return
        self.msg_box.text = ""
        self.log("Me", text)
        self.send_async(ip, "chat", text,
                        lambda: self.log("App", f"Not delivered: {text}"))

    # ---------- calls ----------
    def call_pressed(self):
        if not self.peer:
            return
        if self.state == "ringing":
            self.send_async(self.call_ip, "accept")
            self.start_call()
        elif self.state == "idle":
            ip = self.friend_ip()
            if not ip:
                return
            self.state, self.call_ip = "calling", ip
            self.status.text = f"Calling {ip}..."
            self.send_async(ip, "call", on_fail=lambda: self.end_call(
                "Could not reach your friend."))

    def hang_up(self):
        if self.state != "idle":
            self.send_async(self.call_ip, "end")
            self.end_call("Call ended.")

    def start_call(self):
        self.state = "in_call"
        self.call_id += 1
        self.call_btn.text = "Call"
        self.status.text = f"In call with {self.call_ip}"
        threading.Thread(target=self.audio_loop,
                         args=(self.call_id, self.call_ip), daemon=True).start()

    def end_call(self, reason):
        if self.state == "idle":
            return
        self.state, self.call_ip = "idle", None
        self.call_btn.text = "Call"
        self.log("App", reason)
        self.show_ready()

    def audio_loop(self, call_id, ip):
        if platform != "android":
            Clock.schedule_once(lambda _: self.log(
                "App", "Voice works only on the Android phone."))
            return

        def active():
            return self.state == "in_call" and self.call_id == call_id

        from jnius import detach
        audio = None
        try:
            audio = AndroidAudio()

            def record():
                try:
                    while active():
                        chunk = audio.read()
                        if chunk:
                            self.peer.send_audio(ip, chunk)
                        else:
                            time.sleep(0.02)
                finally:
                    detach()

            mic = threading.Thread(target=record, daemon=True)
            mic.start()
            try:
                while active():
                    sender, chunk = self.peer.receive_audio()
                    if sender == ip and chunk:
                        audio.write(chunk)
            finally:
                mic.join(timeout=1)
        except Exception as error:
            message = f"Audio error: {error}. Allow the microphone permission."
            Clock.schedule_once(lambda _: self.log("App", message))
        finally:
            if audio:
                audio.close()
            detach()

    # ---------- incoming ----------
    @mainthread
    def on_net_message(self, ip, message):
        kind = message.get("type")
        if kind == "chat":
            if not self.ip_box.text.strip():
                self.ip_box.text = ip
            self.log("Friend", str(message.get("text", "")))
        elif kind == "call":
            if self.state != "idle":
                self.send_async(ip, "busy")
                return
            self.state, self.call_ip = "ringing", ip
            self.ip_box.text = ip
            self.call_btn.text = "Answer"
            self.status.text = f"Incoming call from {ip}"
        elif ip != self.call_ip:
            return
        elif kind == "accept" and self.state == "calling":
            self.start_call()
        elif kind == "busy":
            self.end_call("Friend is busy.")
        elif kind == "end":
            self.end_call("Friend ended the call.")

    def on_pause(self):
        return True

    def on_stop(self):
        self.state = "idle"
        if getattr(self, "peer", None):
            self.peer.close()


if __name__ == "__main__":
    TalkApp().run()
