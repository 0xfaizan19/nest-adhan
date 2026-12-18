#!/usr/bin/env python3
"""Adhan app: plays the adhan on the Kitchen speaker at each prayer time, plus a phone web app.

Standard library only (runs on Apple's python3 as a LaunchAgent). Playback goes through the
speaker service (castd.py) at 127.0.0.1:8766. Phone app: http://<your-mac>.local:8767
"""
import copy
import json
import math
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8767
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "data")
AUDIO_DIR = "/Users/Shared/kitchen-speaker"
SETTINGS = os.path.join(DATA, "settings.json")
SPEAKER = "http://127.0.0.1:8766"
PRAYERS = ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"]
AUDIO_RE = re.compile(r"^adhan-[A-Za-z0-9._-]+\.(mp3|m4a|aac|wav|ogg)$")

DEFAULTS = {
    "place": os.environ.get("ADHAN_PLACE", "Makkah"),
    "lat": float(os.environ.get("ADHAN_LAT", "21.4225")), "lon": float(os.environ.get("ADHAN_LON", "39.8262")),
    "method": "ISNA", "fajr_angle": 15.0, "isha_angle": 15.0, "asr_factor": 2,  # 2 = Hanafi
    "offsets": {p: 0 for p in PRAYERS},  # minutes, to match a mosque timetable if needed
    "audio": {"regular": None, "fajr": None},
    "prayers": {p: {"on": True, "volume": 50} for p in PRAYERS},
}


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# ---------------- settings ----------------
LOCK = threading.Lock()


def load():
    s = copy.deepcopy(DEFAULTS)
    try:
        with open(SETTINGS) as f:
            saved = json.load(f)
        for k, v in saved.items():
            if isinstance(v, dict) and isinstance(s.get(k), dict):
                for kk, vv in v.items():
                    if isinstance(vv, dict) and isinstance(s[k].get(kk), dict):
                        s[k][kk].update(vv)
                    else:
                        s[k][kk] = vv
            else:
                s[k] = v
    except (OSError, ValueError):
        pass
    return s


def save(s):
    os.makedirs(DATA, exist_ok=True)
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1, ensure_ascii=False)
    os.replace(tmp, SETTINGS)


# ---------------- prayer times (PrayTimes.org algorithm) ----------------
def dsin(d): return math.sin(math.radians(d))
def dcos(d): return math.cos(math.radians(d))
def dtan(d): return math.tan(math.radians(d))
def darcsin(x): return math.degrees(math.asin(x))
def darccos(x): return math.degrees(math.acos(x))
def darctan2(y, x): return math.degrees(math.atan2(y, x))
def darccot(x): return math.degrees(math.atan(1.0 / x))
def fix(a, b): a = a - b * math.floor(a / b); return a + b if a < 0 else a


def julian(y, m, d):
    if m <= 2:
        y -= 1; m += 12
    a = math.floor(y / 100); b = 2 - a + math.floor(a / 4)
    return math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + d + b - 1524.5


def sun(jd):
    D = jd - 2451545.0
    g = fix(357.529 + 0.98560028 * D, 360)
    q = fix(280.459 + 0.98564736 * D, 360)
    L = fix(q + 1.915 * dsin(g) + 0.020 * dsin(2 * g), 360)
    e = 23.439 - 0.00000036 * D
    ra = fix(darctan2(dcos(e) * dsin(L), dcos(L)) / 15, 24)
    return darcsin(dsin(e) * dsin(L)), q / 15 - ra  # declination, equation of time


def utc_offset_hours(d):
    t = time.mktime((d.year, d.month, d.day, 12, 0, 0, 0, 0, -1))
    return time.localtime(t).tm_gmtoff / 3600.0


def prayer_times(d, s):
    """Returns {name: datetime (local, naive)} for Fajr, Sunrise, Dhuhr, Asr, Maghrib, Isha."""
    lat, lng = s["lat"], s["lon"]
    jd = julian(d.year, d.month, d.day) - lng / (15 * 24.0)

    def mid(t):
        return fix(12 - sun(jd + t)[1], 24)

    def angle_time(angle, t, ccw=False):
        decl = sun(jd + t)[0]
        x = (-dsin(angle) - dsin(decl) * dsin(lat)) / (dcos(decl) * dcos(lat))
        if abs(x) > 1:
            return float("nan")
        T = darccos(x) / 15.0
        return mid(t) + (-T if ccw else T)

    def asr(factor, t):
        decl = sun(jd + t)[0]
        return angle_time(-darccot(factor + dtan(abs(lat - decl))), t)

    t = {"Fajr": 5, "Sunrise": 6, "Dhuhr": 12, "Asr": 13, "Sunset": 18, "Isha": 18}
    p = {k: v / 24.0 for k, v in t.items()}
    t = {
        "Fajr": angle_time(s["fajr_angle"], p["Fajr"], True),
        "Sunrise": angle_time(0.833, p["Sunrise"], True),
        "Dhuhr": mid(p["Dhuhr"]),
        "Asr": asr(s["asr_factor"], p["Asr"]),
        "Sunset": angle_time(0.833, p["Sunset"]),
        "Isha": angle_time(s["isha_angle"], p["Isha"]),
    }
    tz = utc_offset_hours(d)
    t = {k: v + tz - lng / 15.0 for k, v in t.items()}
    # high-latitude safety net (angle-based), for summer nights when the sun stays near the horizon
    night = fix(t["Sunrise"] - t["Sunset"], 24)
    fp, ip = s["fajr_angle"] / 60.0 * night, s["isha_angle"] / 60.0 * night
    if math.isnan(t["Fajr"]) or fix(t["Sunrise"] - t["Fajr"], 24) > fp:
        t["Fajr"] = t["Sunrise"] - fp
    if math.isnan(t["Isha"]) or fix(t["Isha"] - t["Sunset"], 24) > ip:
        t["Isha"] = t["Sunset"] + ip
    t["Maghrib"] = t["Sunset"]
    out = {}
    base = datetime(d.year, d.month, d.day)
    for k in ["Fajr", "Sunrise", "Dhuhr", "Asr", "Maghrib", "Isha"]:
        mins = math.floor(t[k] * 60 + 0.5) + int(s["offsets"].get(k, 0) or 0)
        out[k] = base + timedelta(minutes=mins)
    return out


# ---------------- speaker ----------------
def speaker(path, timeout=40):
    with urllib.request.urlopen(SPEAKER + path, timeout=timeout) as r:
        return json.loads(r.read().decode())


PLAY_LOCK = threading.Lock()
STATE = {"playing": None}  # prayer name while an adhan is playing


def play_adhan(prayer, s):
    key = "fajr" if prayer == "Fajr" and s["audio"].get("fajr") else "regular"
    name = s["audio"].get(key)
    if not name or not os.path.isfile(os.path.join(AUDIO_DIR, name)):
        log("skip %s: no adhan recording chosen yet" % prayer)
        return False, "No adhan recording chosen yet"
    vol = int(s["prayers"][prayer]["volume"])
    threading.Thread(target=_play, args=(prayer, name, vol), daemon=True).start()
    return True, "Playing"


def _play(prayer, name, vol):
    if not PLAY_LOCK.acquire(blocking=False):
        log("skip %s: an adhan is already playing" % prayer)
        return
    try:
        before = None
        try:
            before = speaker("/status").get("volume")
        except Exception as e:
            log("status failed:", e)
        speaker("/volume?level=%d" % vol)
        speaker("/play_file?name=" + urllib.parse.quote(name))
        STATE["playing"] = prayer
        log("adhan %s: playing %s at volume %d" % (prayer, name, vol))
        time.sleep(8)
        end = time.time() + 15 * 60
        while time.time() < end:
            try:
                st = speaker("/status")
                if st.get("player") not in ("PLAYING", "BUFFERING") or name not in (st.get("playing") or ""):
                    break
            except Exception:
                pass
            time.sleep(5)
        if before is not None:
            try:
                speaker("/volume?level=%d" % before)
            except Exception as e:
                log("volume restore failed:", e)
        log("adhan %s: finished, volume back to %s" % (prayer, before))
    except Exception as e:
        log("adhan %s failed: %r" % (prayer, e))
    finally:
        STATE["playing"] = None
        PLAY_LOCK.release()


# ---------------- scheduler ----------------
def scheduler():
    done = set()
    while True:
        try:
            now = datetime.now()
            with LOCK:
                s = load()
            times = prayer_times(now.date(), s)
            for p in PRAYERS:
                key = (now.date().isoformat(), p)
                if key in done:
                    continue
                # play within 3 minutes of the time (skip if the Mac was asleep and it's later than that)
                if times[p] <= now < times[p] + timedelta(minutes=3):
                    done.add(key)
                    if s["prayers"][p]["on"]:
                        play_adhan(p, s)
                    else:
                        log("%s time, adhan switched off" % p)
            done = {k for k in done if k[0] >= (now.date() - timedelta(days=1)).isoformat()}
        except Exception as e:
            log("scheduler error: %r" % e)
        time.sleep(10)


# ---------------- web app ----------------
def state():
    with LOCK:
        s = load()
    now = datetime.now()
    today = prayer_times(now.date(), s)
    tomorrow = prayer_times(now.date() + timedelta(days=1), s)
    nxt = None
    for p in PRAYERS:
        if today[p] > now:
            nxt = {"name": p, "at": today[p].timestamp()}
            break
    if not nxt:
        nxt = {"name": "Fajr", "at": tomorrow["Fajr"].timestamp()}
    past = [today[p] for p in PRAYERS if today[p] <= now]
    prev = past[-1] if past else prayer_times(now.date() - timedelta(days=1), s)["Isha"]
    nxt["prev_at"] = prev.timestamp()
    nxt["time"] = (today.get(nxt["name"]) if today[nxt["name"]] > now else tomorrow["Fajr"]).strftime("%-I:%M %p")
    files = sorted(f for f in os.listdir(AUDIO_DIR) if AUDIO_RE.match(f)) if os.path.isdir(AUDIO_DIR) else []
    fmt = lambda dt: dt.strftime("%-I:%M %p")
    return {
        "place": s["place"], "method": "ISNA · Hanafi Asr" if s["asr_factor"] == 2 else "ISNA",
        "date": now.strftime("%A, %B %-d"), "now": now.timestamp(),
        "times": {k: fmt(v) for k, v in today.items()},
        "next": nxt, "prayers": s["prayers"], "audio": s["audio"], "files": files,
        "playing": STATE["playing"],
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        if not isinstance(body, bytes):
            body = (json.dumps(body, ensure_ascii=False) + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body(self, limit=1 << 16):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        return self.rfile.read(n)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "adhan.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/state":
            return self.send(200, state())
        self.send(404, {"error": "not found"})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if u.path == "/api/prayer":
                d = json.loads(self.body() or b"{}")
                p = d.get("prayer")
                if p not in PRAYERS:
                    return self.send(400, {"error": "unknown prayer"})
                with LOCK:
                    s = load()
                    if "on" in d:
                        s["prayers"][p]["on"] = bool(d["on"])
                    if "volume" in d:
                        s["prayers"][p]["volume"] = max(0, min(100, int(d["volume"])))
                    save(s)
                log("settings: %s %s" % (p, s["prayers"][p]))
                return self.send(200, state())
            if u.path == "/api/audio":
                d = json.loads(self.body() or b"{}")
                with LOCK:
                    s = load()
                    for k in ("regular", "fajr"):
                        if k in d:
                            v = d[k] or None
                            if v and not AUDIO_RE.match(v):
                                return self.send(400, {"error": "bad file"})
                            s["audio"][k] = v
                    save(s)
                log("settings: audio %s" % s["audio"])
                return self.send(200, state())
            if u.path == "/api/play":
                d = json.loads(self.body() or b"{}")
                p = d.get("prayer", "Dhuhr")
                if p not in PRAYERS:
                    return self.send(400, {"error": "unknown prayer"})
                with LOCK:
                    s = load()
                ok, msg = play_adhan(p, s)
                return self.send(200 if ok else 409, {"ok": ok, "message": msg})
            if u.path == "/api/stop":
                speaker("/stop")
                return self.send(200, {"ok": True})
            if u.path == "/api/upload":
                raw = os.path.basename(q.get("name", "adhan.mp3"))
                stem, ext = os.path.splitext(raw)
                ext = ext.lower().lstrip(".")
                if ext not in ("mp3", "m4a", "aac", "wav", "ogg"):
                    return self.send(400, {"error": "Use an MP3 or M4A file"})
                stem = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-")[:40] or "upload"
                name = "adhan-%s.%s" % (stem, ext)
                data = self.body(limit=40 << 20)
                with open(os.path.join(AUDIO_DIR, name), "wb") as f:
                    f.write(data)
                os.chmod(os.path.join(AUDIO_DIR, name), 0o644)
                log("uploaded %s (%d bytes)" % (name, len(data)))
                return self.send(200, dict(state(), uploaded=name))
            self.send(404, {"error": "not found"})
        except Exception as e:
            log("api error: %r" % e)
            self.send(500, {"error": str(e)})


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    log("adhan app starting; today:", {k: v.strftime("%H:%M") for k, v in prayer_times(date.today(), load()).items()})
    threading.Thread(target=scheduler, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
