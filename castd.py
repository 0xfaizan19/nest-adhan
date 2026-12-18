#!/usr/bin/env python3
"""Kitchen speaker control service (Google Cast), standard library only.

Runs as root from a LaunchDaemon because macOS Local Network privacy blocks unsigned
programs (Homebrew Python, the Claude Code CLI) from reaching devices on the home network.

HTTP on port 8766:
  From this Mac only (127.0.0.1):
    GET /status                    speaker volume and what's playing
    GET /play?url=<url>[&type=...] play an audio URL
    GET /play_file?name=<file>     play a file from the audio folder
    GET /volume?level=0-100
    GET /pause  /resume  /stop
  From the speaker (any address):
    GET /audio/<file>              serves files from the audio folder so the speaker can fetch them
"""
import json
import os
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8766
HOST = os.environ.get("CAST_HOST", "")  # your speaker's IP or mDNS name (see README)
AUDIO_DIR = sys.argv[1] if len(sys.argv) > 1 else "/tmp"
MEDIA_APP = "CC1AD845"  # Google's Default Media Receiver
NS_CONN = "urn:x-cast:com.google.cast.tp.connection"
NS_HEART = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECV = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+\.(m4a|mp3|wav|aac|ogg)$")
TYPES = {"m4a": "audio/mp4", "aac": "audio/aac", "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg"}


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# ---------- protobuf CastMessage, hand-encoded ----------
def _varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _str(field, s):
    data = s.encode()
    return _varint((field << 3) | 2) + _varint(len(data)) + data


def encode(src, dst, ns, payload):
    body = (_varint(1 << 3) + _varint(0) + _str(2, src) + _str(3, dst) + _str(4, ns)
            + _varint(5 << 3) + _varint(0) + _str(6, json.dumps(payload)))
    return struct.pack(">I", len(body)) + body


def decode(body):
    i, fields = 0, {}
    while i < len(body):
        key, shift = 0, 0
        while True:
            b = body[i]; i += 1
            key |= (b & 0x7F) << shift; shift += 7
            if not b & 0x80:
                break
        field, wt = key >> 3, key & 7
        if wt == 0:
            v, shift = 0, 0
            while True:
                b = body[i]; i += 1
                v |= (b & 0x7F) << shift; shift += 7
                if not b & 0x80:
                    break
            fields[field] = v
        elif wt == 2:
            n, shift = 0, 0
            while True:
                b = body[i]; i += 1
                n |= (b & 0x7F) << shift; shift += 7
                if not b & 0x80:
                    break
            fields[field] = body[i:i + n]; i += n
        else:
            break
    return fields


# ---------- finding the speaker ----------
def resolve():
    """The speaker's mDNS hostname (stable, from its device id) -> (ip, port)."""
    try:
        ip = socket.getaddrinfo(HOST, 8009, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError:
        raise RuntimeError("speaker not found on the network")
    return ip, 8009


# ---------- one Cast connection ----------
class Cast:
    def __init__(self):
        ip, port = resolve()
        raw = socket.create_connection((ip, port), timeout=8)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # Cast devices use self-signed certificates
        self.sock = ctx.wrap_socket(raw)
        self.local_ip = self.sock.getsockname()[0]
        self.req = 0
        self.buf = b""
        self.send("receiver-0", NS_CONN, {"type": "CONNECT"})

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass

    def send(self, dst, ns, payload):
        self.sock.sendall(encode("sender-0", dst, ns, payload))

    def recv(self, timeout):
        end = time.time() + timeout
        while True:
            if len(self.buf) >= 4:
                n = struct.unpack(">I", self.buf[:4])[0]
                if len(self.buf) >= 4 + n:
                    body, self.buf = self.buf[4:4 + n], self.buf[4 + n:]
                    f = decode(body)
                    ns = f.get(4, b"").decode()
                    try:
                        msg = json.loads(f.get(6, b"{}").decode())
                    except ValueError:
                        msg = {}
                    if ns == NS_HEART and msg.get("type") == "PING":
                        self.send(f.get(2, b"receiver-0").decode(), NS_HEART, {"type": "PONG"})
                        continue
                    return ns, msg
            left = end - time.time()
            if left <= 0:
                raise TimeoutError("speaker did not answer")
            self.sock.settimeout(left)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("speaker closed the connection")
            self.buf += chunk

    def request(self, dst, ns, payload, want, timeout=10):
        """Send a request and wait for a reply of type `want` (requestId match, or any 0 broadcast)."""
        self.req += 1
        payload = dict(payload, requestId=self.req)
        self.send(dst, ns, payload)
        end = time.time() + timeout
        while True:
            rns, msg = self.recv(max(0.1, end - time.time()))
            if msg.get("type") in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST", "LAUNCH_ERROR"):
                raise RuntimeError("speaker refused: %s" % msg.get("type"))
            if msg.get("type") == want and msg.get("requestId") in (self.req, 0, None):
                return msg

    def receiver_status(self):
        return self.request("receiver-0", NS_RECV, {"type": "GET_STATUS"}, "RECEIVER_STATUS")["status"]

    def media_app(self, launch):
        st = self.receiver_status()
        for app in st.get("applications", []):
            if app.get("appId") == MEDIA_APP:
                break
        else:
            if not launch:
                return None
            self.request("receiver-0", NS_RECV, {"type": "LAUNCH", "appId": MEDIA_APP}, "RECEIVER_STATUS", 20)
            for _ in range(20):
                st = self.receiver_status()
                apps = [a for a in st.get("applications", []) if a.get("appId") == MEDIA_APP and a.get("transportId")]
                if apps:
                    app = apps[0]
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError("media player did not start on the speaker")
        tid = app["transportId"]
        self.send(tid, NS_CONN, {"type": "CONNECT"})
        return app

    def media_status(self, tid):
        m = self.request(tid, NS_MEDIA, {"type": "GET_STATUS"}, "MEDIA_STATUS")
        return m.get("status") or []


LOCK = threading.Lock()


def with_cast(fn):
    with LOCK:
        c = Cast()
        try:
            return fn(c)
        finally:
            c.close()


def do_status(c):
    st = c.receiver_status()
    vol = st.get("volume", {})
    out = {"speaker": "Kitchen speaker", "volume": round(vol.get("level", 0) * 100),
           "muted": vol.get("muted", False),
           "app": ", ".join(a.get("displayName", "?") for a in st.get("applications", [])) or "idle"}
    app = c.media_app(launch=False)
    if app:
        ms = c.media_status(app["transportId"])
        if ms:
            out["player"] = ms[0].get("playerState")
            out["playing"] = (ms[0].get("media") or {}).get("contentId")
    return out


def do_play(url, ctype):
    def run(c):
        app = c.media_app(launch=True)
        media = {"contentId": url, "streamType": "BUFFERED", "contentType": ctype,
                 "metadata": {"metadataType": 0, "title": "From the Mac mini"}}
        c.request(app["transportId"], NS_MEDIA, {"type": "LOAD", "media": media, "autoplay": True},
                  "MEDIA_STATUS", 20)
        return {"ok": True, "playing": url}
    return run


def do_media_cmd(cmd):
    def run(c):
        app = c.media_app(launch=False)
        if not app:
            return {"ok": True, "note": "nothing playing"}
        if cmd == "STOP_APP":
            c.request("receiver-0", NS_RECV, {"type": "STOP", "sessionId": app["sessionId"]}, "RECEIVER_STATUS")
            return {"ok": True}
        ms = c.media_status(app["transportId"])
        if not ms:
            return {"ok": True, "note": "nothing playing"}
        c.request(app["transportId"], NS_MEDIA, {"type": cmd, "mediaSessionId": ms[0]["mediaSessionId"]},
                  "MEDIA_STATUS")
        return {"ok": True}
    return run


def do_volume(level):
    def run(c):
        c.request("receiver-0", NS_RECV, {"type": "SET_VOLUME", "volume": {"level": level / 100.0}},
                  "RECEIVER_STATUS")
        return {"ok": True, "volume": level}
    return run


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        log(self.client_address[0], fmt % a)

    def reply(self, code, obj):
        data = (json.dumps(obj) + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_audio(self, name):
        if not SAFE_NAME.match(name):
            return self.reply(404, {"error": "not found"})
        try:
            fd = os.open(os.path.join(AUDIO_DIR, name), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return self.reply(404, {"error": "not found"})
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not (st.st_mode & 0o170000 == 0o100000):
                return self.reply(404, {"error": "not found"})
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", TYPES[name.rsplit(".", 1)[1]])
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path.startswith("/audio/"):
            return self.serve_audio(u.path[len("/audio/"):])
        if self.client_address[0] != "127.0.0.1":
            return self.reply(403, {"error": "control is only allowed from this Mac"})
        try:
            if u.path == "/status":
                return self.reply(200, with_cast(do_status))
            if u.path == "/play":
                url = q.get("url", "")
                if not re.match(r"^https?://", url):
                    return self.reply(400, {"error": "url must start with http:// or https://"})
                return self.reply(200, with_cast(do_play(url, q.get("type", "audio/mpeg"))))
            if u.path == "/play_file":
                name = q.get("name", "")
                if not SAFE_NAME.match(name) or not os.path.isfile(os.path.join(AUDIO_DIR, name)):
                    return self.reply(404, {"error": "no such audio file"})

                def run(c):
                    url = "http://%s:%d/audio/%s" % (c.local_ip, PORT, name)
                    return do_play(url, TYPES[name.rsplit(".", 1)[1]])(c)
                return self.reply(200, with_cast(run))
            if u.path == "/volume":
                level = int(q.get("level", "-1"))
                if not 0 <= level <= 100:
                    return self.reply(400, {"error": "level must be 0-100"})
                return self.reply(200, with_cast(do_volume(level)))
            if u.path == "/pause":
                return self.reply(200, with_cast(do_media_cmd("PAUSE")))
            if u.path == "/resume":
                return self.reply(200, with_cast(do_media_cmd("PLAY")))
            if u.path == "/stop":
                return self.reply(200, with_cast(do_media_cmd("STOP_APP")))
            return self.reply(404, {"error": "unknown command"})
        except Exception as e:
            log("error:", repr(e))
            return self.reply(502, {"error": str(e)})


if __name__ == "__main__":
    if not HOST:
        sys.exit("Set CAST_HOST to your speaker's IP address or .local name (see README).")
    log("kitchen speaker service starting, audio folder", AUDIO_DIR)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
