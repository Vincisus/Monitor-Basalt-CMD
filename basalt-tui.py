#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Monitor Basalt CMD — monitor da terminale fedele alla web UI di Basalt.

Stessi dati della pagina web (api/state/stream + api/logs/stream), stessa logica
(valori, colori "ember", tier, totali), resa in testo con colori ANSI 24 bit.
Solo libreria standard di Python 3.7+: Windows, Linux e macOS.

Uso:
    python basalt-tui.py                 # trova da solo Basalt sul PC (porte 8080, 8090, ...)
    python basalt-tui.py --port 8090     # porta precisa su questo PC
    python basalt-tui.py --url URL       # server su un altro PC (es. http://192.168.1.20:8080)
    python basalt-tui.py --key CHIAVE    # chiave API se il server la richiede
    python basalt-tui.py --ascii         # caratteri semplici (se il font del cmd mostra quadratini)
    python basalt-tui.py --braille      # curve morbide (font: Cascadia, Sarasa, Iosevka...)
    python basalt-tui.py --once          # stampa un fotogramma ed esce (test)

Tasti:
    1-4   schede: Richieste / Slot / Hardware / Log      L  scheda Log
    b     benchmark: 4 prompt fissi (come bench.sh della web UI)
    s     migliori della sessione: decodifica e prefill
    m     modelli: carica o spegne il modello
    i     indirizzo del server e percorso del modello
    g     mostra/nascondi la scritta BASALT in alto
    w     filtro log: tutti / solo avvisi
    ↑ ↓   scorri il log (PgUp/PgDn),  f  torna in coda all'ultima riga
    q     esci
"""
import sys
import os
import json
import time
import math
import re
import argparse
import threading
import urllib.request
import urllib.error
from collections import deque
from datetime import datetime

IS_WIN = os.name == "nt"
if IS_WIN:
    import ctypes
    import msvcrt

# ---------------------------------------------------------------- colori (dagli CSS di Basalt)
ACC   = (255, 122, 61)    # --accent  #FF7A3D
WARN  = (233, 195, 65)    # --sulfur  #E9C341
ERR   = (217, 58, 91)     # --garnet  #D93A5B
OK    = (163, 184, 75)    # --olivine #A3B84B
VRAM  = (194, 202, 208)   # --t-vram  #C2CAD0
PEER  = (154, 134, 224)   # --t-peer  #9A86E0
CPUC  = (94, 106, 117)    # --t-cpu   #5E6A75
KVC   = (110, 156, 201)   # --glass   #6E9CC9
FG    = (167, 176, 184)   # --fg-2    #A7B0B8
FG2   = (126, 137, 147)   # --fg-3    #7E8993
MUT   = (86, 97, 108)     # --basalt-500
DARK  = (18, 22, 26)      # --basalt-800 (celle "off GPU" della mappa)
BG    = (9, 11, 13)       # --basalt-950
RST = "\x1b[0m"

# scala "ember" dei numeri live, identica alla web UI (HEAT di app.js)
HEAT = [(0, (42, 51, 60)), (.30, (90, 42, 30)), (.48, (184, 64, 26)),
        (.64, (242, 102, 43)), (.82, (255, 181, 71)), (1, (255, 241, 214))]


def heat_at(t):
    t = max(0.0, min(1.0, t))
    for i in range(1, len(HEAT)):
        if HEAT[i][0] >= t:
            a, b = HEAT[i - 1], HEAT[i]
            f = 0 if b[0] == a[0] else (t - a[0]) / (b[0] - a[0])
            return tuple(round(a[1][k] + (b[1][k] - a[1][k]) * f) for k in range(3))
    return HEAT[-1][1]


def blend(c1, c2, f):
    f = max(0.0, min(1.0, f))
    return tuple(round(a + (b - a) * f) for a, b in zip(c1, c2))


def C(c, s, bold=False, dim=False):
    """testo colorato (no-op se s è vuoto)"""
    if not s:
        return ""
    pre = "\x1b[38;2;%d;%d;%dm" % c
    if bold:
        pre += "\x1b[1m"
    if dim:
        pre += "\x1b[2m"
    return pre + s + RST


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def vlen(s):
    return len(ANSI_RE.sub("", s))


def pad(s, w):
    """tronca o completa una riga alla larghezza visibile w"""
    n = vlen(s)
    if n > w:
        # tronca tenendo i codici ANSI: taglia sui caratteri visibili
        out, count, i = [], 0, 0
        while i < len(s) and count < w:
            m = ANSI_RE.match(s, i)
            if m:
                out.append(m.group(0))
                i = m.end()
            else:
                out.append(s[i])
                i += 1
                count += 1
        out.append(RST)
        return "".join(out)
    return s + " " * (w - n)


# ---------------------------------------------------------------- formattazione numeri (italiano)
def num(v, d=0):
    if v is None or not isinstance(v, (int, float)) or not math.isfinite(v):
        return "-"
    s = "%.*f" % (d, abs(v))
    if "." in s:
        a, b = s.split(".")
    else:
        a, b = s, ""
    # separatore mille italiano ".", decimale ","
    a = re.sub(r"\B(?=(\d{3})+(?!\d))", ".", a)
    return ("-" if v < 0 else "") + a + (("," + b) if b else "")


def fmt(v, d=0):
    return num(v, d)


def kt(n):
    """41.2k · 262k · 1.3M (come kt di app.js)"""
    if not isinstance(n, (int, float)) or not math.isfinite(n):
        return "-"
    if n >= 1e6:
        s = "%.1f" % (n / 1e6)
        return s.rstrip("0").rstrip(".") + "M"
    if n >= 100000:
        return "%dk" % round(n / 1000)
    if n >= 1000:
        return "%.1fk" % (n / 1000)
    return str(int(n))


def big(n):
    return kt(n)


def lim(n):
    return kt(n) if n >= 10000 else fmt(n)


def dur(ms):
    if not isinstance(ms, (int, float)) or ms <= 0:
        return "-"
    if ms < 60000:
        return "%d s" % round(ms / 1000)
    if ms < 3600000:
        return "%d min" % round(ms / 60000)
    return "%.1f h" % (ms / 3600000)


def gib(n):
    return num(n / 1024 ** 3, 1) if isinstance(n, (int, float)) else "-"


def usd(v):
    if not isinstance(v, (int, float)) or v == 0:
        return "$0"
    if v < 0.01:
        return "$%.4f" % v
    if v < 1:
        return "$%.3f" % v
    if v < 100:
        return "$%.2f" % v
    return "$" + fmt(v, 2)


def clock(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def short_gpu(s):
    return re.sub(r"^(NVIDIA\s+|GeForce\s+)", "", str(s or ""), flags=re.I)


def short_cpu(s):
    s = str(s or "")
    m = re.match(r".*Family \d+ Model \d+.*?(AuthenticAMD|GenuineIntel)", s)
    if m:   # nome grezzo di Windows (es. "AMD64 Family 25 Model 33 Stepping 2, AuthenticAMD")
        return "CPU AMD" if m.group(1) == "AuthenticAMD" else "CPU Intel"
    s = re.sub(r"\((R|TM)\)", "", s, flags=re.I)
    s = re.sub(r"\s+\d+-Core Processor$", "", s, flags=re.I)
    s = re.sub(r"\s+CPU\s+@.*$", "", s, flags=re.I)
    s = re.sub(r"\s+Processor$", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- graphici a caratteri
STEPS = [10, 20, 50, 100, 120, 150, 160, 200, 250, 300, 400, 500, 600, 800, 1000,
         1200, 1500, 2000, 3000, 4000, 5000, 8000, 10000, 16000, 20000, 32000, 50000]


def nice(v):
    for s in STEPS:
        if s >= v * 1.15:
            return s
    return math.ceil(v * 1.15 / 10000) * 10000


class Glyphs:
    def __init__(self, ascii_mode):
        self.ramp = " .:-=+*#" if ascii_mode else "▁▂▃▄▅▆▇█"
        self.fill = "#" if ascii_mode else "█"
        self.empty = "." if ascii_mode else "░"
        self.bar = "=" if ascii_mode else "█"
        self.bar_empty = "-" if ascii_mode else "░"
        self.sep = "-" if ascii_mode else "─"
        self.dq = "|" if ascii_mode else "│"
        self.sec = "|" if ascii_mode else "▎"
        self.dot = "*" if ascii_mode else "●"
        self.up = "^" if ascii_mode else "↑"
        self.down = "v" if ascii_mode else "↓"
        self.live = ">" if ascii_mode else "▶"
        self.braille = False   # grafici a punti braille (decide main())


G = Glyphs(False)


def spark(series, width, hi=None, color=None, dim_zero=False):
    """sparkline a caratteri: ultimi `width` campioni, 0 = piano, None = vuoto"""
    series = list(series or [])[-width:]
    series = [None] * (width - len(series)) + series
    vals = [v for v in series if isinstance(v, (int, float)) and math.isfinite(v)]
    if hi is None:
        hi = nice(max([40] + vals)) if vals else 10
    ramp = G.ramp
    out = []
    for v in series:
        if not isinstance(v, (int, float)) or not math.isfinite(v):
            out.append(" ")
        else:
            idx = int(max(0.0, min(1.0, v / hi)) * (len(ramp) - 1) + 0.499)
            if idx == 0 and dim_zero and v <= 0:
                out.append(" ")
            else:
                out.append(ramp[idx])
    s = "".join(out)
    return C(color or FG2, s) if color else C(FG2, s)


def hbar(frac, width, color=ACC, fill=None, empty=None):
    frac = max(0.0, min(1.0, frac or 0))
    n = round(frac * width)
    f = fill or G.bar
    e = empty or G.bar_empty
    track = blend(BG, color, 0.16)
    return C(color, f * n) + C(track, e * (width - n))


def stacked_bar(parts, width, color=None):
    """parts: [(frazione, colore), ...] -> barra impilata"""
    total = sum(p[0] for p in parts) or 1
    widths = [max(0, round(p[0] / total * width)) for p in parts]
    # aggiusta l'arrotondamento
    diff = width - sum(widths)
    if widths and diff:
        widths[0] += diff
    s = ""
    for (frac, col), w in zip(parts, widths):
        s += C(col, G.fill * w)
    used = sum(widths)
    if used < width:
        s += C(MUT, G.bar_empty * (width - used))
    return s


# ---------------------------------------------------------------- letture SSR/SSE
def http_get_lines(url, key, timeout=15):
    """apre una GET e restituisce un iterator di righe testuale (byte -> str)"""
    import urllib.request
    headers = {}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, headers=headers)
    resp = urllib.request.urlopen(req, timeout=timeout)

    def gen():
        buf = b""
        try:
            while True:
                chunk = resp.read(1)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    yield line.decode("utf-8", "replace").rstrip("\r")
        finally:
            try:
                resp.close()
            except Exception:
                pass
    return gen()


def sse_events(lines):
    """parser SSE minimale: event/data/multi-linee, dispatch su riga vuota"""
    ev, data = None, []
    for line in lines:
        if line == "":
            if data:
                yield ev or "message", "\n".join(data)
            ev, data = None, []
        elif line.startswith(":"):
            continue  # comment/keepalive
        elif line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))


# ---------------------------------------------------------------- ricerca del server
# Porte provate quando non si indica --url/--port: 8080 è quella di serie di Basalt.
DEFAULT_PORTS = (8080, 8090, 8081, 8000, 8888)


def probe_basalt(base, key="", timeout=1.5):
    """il dict di /health se all'indirizzo risponde Basalt, altrimenti None"""
    req = urllib.request.Request(base.rstrip("/") + "/health")
    if key:
        req.add_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:   # 503 = Basalt in avvio, 401 = serve la chiave
        try:
            raw = e.read()
        except Exception:
            raw = b""
        if e.code == 401:
            return {"service": "basalt", "api_key": True, "locked": True}
    except Exception:
        return None
    try:
        j = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None
    if isinstance(j, dict) and (j.get("service") in ("basalt", "strata") or
                                ("loaded" in j and "max_context" in j)):
        return j
    return None


def discover(candidates, key=""):
    """prova tutti gli indirizzi in parallelo; restituisce il primo (in ordine) che è Basalt"""
    found = {}

    def one(u):
        found[u] = probe_basalt(u, key)

    ts = [threading.Thread(target=one, args=(u,), daemon=True) for u in candidates]
    for t in ts:
        t.start()
    deadline = time.time() + 3.0
    for t in ts:
        t.join(max(0.0, deadline - time.time()))
    for u in candidates:
        if found.get(u):
            return u, found[u]
    return None, None


class BasaltClient:
    """due thread: stato (api/state/stream) e log (api/logs/stream), retry ogni 2 s.
    Senza indirizzo fisso cerca Basalt sulle porte note a ogni nuovo tentativo."""

    def __init__(self, candidates, auto, ctx, logs_buf, state):
        self.candidates = list(candidates)
        self.auto = auto              # True: l'indirizzo va cercato
        self.ctx = ctx                # {"url", "key"} condiviso con la UI (bench, modelli, info)
        self.key = ctx.get("key", "")
        self.logs_buf = logs_buf      # deque di righe log
        self.state = state            # dict condiviso {M, status, ts}
        state.setdefault("log_count", 0)
        state.setdefault("warn_count", 0)
        state["searched"] = self.candidates
        self.lock = state["lock"]
        self._stop = threading.Event()
        if not auto:
            ctx["url"] = self.candidates[0]

    def stop(self):
        self._stop.set()

    def start(self):
        threading.Thread(target=self._run_state, daemon=True).start()
        threading.Thread(target=self._run_logs, daemon=True).start()

    def _set_status(self, s):
        with self.lock:
            self.state["status"] = s

    def _wait(self, secs=2.0):
        for _ in range(int(secs * 10)):
            if self._stop.is_set():
                return True
            time.sleep(0.1)
        return self._stop.is_set()

    def _locate(self):
        """indirizzo da usare in questo tentativo (None se non trovato)"""
        if not self.auto:
            info = probe_basalt(self.ctx["url"], self.key, timeout=3)
            if info and info.get("locked") and not self.key:
                self._set_status("locked")
            return self.ctx["url"]
        self._set_status("searching")
        url, info = discover(self.candidates, self.key)
        if not url:
            return None
        if info.get("locked") and not self.key:
            self.ctx["url"] = url
            self._set_status("locked")
            return None
        self.ctx["url"] = url
        return url

    def _run_state(self):
        while not self._stop.is_set():
            locked = False
            try:
                url = self._locate()
                if url:
                    self._set_status("connecting")
                    lines = http_get_lines(url + "/api/state/stream", self.key)
                    for ev, data in sse_events(lines):
                        if self._stop.is_set():
                            return
                        if ev == "state":
                            try:
                                M = json.loads(data)
                            except Exception:
                                continue
                            with self.lock:
                                self.state["M"] = M
                                self.state["ts"] = time.time()
                            self._set_status("live")
                else:
                    locked = self.state.get("status") == "locked"
            except urllib.error.HTTPError as e:
                locked = e.code == 401
            except Exception:
                pass
            with self.lock:
                self.state["tries"] = self.state.get("tries", 0) + 1
            self._set_status("locked" if locked else "offline")
            if self._wait(2.0):
                return

    def _run_logs(self):
        last_id = None
        instance = None
        while not self._stop.is_set():
            url = self.ctx.get("url")
            if not url or self.state.get("status") not in ("live", "connecting"):
                self._set_status_logs("connecting")
                if self._wait(0.5):
                    return
                continue
            try:
                self._set_status_logs("connecting")
                q = ""
                if last_id is not None:
                    q = "?after=%d&instance=%s" % (last_id, instance or "")
                lines = http_get_lines(url + "/api/logs/stream" + q, self.key)
                for ev, data in sse_events(lines):
                    if self._stop.is_set():
                        return
                    if ev != "logs":
                        continue
                    try:
                        d = json.loads(data)
                    except Exception:
                        continue
                    reset = d.get("reset") or (instance is not None and d.get("instance_id") != instance)
                    if reset:
                        with self.lock:
                            self.logs_buf.clear()
                            self.state["log_count"] = 0
                            self.state["warn_count"] = 0
                            self.state["log_reset"] = True
                        last_id = None
                    instance = d.get("instance_id")
                    if d.get("dropped"):
                        with self.lock:
                            self.logs_buf.append({"t": time.time(), "src": "srv", "lvl": "warn",
                                                  "msg": "alcune righe di log sono state scartate"})
                    fresh = [l for l in (d.get("lines") or []) if last_id is None or l.get("id", 0) > last_id]
                    if fresh:
                        with self.lock:
                            self.logs_buf.extend(fresh)
                            self.state["log_count"] = self.state.get("log_count", 0) + len(fresh)
                            self.state["warn_count"] = self.state.get("warn_count", 0) + sum(
                                1 for l in fresh if l.get("lvl") in ("warn", "err"))
                            while len(self.logs_buf) > 2000:
                                self.logs_buf.popleft()
                    if d.get("next") is not None:
                        last_id = d["next"]
                    self._set_status_logs("live")
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    self._set_status_logs("locked")
                    if self._wait(2.0):
                        return
                    continue
            except Exception:
                pass
            self._set_status_logs("offline")
            if self._wait(2.0):
                return

    def _set_status_logs(self, s):
        with self.lock:
            self.state["log_status"] = s


# ---------------------------------------------------------------- logica shared (dalla web UI)
MIN_READ = 512


def is_num(v):
    return isinstance(v, (int, float)) and math.isfinite(v)


def read_of(r):
    return (r.get("prompt_tokens") or 0) - min(r.get("reused") or 0, r.get("prompt_tokens") or 0)


def real_read(r):
    return (r.get("prompt_ms") or 0) > 0 and read_of(r) >= MIN_READ


def read_rate(r):
    return read_of(r) / (r["prompt_ms"] / 1000)


def best_read(best, reqs):
    if best and best.get("prefill"):
        return best["prefill"]
    top = None
    for r in reqs or []:
        if real_read(r) and (top is None or read_rate(r) > read_rate(top)):
            top = r
    if top:
        return {"tok_s": read_rate(top), "id": top["id"], "read_tokens": read_of(top),
                "time": top["time"], "recent": True}
    return None


def heat_top(best, v):
    return max(400, math.ceil(max(best or 0, v or 0) * 1.1 / 100) * 100)


def accept_pct(s):
    if (s.get("drafts_offered") or 0) > 20:
        return round((s.get("drafts_accepted") or 0) / s["drafts_offered"] * 100)
    return None


def prefix_hit(s):
    if is_num(s.get("reused")) and (s.get("prompt_tokens") or 0) > 0:
        return round(s["reused"] / s["prompt_tokens"] * 100)
    return None


def short_log(msg):
    """come shortLog di app.js: accorcia le righe della cache conversazione"""
    k = lambda n: kt(n)
    g = lambda b: "%.1f" % (b / 1024 ** 3)
    m = re.search(r"conversation cache: parked (\d+) tokens in [\d.]+ ms; parked=(\d+) bytes=(\d+)", msg)
    if m:
        return "cache conversazione: %s token parcheggiati in %s ms; parcheggiati=%s = %s GiB" % (
            k(int(m.group(1))), m.group(2), m.group(3), g(int(m.group(4))))
    m = re.search(r"conversation cache: restored (\d+) tokens \(\w+\) in ([\d.]+) ms", msg)
    if m:
        return "cache conversazione: ripristinati %s token in %d ms" % (k(int(m.group(1))), round(float(m.group(2))))
    return msg


SRC_IT = {"srv": "server", "eng": "motore"}


def ep(path):
    return str(path or "-").replace("/v1/", "").replace("chat/completions", "chat")


# ---------------------------------------------------------------- renderer

class UIState:
    def __init__(self):
        self.tab = "req"          # req | slots | hw | logs
        self.warn_only = False
        self.scroll = 0           # righe sopra il fondo del log (0 = in coda)
        self.quit = False
        self.last_draw = 0.0
        self.W = 120
        self.H = 30
        self.overlay = None       # None | "best" | "bench" | "models" | "info"
        self.logo = True          # scritta BASALT in alto (tasto g)
        self.model_sel = 0        # modello scelto nel pannello Modelli
        self.msg = ""             # esito delle operazioni sui modelli
        self.msg_col = OK
        self.msg_op = False       # POST load/unload in corso
        self.props = {}           # /props: percorso del modello ecc.
        self.state = None         # riferimento allo stato condiviso
        self.ctx = {"url": "", "key": ""}
        self.bench = {"active": False, "rows": {}, "msg": "", "results": None, "abort": None}
        self.font = ""          # nome del font della console (pannello Info)
        self.auto = True        # indirizzo trovato da solo (nessun --url/--port)


def sep_line(W, ch=None):
    return C(MUT, (ch or G.sep) * W)


def sec(title):
    return C(ACC, G.sec) + " " + C(FG, title, bold=True)


def sec_right(title, right, W):
    t = C(ACC, G.sec) + " " + C(FG, title, bold=True)
    r = C(FG2, right)
    gap = W - vlen(t) - vlen(r) - 1
    if gap < 1:
        return t
    return t + " " * gap + r


# ---------------------------------------------------------------- logo (ANSI Shadow)
# "BASALT" in block letters, one ember gradient across the whole word (same ramp as
# the web share card): deep ember on the left, hot yellow on the right. CP437-safe.
LOGO_ROWS = [
    "██████╗  █████╗ ███████╗ █████╗ ██╗     ████████╗",
    "██╔══██╗██╔══██╗██╔════╝██╔══██╗██║     ╚══██╔══╝",
    "██████╔╝███████║███████╗███████║██║        ██║   ",
    "██╔══██╗██╔══██║╚════██║██╔══██║██║        ██║   ",
    "██████╔╝██║  ██║███████║██║  ██║███████╗   ██║   ",
    "╚═════╝ ╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝╚══════╝   ╚═╝   ",
]
LOGO_W = 49


def share_ramp(t):
    """the web share card's ember ramp: 0 deep ember -> .5 ember -> 1 hot yellow."""
    st = [(0, (184, 64, 26)), (.5, (242, 102, 43)), (1, (255, 181, 71))]
    t = max(0.0, min(1.0, t))
    for i in range(1, len(st)):
        if t <= st[i][0]:
            a, b = st[i - 1], st[i]
            u = (t - a[0]) / (b[0] - a[0]) if b[0] != a[0] else 0
            return tuple(round(a[1][k] + (b[1][k] - a[1][k]) * u) for k in range(3))
    return st[-1][1]


def render_logo(W):
    if W < LOGO_W + 4:
        return []
    margin = (W - LOGO_W) // 2
    out = []
    for row in LOGO_ROWS:
        parts = [" " * margin]
        run, run_col = "", None
        for x, ch in enumerate(row):
            if ch == " ":
                if run:
                    parts.append(C(run_col, run))
                    run = ""
                parts.append(" ")
                continue
            col = share_ramp(x / (LOGO_W - 1))
            if col != run_col:
                if run:
                    parts.append(C(run_col, run))
                    run = ""
                run_col = col
            run += ch
        if run:
            parts.append(C(run_col, run))
        out.append("".join(parts))
    return out


# ---------------------------------------------------------------- overlay (modali)
def _bchars():
    if G.sep == "-":
        return "+", "+", "+", "+", "-", "|"
    return "┌", "┐", "└", "┘", "─", G.dq


def pad_center(s, w):
    vl = vlen(s)
    if vl >= w:
        return s
    left = (w - vl) // 2
    return " " * left + s + " " * (w - vl - left)


def render_overlay(title, content, hints, W, H):
    """centered dialog: bordered box, title in the top border, hints inside the bottom."""
    bw = min(W - 2, 96)
    if bw < 24:
        bw = max(12, W - 2)
    inner = bw - 2
    tl, tr, bl, br, hz, vt = _bchars()
    fill = max(0, bw - 4 - vlen(title))
    l = fill // 2
    r = fill - l
    side = C(MUT, vt)
    top = C(ACC, tl) + C(MUT, hz * l) + C(ACC, " " + title + " ", bold=True) \
        + C(MUT, hz * r) + C(ACC, tr)
    bot = C(ACC, bl) + C(MUT, hz * (bw - 2)) + C(ACC, br)
    box = [top, side + " " * inner + side]
    box += [side + pad(c, inner) + side for c in content]
    if hints:
        box.append(side + pad_center(C(MUT, hints), inner) + side)
    box.append(bot)
    pad_top = max(0, (H - len(box)) // 2)
    indent = " " * max(0, (W - bw) // 2)   # centratura orizzontale dello screen
    lines = [""] * pad_top + [indent + b for b in box]
    while len(lines) < H:
        lines.append("")
    return [pad(l, W) for l in lines[:H]]


def rig_of(M):
    """port of topbar.js rig(): what the Bench/Share/Models dialogs need to know."""
    M = M or {}
    st = M.get("hardware_static") or {}
    hw = M.get("hardware") or {}
    live = M.get("live") or {}
    eng = M.get("engine") or {}
    gpu = " + ".join(x for x in (short_gpu(g.get("name")) for g in st.get("gpus") or []) if x)
    ram = ""
    if is_num(hw.get("ram_total")) and hw["ram_total"] > 0:
        ram = "%d GB RAM" % round(hw["ram_total"] / 1024 ** 3)
    cpu = " / ".join(x for x in (short_cpu(st.get("cpu_name")), ram) if x)
    cur = None
    for m in M.get("models") or []:
        if (m.get("status") or {}).get("value") == "loaded" and not m.get("asleep"):
            cur = m
            break
    busy = live.get("state") in ("reading", "generating", "loading") \
        or (live.get("queued") or 0) > 0 \
        or ((live.get("slots") or {}).get("active") or 0) > 0
    build = " ".join(x for x in (eng.get("version"), eng.get("commit")) if x)
    return {
        "model": cur.get("id") if cur else "",
        "ready": bool(cur) and live.get("state") != "asleep",
        "busy": busy,
        "gpu": gpu,
        "cpu": cpu,
        "build": build,
    }


def best_card(ui, state):
    M = state.get("M")
    rig = rig_of(M)
    if not M or not rig["ready"]:
        return ("Migliori della sessione",
                [C(MUT, "Serve un modello caricato con una velocita misurata.")],
                "Esc chiudi")
    best = M.get("best") or {}
    reqs = M.get("requests") or []
    bd = best.get("decode")
    bp = best_read(best, reqs)
    tot = M.get("totals") or {}
    content = []
    content.append("  " + C(MUT, "Modello:    ") + C(FG, rig["model"]))
    if bd and is_num(bd.get("tok_s")):
        content.append("  " + C(MUT, "Decodifica:  ") + C(ACC, "%d tok/s" % round(bd["tok_s"]), bold=True)
                       + C(MUT, "   (%s · %s token · %s)" % (bd.get("id"), fmt(bd.get("output_tokens")), clock(bd.get("time", 0)))))
    else:
        content.append("  " + C(MUT, "Decodifica:  -"))
    if bp and is_num(bp.get("tok_s")):
        content.append("  " + C(MUT, "Prefill:     ") + C(ACC, "%d tok/s" % round(bp["tok_s"]), bold=True)
                       + C(MUT, "   (%s · %s token letti)" % (bp.get("id"), fmt(bp.get("read_tokens")))))
    else:
        content.append("  " + C(MUT, "Prefill:     -"))
    content.append("")
    content.append("  " + C(MUT, "GPU:        ") + C(FG, rig["gpu"] or "-"))
    content.append("  " + C(MUT, "CPU:        ") + C(FG, rig["cpu"] or "-"))
    content.append("  " + C(MUT, "Build:      ") + C(FG, rig["build"] or "-"))
    if tot.get("since"):
        try:
            d = datetime.fromtimestamp(tot["since"]).strftime("%d/%m/%Y %H:%M")
            content.append("  " + C(FG2, "Statistiche della sessione dal " + d))
        except Exception:
            pass
    return ("Migliori della sessione", content, "Esc chiudi")


def models_overlay(ui, state):
    M = state.get("M") or {}
    models = M.get("models") or []
    content = []
    WORDS = {"loaded": "caricato", "loading": "caricamento...", "failed": "fallito",
             "unloaded": "scaricato", "starting": "avvio...", "pending": "in coda"}
    for i, m in enumerate(models):
        st = (m.get("status") or {}).get("value") or "?"
        asleep = bool(m.get("asleep"))
        word = "in sleep" if asleep and st == "loaded" else WORDS.get(st, st)
        mark = C(ACC, "> ") if i == ui.model_sel else "  "
        on = st == "loaded" and not asleep
        name = C(OK if on else FG, m.get("id", "?"), bold=on)
        ctx = kt(m.get("context_length")) if m.get("context_length") else ""
        line = mark + name + C(MUT, "  · " + word) + (C(MUT, " · " + ctx) if ctx else "")
        err = (m.get("status") or {}).get("error")
        if err:
            line += C(ERR, "  · " + str(err)[:44])
        content.append("  " + line)
    if not models:
        content.append(C(MUT, "  nessun modello configurato"))
    if ui.msg:
        content.append("")
        content.append("  " + C(ui.msg_col, ui.msg))
    return ("Modelli", content, "su/giu sceglie · Invio carica · u spegne · Esc chiude")


def info_overlay(ui, state):
    M = state.get("M") or {}
    eng = M.get("engine") or {}
    st_h = M.get("hardware_static") or {}
    props = ui.props or {}
    url = ui.ctx.get("url", "")
    rows = [
        ("Indirizzo", url),
        ("API chat", url + "/v1/chat/completions  (OpenAI-compatible)"),
        ("API modelli", url + "/v1/models"),
        ("Modello", eng.get("model") or "-"),
        ("Percorso", props.get("model_path") or "-"),
        ("Contesto", fmt(eng.get("max_context")) + " token" if eng.get("max_context") else "-"),
        ("Build", "%s · %s" % (eng.get("version") or "-", eng.get("commit") or "-")),
        ("Driver", "%s · CUDA %s" % (st_h.get("driver") or "-", st_h.get("cuda") or "-")),
        ("Font", (ui.font or "?") + (" · grafici braille" if getattr(G, "braille", False) else "")),
    ]
    lines = []
    for k, v in rows:
        lines.append("  " + C(MUT, (k + ":").ljust(14)) + C(FG, str(v)))
    return ("Indirizzo e modello", lines, "Esc chiudi")


# ---------------------------------------------------------------- benchmark (fedele a bench.js)
# Stessi quattro prompt fissi, stesso ordine, stessi parametri del web: il risultato e
# confrontabile con bench.sh e con la share card. Thinking disattivato su tutti.
BENCH_ORDER = ["conv", "struct", "prose", "prefill"]
BENCH_PROMPTS = {
    "conv": "Explain how a B-tree differs from an LSM tree, with a worked example of each. About 600 words.",
    "struct": 'Output a JSON array of 200 objects, no prose, no fence. Keys in order: "id" (1..200), '
              '"name" ("item_"+id), "category" (cycle alpha,beta,gamma,delta), "value" (id*7), '
              '"active" (true if id even), "tags" (["t1","t2"]). Start with [ end with ].',
    "prose": "Write an essay on the Odyssey.",
}
BENCH_PARAMS = {"conv": (1200, 0.6), "struct": (8192, 0), "prose": (1200, 0.6)}
BENCH_LABELS = {"conv": "Conversazione", "struct": "JSON strutturato",
                "prose": "Prosa", "prefill": "Prefill (16K)"}
BENCH_FILLER_CHARS = 32700


def _i32(x):
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x >= 0x80000000 else x


def _bench_filler(chars=BENCH_FILLER_CHARS):
    """stand-in seeded di /etc/services, identico a bench.js su ogni macchina."""
    state = [20260910]

    def rnd():
        a = _i32(state[0] + 0x6D2B79F5)
        state[0] = a
        u = a & 0xFFFFFFFF
        t = _i32(_i32(a ^ (u >> 15)) * _i32(1 | a))
        t = _i32(_i32(t + _i32(_i32(t ^ ((t & 0xFFFFFFFF) >> 7)) * _i32(61 | t))) ^ t)
        return ((t ^ ((t & 0xFFFFFFFF) >> 14)) & 0xFFFFFFFF) / 4294967296

    def pick(lst):
        return lst[int(rnd() * len(lst)) % len(lst)]

    syl = ["ba", "ko", "ne", "tri", "su", "mx", "dh", "ra", "qu", "li", "vo", "ze",
           "pro", "net", "sync", "dat", "mon", "gw", "ssl", "rpc", "ftp", "smt",
           "ldap", "ntp", "x11"]
    words = ["service", "gateway", "remote", "control", "protocol", "server", "agent",
             "daemon", "transfer", "session", "monitor", "relay", "name", "mail",
             "port", "bridge", "access", "message", "registry", "channel"]
    out = []
    n = 0
    while n < chars:
        name = ""
        for _ in range(3 + int(rnd() * 3)):
            name += pick(syl)
        port = 1 + int(rnd() * 65535)
        proto = "tcp" if rnd() < .5 else "udp"
        line = "%s\t\t%d/%s\t\t# %s%s\n" % (name, port, proto, pick(words),
                                            " " + pick(words) if rnd() < .5 else "")
        out.append(line)
        n += len(line)
    return "".join(out)[:chars]


def bench_body(fid, model, nonce):
    if fid == "prefill":
        return {"model": model,
                "messages": [{"role": "user",
                              "content": "Document %d:\n" % nonce + _bench_filler()
                              + "\n\nIn one sentence, what is this document?"}],
                "max_tokens": 32, "temperature": 0,
                "chat_template_kwargs": {"enable_thinking": False}}
    mt, temp = BENCH_PARAMS[fid]
    return {"model": model, "messages": [{"role": "user", "content": BENCH_PROMPTS[fid]}],
            "max_tokens": mt, "temperature": temp,
            "chat_template_kwargs": {"enable_thinking": False}}


def bench_spec(n, draft_n, accepted):
    if not (is_num(draft_n) and draft_n > 0) or not (is_num(n) and n > accepted):
        return None
    return {"acc": 100 * accepted / draft_n, "len": n / (n - accepted)}


def _pos(v):
    return is_num(v) and v > 0


def bench_timings(resp, wall):
    """come bench.js: prima i timings del server, altrimenti stima dal cronometro."""
    t = resp.get("timings") or {}
    u = resp.get("usage") or {}
    est = "timings" not in resp
    n = t.get("predicted_n") if _pos(t.get("predicted_n")) else (u.get("completion_tokens") if _pos(u.get("completion_tokens")) else 0)
    prompt_n = t.get("prompt_n") if _pos(t.get("prompt_n")) else (u.get("prompt_tokens") if _pos(u.get("prompt_tokens")) else 0)
    if not n and not prompt_n:
        return None

    def take(v, fb):
        nonlocal est
        if _pos(v):
            return v
        est = True
        return fb

    tps = take(t.get("predicted_per_second"), n / wall if wall > 0 and n else 0)
    prompt_tps = take(t.get("prompt_per_second"), prompt_n / wall if wall > 0 and prompt_n else 0)
    dn = t.get("draft_n") if _pos(t.get("draft_n")) else 0
    da = t.get("draft_n_accepted") if is_num(t.get("draft_n_accepted")) else 0
    return {"n": n, "tps": tps, "prompt_n": prompt_n, "prompt_tps": prompt_tps,
            "spec": bench_spec(n, dn, da), "est": est}


def bench_row(fid, T):
    if fid == "prefill":
        return {"tps": T["prompt_tps"], "n": T["prompt_n"], "est": T["est"]}
    r = {"tps": T["tps"], "n": T["n"], "est": T["est"]}
    if T["spec"]:
        r["acc"] = T["spec"]["acc"]
        r["len"] = T["spec"]["len"]
    return r


class BenchCancelled(Exception):
    pass


def bench_start(ui, state):
    b = ui.bench
    if b["active"]:
        return
    rig = rig_of(state.get("M"))
    if not rig["ready"]:
        ui.msg = "Serve un modello caricato: il bench misura il modello in memoria."
        ui.msg_col = WARN
        return
    if rig["busy"]:
        ui.msg = "Il modello e occupato da una richiesta: riprova a riposo."
        ui.msg_col = WARN
        return
    b["abort"] = threading.Event()
    b["active"] = True
    b["msg"] = ""
    b["rows"] = {fid: {"state": "pending"} for fid in BENCH_ORDER}
    threading.Thread(target=bench_run, args=(ui, state, rig["model"]), daemon=True).start()


def bench_run(ui, state, model):
    b = ui.bench
    url = ui.ctx["url"]
    key = ui.ctx["key"]
    try:
        for fid in BENCH_ORDER:
            if b["abort"].is_set():
                raise BenchCancelled()
            b["rows"][fid] = {"state": "running", "t0": time.time()}
            payload = bench_body(fid, model, int(time.time() * 1000))
            req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions",
                                         data=json.dumps(payload).encode("utf-8"), method="POST")
            req.add_header("Content-Type", "application/json")
            if key:
                req.add_header("Authorization", "Bearer " + key)
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=300) as resp:
                j = json.loads(resp.read().decode("utf-8", "replace"))
            wall = time.time() - t0
            T = bench_timings(j, wall)
            if not T:
                raise RuntimeError("risposta vuota dal server")
            b["rows"][fid] = {"state": "done", "r": bench_row(fid, T)}
        b["results"] = {"model": model, "at": time.time(),
                        "rows": {fid: b["rows"][fid]["r"] for fid in BENCH_ORDER}}
        b["active"] = False
    except BenchCancelled:
        b["active"] = False
        b["rows"] = {fid: {"state": "pending"} for fid in BENCH_ORDER}
        b["msg"] = "Run annullato."
    except Exception as e:
        b["active"] = False
        for fid in BENCH_ORDER:
            if b["rows"].get(fid, {}).get("state") == "running":
                b["rows"][fid] = {"state": "pending"}
        if b.get("abort") is not None and b["abort"].is_set():
            b["rows"] = {fid: {"state": "pending"} for fid in BENCH_ORDER}
            b["msg"] = "Run annullato."
        else:
            b["msg"] = "Run fallita: " + str(e)[:70]


def bench_overlay(ui, state):
    rig = rig_of(state.get("M"))
    b = ui.bench
    content = []
    content.append("  " + C(MUT, "Modello:  ") + C(FG, rig["model"] or "-"))
    content.append("  " + C(MUT, "GPU:      ") + C(FG, rig["gpu"] or "-"))
    content.append("")
    content.append(C(MUT, "  Quattro prompt fissi sul modello caricato, una volta."))
    content.append(C(MUT, "  Thinking disattivato. Stessi test di bench.sh e della share card."))
    content.append("")
    for fid in BENCH_ORDER:
        row = b["rows"].get(fid) or {"state": "pending"}
        label = BENCH_LABELS[fid].ljust(18)
        if b["active"] and row.get("state") == "running":
            el = time.time() - row.get("t0", time.time())
            val = C(ACC, "%.1f s" % el, bold=True) + C(MUT, "  in misurazione...")
        elif row.get("state") == "done" and row.get("r"):
            r = row["r"]
            val = C(OK, num(r["tps"], 0 if fid == "prefill" else 1) + " tok/s", bold=True)
            if r.get("est"):
                val += C(MUT, "  (stime dal cronometro)")
            if r.get("acc") is not None:
                val += C(MUT, "  ·draft accettati %d%%" % round(r["acc"]))
        else:
            val = C(MUT, "in attesa")
        content.append("  " + C(FG, label) + val)
    if b["msg"]:
        content.append("")
        content.append(C(WARN if "annullato" in b["msg"] else ERR, "  " + b["msg"]))
    if b.get("results") and not b["active"]:
        content.append("")
        try:
            when = datetime.fromtimestamp(b["results"]["at"]).strftime("%d/%m/%Y %H:%M:%S")
            content.append(C(FG2, "  Ultimo run completato: " + when))
        except Exception:
            pass
    if b["active"]:
        hints = "in esecuzione... · Esc chiude (il test in corso si conclude)"
    else:
        hints = "r " + ("riesegui" if b.get("results") else "avvia") + " · Esc chiudi"
    return ("Benchmark", content, hints)


# ---------------------------------------------------------------- operazioni sui modelli
def model_op(ui, state, op):
    """come topbar.js: POST /v1/load o /v1/unload sul modello selezionato."""
    if ui.msg_op:
        return
    M = state.get("M") or {}
    models = M.get("models") or []
    if not models:
        ui.msg = "Nessun modello configurato."
        ui.msg_col = WARN
        return
    i = max(0, min(ui.model_sel, len(models) - 1))
    m = models[i]
    mid = m.get("id")
    st = (m.get("status") or {}).get("value")
    asleep = bool(m.get("asleep"))
    live = M.get("live") or {}
    busy = live.get("state") in ("reading", "generating") \
        or (live.get("queued") or 0) > 0 \
        or ((live.get("slots") or {}).get("active") or 0) > 0
    if op == "load":
        if st == "loaded" and not asleep:
            ui.msg = "Il modello e gia in memoria."
            ui.msg_col = MUT
            return
        ui.msg = "Caricamento di %s avviato..." % mid
        ui.msg_col = ACC
    else:
        if st != "loaded" or asleep:
            ui.msg = "Il modello non e in memoria."
            ui.msg_col = MUT
            return
        if busy:
            ui.msg = "Una richiesta e in esecuzione o in coda: impossibile spegnere ora."
            ui.msg_col = WARN
            return
        ui.msg = "Scaricamento di %s avviato..." % mid
        ui.msg_col = ACC
    ui.msg_op = True
    threading.Thread(target=model_op_run, args=(ui, op, mid), daemon=True).start()


def model_op_run(ui, op, mid):
    url = ui.ctx["url"]
    key = ui.ctx["key"]
    path = "/v1/load" if op == "load" else "/v1/unload"
    try:
        req = urllib.request.Request(url.rstrip("/") + path,
                                     data=json.dumps({"model": mid}).encode("utf-8"), method="POST")
        req.add_header("Content-Type", "application/json")
        if key:
            req.add_header("Authorization", "Bearer " + key)
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except Exception as e:
        ui.msg = "Operazione fallita: " + str(e)[:70]
        ui.msg_col = ERR
    finally:
        ui.msg_op = False


def fetch_props(ui):
    try:
        req = urllib.request.Request(ui.ctx["url"].rstrip("/") + "/props")
        if ui.ctx["key"]:
            req.add_header("Authorization", "Bearer " + ui.ctx["key"])
        with urllib.request.urlopen(req, timeout=8) as resp:
            j = json.loads(resp.read().decode("utf-8", "replace"))
        if isinstance(j, dict):
            ui.props = j
    except Exception:
        pass


def overlay_for(ui, state):
    if ui.overlay == "best":
        return render_overlay(*best_card(ui, state), W=ui.W, H=ui.H)
    if ui.overlay == "bench":
        return render_overlay(*bench_overlay(ui, state), W=ui.W, H=ui.H)
    if ui.overlay == "models":
        return render_overlay(*models_overlay(ui, state), W=ui.W, H=ui.H)
    if ui.overlay == "info":
        return render_overlay(*info_overlay(ui, state), W=ui.W, H=ui.H)
    return None


# ---------------------------------------------------------------- topbar
STATUS_IT = {"live": "live", "connecting": "connessione…", "offline": "offline",
             "searching": "cerco Basalt…", "locked": "serve la chiave API"}


def status_word(M, status):
    if M is None:
        return STATUS_IT.get(status, status)
    live = M.get("live") or {}
    startup = M.get("startup") or {}
    models = M.get("models") or []
    if startup.get("state") == "starting":
        return "controllo modelli… %s/%s" % (startup.get("checked", 0), startup.get("total", 0))
    st = live.get("state")
    if st == "loading":
        ld = live.get("load") or {}
        p = ld.get("percent")
        return ("caricamento %s%%" % p) if is_num(p) else "caricamento…"
    if st == "asleep":
        return "in sleep"
    loaded = [m for m in models if (m.get("status") or {}).get("value") == "loaded" and m.get("parked_mib") is None]
    if models and not loaded:
        if any((m.get("status") or {}).get("value") == "failed" for m in models):
            return "carico fallito"
        return "nessun modello"
    if st == "unloaded":
        return "scaricato"
    return "pronto"



def render_topbar(M, status, W, wordmark=True):
    left = C(ACC, "Basalt", bold=True) if wordmark else ""
    if M:
        eng = M.get("engine") or {}
        name = eng.get("model")
        if name:
            left += (C(MUT, " · ") if left else "") + C(FG, name)
        word = status_word(M, status)
        left += (C(MUT, " · ") if left else "") + C(FG2, word)
    dot = {"live": OK, "connecting": WARN, "searching": WARN}.get(status, ERR)
    right_txt = C(dot, G.dot) + " " + C(FG2, STATUS_IT.get(status, status))
    now = C(MUT, datetime.now().strftime("%H:%M:%S"))
    gap = W - vlen(left) - vlen(right_txt) - vlen(now) - 5
    if gap < 1:
        return left
    return left + " " * gap + right_txt + C(MUT, "  ·  ") + now


# ---------------------------------------------------------------- hero
def legend_tiers(eng, r, spill):
    """come drawExperts: quote dei tier dell'ultima richiesta"""
    hit = None
    resident = (not spill) and is_num(eng.get("expert_slots")) and is_num(eng.get("expert_total")) \
        and eng["expert_total"] > 0 and eng["expert_slots"] >= eng["expert_total"]
    if resident:
        hit = 1
    elif r and is_num(r.get("hit_rate")):
        hit = r["hit_rate"]
    peer = r.get("pcie_share") if (r and is_num(r.get("pcie_share"))) else None
    ssd = 0
    if spill:
        if r and is_num(r.get("ssd_share")):
            ssd = r["ssd_share"]
        elif hit is not None:
            ssd = 0
    tiers = []
    if hit is not None:
        tiers.append(("VRAM", VRAM, hit * (1 - (peer or 0))))
        if peer is not None:
            tiers.append(("PCIe", PEER, peer))
        rest = max(0, (1 - hit) * (1 - (peer or 0)) - (ssd or 0))
        tiers.append(("CPU·RAM", CPUC, rest))
        if spill:
            tiers.append(("SSD", WARN, ssd))
    return tiers, hit, resident


def render_map(m, width, rows):
    """la mappa esperti: 576 celle come nella web UI, tier + heat routing"""
    if not m or not m.get("tier"):
        return []
    tier, recent, routed = m["tier"], m.get("recent") or [], m.get("routed") or []
    N = len(tier)
    cells = max(1, width * rows)
    med = 1
    if recent:
        s = sorted(recent)
        med = s[len(s) // 2] or 1
    on = sorted(v for v in routed if v > 0)
    base = on[int(len(on) * .3)] if on else 0
    scale = max(1, ((on[min(len(on) - 1, int(len(on) * .97))] if on else 0) - base))
    tcol = {0: VRAM, 1: PEER, 2: CPUC, 3: WARN}
    out = []
    for rr in range(rows):
        buf = []
        for c in range(width):
            i = min(N - 1, round((rr * width + c) * N / cells))
            t = tier[i] if i < len(tier) else 2
            if t in (2, 3):
                col = DARK
            else:
                v = recent[i] if i < len(recent) else 0
                op = .14 + .26 * (1 - math.exp(-(v or 0) / med / 6))
                col = blend(BG, tcol.get(t, CPUC), op)
            v = routed[i] if i < len(routed) else 0
            h = max(0.0, min(1.0, (v - base) / scale)) if scale > 0 and v > 0 else 0
            if h > 0:
                col = blend(col, heat_at(.3 + .56 * h), min(1, h * 1.15))
            buf.append(C(col, G.fill))
        out.append("".join(buf))
    return out


def render_map_split(tiers, width, rows):
    """senza mappa: le quote dei tier come celle proporzionali (drawSplit)"""
    total = sum(t[2] or 0 for t in tiers)
    if not total:
        return [C(MUT, G.empty * width)] * rows
    counts = []
    shares = [(t[2] or 0) / total * width * rows for t in tiers]
    whole = [int(s) for s in shares]
    left = width * rows - sum(whole)
    order = sorted(range(len(shares)), key=lambda i: shares[i] - whole[i], reverse=True)
    for i in order:
        if left <= 0:
            break
        whole[i] += 1
        left -= 1
    cols = []
    for (name, col, frac), n in zip(tiers, whole):
        cols.extend([col] * n)
    while len(cols) < width * rows:
        cols.append(MUT)
    out = []
    for rr in range(rows):
        out.append("".join(C(cols[rr * width + c], G.fill) for c in range(width)))
    return out


def stat_line(series, unit="tok/s"):
    """min · media · max sui campioni attivi (busyStats della web UI)"""
    vals = [v for v in (series or []) if is_num(v) and v > 0]
    if not vals:
        return ""
    return "min %s · media %s · max %s %s" % (fmt(min(vals)), num(sum(vals) / len(vals), 1), fmt(max(vals)), unit)



def _bresenham(x0, y0, x1, y1):
    """pixel di un segmento (Bresenham): i tratti ripidi producono
    naturalmente la verticale di collegamento, il tratto dolce la diagonale"""
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    x, y = x0, y0
    while True:
        yield x, y
        if x == x1 and y == y1:
            return
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x += sx
        if e2 < dx:
            err += dx
            y += sy


def line_chart(series, width, rows, color, live=False):
    """Grafico A LINEA vero, in due resistenti:

    - braille (G.braille): 2x4 punti per cella, curve morbide ad alta
      risoluzione; serve un font che copra U+2800..U+28FF (Cascadia,
      Sarasa, Iosevka...), altrimenti i punti diventano quadratini;
    - mezzi blocchi (fallback): segmenti con ▀▄█, compatibili CP437,
      quindi funzionano con qualsiasi font del cmd, raster compreso.

    In entrambi: ultimo campione a destra (tail(), come la web UI),
    None = buco nella linea, zero = linea appoggiata in fondo."""
    vals = list(series or [])[-width:]
    vals = [None] * (width - len(vals)) + vals
    nums = [v for v in vals if is_num(v)]
    hi = nice(max([40] + nums)) if nums else 10
    if getattr(G, "braille", False) and width >= 2 and rows >= 1:
        return _line_braille(vals, width, rows, hi, color, live)
    return _line_blocks(vals, width, rows, hi, color, live)


def _line_braille(vals, width, rows, hi, color, live):
    Wpx, Hpx = width * 2, rows * 4
    canvas = [[0] * width for _ in range(rows)]
    hot = [[False] * width for _ in range(rows)]

    def ypix(v):
        return int(round((Hpx - 1) * (1.0 - max(0.0, min(1.0, v / hi)))))

    def xpix(i):
        return int(round(i * (Wpx - 1) / max(1, width - 1)))

    def dot(px, py, is_hot):
        if not (0 <= px < Wpx and 0 <= py < Hpx):
            return
        cx, cy = px // 2, py // 4
        rx, ry = px % 2, py % 4
        canvas[cy][cx] |= (0x01 << ry) if rx == 0 else (0x10 << ry)
        if is_hot:
            hot[cy][cx] = True

    pts = [(i, ypix(v)) for i, v in enumerate(vals) if is_num(v)]
    for i, y in pts:
        dot(xpix(i), y, False)
    if pts:
        last_i = pts[-1][0]
        for (i0, y0), (i1, y1) in zip(pts, pts[1:]):
            if i1 != i0 + 1:
                continue  # buco nei dati: la linea si interrompe
            is_last = (i1 == last_i)
            for px, py in _bresenham(xpix(i0), y0, xpix(i1), y1):
                dot(px, py, is_last and live)
    tip = blend(color, (255, 241, 214), .5) if live else blend(color, FG, .35)
    out = []
    for r in range(rows):
        parts, run, run_col = [], "", None
        for cx in range(width):
            b = canvas[r][cx]
            if b == 0:
                if run:
                    parts.append(C(run_col, run))
                    run = ""
                parts.append(" ")
                continue
            ch = chr(0x2800 + b)
            col = tip if hot[r][cx] else color
            if col == run_col:
                run += ch
            else:
                if run:
                    parts.append(C(run_col, run))
                run_col, run = col, ch
        if run:
            parts.append(C(run_col, run))
        out.append("".join(parts))
    return out


def _line_blocks(vals, width, rows, hi, color, live):
    Wpx, Hpx = width, rows * 2
    pix = [[False] * Wpx for _ in range(Hpx)]
    hot_cols = set()

    def ypix(v):
        return int(round((Hpx - 1) * (1.0 - max(0.0, min(1.0, v / hi)))))

    pts = [(i, ypix(v)) for i, v in enumerate(vals) if is_num(v)]
    last_i = pts[-1][0] if pts else -1
    for i, y in pts:
        pix[y][i] = True
    for (i0, y0), (i1, y1) in zip(pts, pts[1:]):
        if i1 != i0 + 1:
            continue
        is_last = (i1 == last_i)
        for px, py in _bresenham(i0, y0, i1, y1):
            if 0 <= px < Wpx and 0 <= py < Hpx:
                pix[py][px] = True
                if is_last and live:
                    hot_cols.add(px)
    tip = blend(color, (255, 241, 214), .5) if live else blend(color, FG, .35)
    out = []
    for r in range(rows):
        parts, run, run_col = [], "", None
        for c in range(width):
            top = pix[2 * r][c]
            bot = pix[2 * r + 1][c] if 2 * r + 1 < Hpx else False
            if not (top or bot):
                if run:
                    parts.append(C(run_col, run))
                    run = ""
                parts.append(" ")
                continue
            ch = "█" if (top and bot) else ("▀" if top else "▄")
            col = tip if c in hot_cols else color
            if col == run_col:
                run += ch
            else:
                if run:
                    parts.append(C(run_col, run))
                run_col, run = col, ch
        if run:
            parts.append(C(run_col, run))
        out.append("".join(parts))
    return out


def area_chart(series, width, rows, color, live=False):
    """Grafico ad area PIENO ("pieni dentro", ispirato alle tile di Strata):
    linea luminosa in cima e riempimento a gradiente che sfuma verso il
    fondo. Mezzi blocchi ▀▄█ (compatibili CP437, nessun '#'). Ultimo
    campione a destra come tail(); None = buco; zero = linea appoggiata."""
    vals = list(series or [])
    if width <= 0:
        return [""] * max(0, rows)
    if len(vals) >= width:
        vals = vals[-width:]
    elif vals:
        n = len(vals)                       # meno campioni della larghezza: stira (vicino)
        vals = [vals[(x * n) // width] for x in range(width)]
    else:
        vals = [None] * width
    nums = [v for v in vals if is_num(v)]
    hi = nice(max([40] + nums)) if nums else 10
    levels = rows * 2
    if levels <= 0 or width <= 0:
        return [""] * max(0, rows)

    def row_col(r):
        f = r / max(1, rows - 1)          # 0 = cima, 1 = fondo
        return blend(color, BG, 0.86 * f)  # cima: colore pieno, fondo: ~14%

    edge = blend(color, (255, 241, 214), 0.55) if live else blend(color, FG, 0.5)
    zero_col = blend(color, BG, 0.55)
    grid = [[(None, " ")] * width for _ in range(rows)]
    for x, v in enumerate(vals):
        if not is_num(v):
            continue
        if v <= 0:
            grid[rows - 1][x] = (zero_col, "▄")
            continue
        lv = max(0.0, min(1.0, v / hi)) * levels
        for r in range(rows):
            lo = (rows - 1 - r) * 2
            if lv <= lo:
                continue
            if lv <= lo + 1:
                grid[r][x] = (edge, "▄")
            else:
                grid[r][x] = (row_col(r), "█")
    out = []
    for r in range(rows):
        parts, run, run_col = [], "", None
        for col, ch in grid[r]:
            if ch == " ":
                if run:
                    parts.append(C(run_col, run))
                    run = ""
                parts.append(" ")
                continue
            if col == run_col:
                run += ch
            else:
                if run:
                    parts.append(C(run_col, run))
                run_col, run = col, ch
        if run:
            parts.append(C(run_col, run))
        out.append("".join(parts))
    return out


def side_charts(items, width, rows=2, indent="", gap=3):
    """Piu' grafici a blocchetti affiancati (stile tile Strata).
    items: [(etichetta, serie, colore), ...] -> (riga_etichette, [righe_grafico])."""
    items = [it for it in items if it[1]]
    n = len(items)
    if n == 0:
        return "", []
    colw = max(6, (width - gap * (n - 1)) // n)
    charts = [area_chart(s, colw, rows, c) for (_, s, c) in items]
    labels = [pad(lbl, colw) for (lbl, _, _) in items]
    sep = " " * gap
    lab = indent + sep.join(labels)
    crows = [indent + sep.join(ch[r] for ch in charts) for r in range(rows)]
    return lab, crows


def render_hero(M, W, hero_h=12):
    """la parte in alto: decodifica (scrittura), prefill (lettura), esperti.
    È la sezione con la priorità: grafici ad area e mappa prendono lo spazio."""
    live = M.get("live") or {}
    eng = M.get("engine") or {}
    hist = M.get("history") or {}
    reqs = M.get("requests") or []
    best = M.get("best") or {}
    slots = M.get("slots") or []
    total = ((live.get("slots") or {}).get("total")) or 1
    generating = live.get("state") == "generating"
    reading = live.get("state") == "reading"

    # --- dati: decodifica
    rd = next((r for r in reqs if is_num(r.get("decode_tok_s"))), None)
    last_dec = rd.get("decode_tok_s") if rd else None
    live_dec = generating and is_num(live.get("tok_s"))
    dec = live.get("tok_s") if live_dec else last_dec
    bd = best.get("decode")
    act = sum(1 for s in slots if s.get("is_processing"))
    if total > 1:
        sub_a = ("%d slot · %d attivi" % (total, act)) if act else ("%d slot · inattivi" % total)
    else:
        sub_a = "1 slot · attivo" if act else "1 slot · inattivo"
    suf_a = "" if live_dec else ("ultima richiesta" if last_dec is not None else "")

    # --- dati: prefill
    rp = next((r for r in reqs if real_read(r)), None)
    last_pre = read_rate(rp) if rp else None
    live_pre = reading and is_num(live.get("prefill_tok_s_mean")) and (live.get("prefill_tok_s_mean") or 0) > 0
    pre = live.get("prefill_tok_s_mean") if live_pre else last_pre
    bp = best_read(best, reqs)
    r0 = reqs[0] if reqs else None
    lp_tok = r0.get("prompt_tokens") if (r0 and is_num(r0.get("prompt_tokens"))) else None
    lp_s = (r0.get("prompt_ms", 0) / 1000) if (r0 and is_num(r0.get("prompt_ms"))) else None
    hit_pct = round(r0["reused"] / r0["prompt_tokens"] * 100) if (r0 and (r0.get("prompt_tokens") or 0) > 0 and is_num(r0.get("reused"))) else None
    suf_b = "" if live_pre else ("ultima richiesta" if (rp is r0 and rp) else ("ultima lettura" if last_pre is not None else ""))

    # --- dati: esperti
    spill = eng.get("spill")
    tiers, hit, resident = legend_tiers(eng, r0, spill)
    mapm = M.get("experts_map")
    dense = (mapm and mapm.get("kind") == "weights") or is_num(eng.get("host_weight_bytes"))
    held = ""
    if is_num(eng.get("expert_slots")) and is_num(eng.get("expert_total")) and eng["expert_total"] > 0:
        held = "%s di %s slot in VRAM" % (fmt(eng["expert_slots"]), fmt(eng["expert_total"]))
    elif resident:
        held = "tutti in VRAM"

    dec_col = heat_at(max(.56, min(1, (dec or 0) / heat_top(bd.get("tok_s") if bd else None, dec)))) if (live_dec and is_num(dec)) else None
    pre_col = heat_at(max(.56, min(1, (pre or 0) / heat_top(bp.get("tok_s") if bp else None, pre)))) if (live_pre and is_num(pre)) else None

    def title(txt, sub=""):
        return C(ACC, G.sec) + " " + C(FG, txt, bold=True) + (C(MUT, " · " + sub) if sub else "")

    def bigval(v, fmtf, col, suffix=""):
        s = (C(col or FG, fmtf(v) if callable(fmtf) else fmtf, bold=True) + C(FG2, " tok/s")) if is_num(v) else C(MUT, "-")
        if suffix:
            s += C(MUT, " · " + suffix)
        return s

    def fit(col):
        col = col[:hero_h]
        while len(col) < hero_h:
            col.append("")
        return col

    wide = W >= 108
    if wide:
        cw = (W - 4) // 3
        chart_rows = max(2, min(9, hero_h - 5))
        map_rows = max(2, min(10, hero_h - 4))
        # --- colonna A: decodifica (scrittura)
        colA = [title("DECODIFICA", "scrittura"),
                bigval(dec, lambda v: num(v, 1), dec_col, suf_a),
                C(FG2, sub_a)]
        colA.extend(area_chart(hist.get("tok_s"), cw, chart_rows, ACC if live_dec else blend(ACC, BG, 0.45), live=live_dec))
        st = stat_line(hist.get("tok_s"))
        colA.append(C(MUT, st) if st else "")
        colA.append(C(MUT, ("migliore: %s tok/s · %s · %s" % (fmt(bd["tok_s"], 1), bd.get("id", ""), clock(bd.get("time", 0))))
                           if (bd and is_num(bd.get("tok_s"))) else ""))
        # --- colonna B: prefill (lettura)
        colB = [title("PREFILL", "lettura"),
                bigval(pre, fmt, pre_col, suf_b) if is_num(pre) else bigval(pre, lambda v: "", pre_col, suf_b)]
        sub_b = ""
        if lp_tok:
            sub_b = "prompt: %s tok" % fmt(lp_tok)
            if lp_s is not None:
                sub_b += " in %s s" % num(lp_s, 2)
            if hit_pct is not None:
                sub_b += " · cache %d%%" % hit_pct
        colB.append(C(FG2, sub_b) if sub_b else "")
        pa = [v if (is_num(v) and v >= 0) else None for v in (hist.get("prefill_tok_s_mean") or [])]
        colB.extend(area_chart(pa, cw, chart_rows, ACC if live_pre else blend(ACC, BG, 0.45), live=live_pre))
        st = stat_line([v for v in pa if v])
        colB.append(C(MUT, st) if st else "")
        colB.append(C(MUT, "migliore: %s tok/s · %s" % (fmt(bp["tok_s"]), bp.get("id", ""))
                           if (bp and is_num(bp.get("tok_s"))) else ""))
        # --- colonna C: esperti
        colC = [title("PES" if dense else "ESPERTI", held)]
        leg = " · ".join(C(c, "%s %s%%" % (n, num(f * 100, 1))) for n, c, f in tiers) if tiers else C(MUT, "nessun lookup riportato")
        colC.append(leg)
        if dense:
            colC.append(C(MUT, "pesi del modello per byte"))
        elif spill:
            colC.append(C(ERR, "SSD in uso: %s esperti · %s GiB" % (fmt(spill.get("experts", 0)), "%.1f" % (spill.get("bytes", 0) / 1024 ** 3))))
        else:
            per = max(1, round((mapm.get("total") or 0) / max(1, len(mapm.get("tier") or [])))) if mapm else 0
            colC.append(C(MUT, "%s esperti per cella" % fmt(per)) if per else "")
        mrows = (render_map(mapm, cw, map_rows) if (mapm and not dense) else
                 render_map_split(tiers, cw, map_rows) if (not dense and tiers) else [])
        colC.extend(mrows)
        slot0 = slots[0] if slots else {}
        h = slot0.get("hit")
        if isinstance(h, dict) and is_num(h.get("lookups_s")):
            extra = "%s lookup/s" % kt(h["lookups_s"])
            if is_num(h.get("ram_s")):
                extra += " · %s/s da RAM" % kt(h["ram_s"])
            colC.append(C(MUT, extra))
        else:
            colC.append("")
        colA, colB, colC = fit(colA), fit(colB), fit(colC)
        lines = []
        for i in range(hero_h):
            lines.append(pad(colA[i], cw) + "  " + pad(colB[i], cw) + "  " + colC[i])
        return [pad(l, W) for l in lines]
    # --- modalità stretta: impilato
    nchart = 2 if hero_h >= 11 else 1
    lines = []
    lines.append(title("DECODIFICA · scrittura") + "  " + (bigval(dec, lambda v: num(v, 1), dec_col, suf_a) if is_num(dec) else C(MUT, "-")))
    lines.extend(area_chart(hist.get("tok_s"), W - 2, nchart, ACC if live_dec else blend(ACC, BG, 0.45), live=live_dec))
    st = stat_line(hist.get("tok_s"))
    lines.append(C(FG2, sub_a) + (C(MUT, " · " + st) if st else ""))
    lines.append(title("PREFILL · lettura") + "  " + (bigval(pre, fmt, pre_col, suf_b) if is_num(pre) else C(MUT, "-")))
    pa = [v if (is_num(v) and v >= 0) else None for v in (hist.get("prefill_tok_s_mean") or [])]
    lines.extend(area_chart(pa, W - 2, nchart, ACC if live_pre else blend(ACC, BG, 0.45), live=live_pre))
    st = stat_line([v for v in pa if v])
    sub_b = ""
    if lp_tok:
        sub_b = "prompt: %s tok" % fmt(lp_tok)
        if lp_s is not None:
            sub_b += " in %s s" % num(lp_s, 2)
        if hit_pct is not None:
            sub_b += " · %d%% in cache" % hit_pct
    lines.append(C(FG2, sub_b) + (C(MUT, " · " + st) if st else ""))
    leg = " · ".join(C(c, "%s %s%%" % (n, num(f * 100, 1))) for n, c, f in tiers) if tiers else C(MUT, "nessun lookup riportato")
    lines.append(title("PES" if dense else "ESPERTI", held) + "  " + leg)
    mrows = (render_map(mapm, W, 1) if (mapm and not dense) else
             render_map_split(tiers, W, 1) if (not dense and tiers) else [C(MUT, " ")])
    lines.extend(mrows or [C(MUT, " ")])
    if bd and is_num(bd.get("tok_s")):
        lines.append(C(MUT, "migliore decodifica: %s tok/s · %s" % (fmt(bd["tok_s"], 1), bd.get("id", ""))))
    if bp and is_num(bp.get("tok_s")):
        lines.append(C(MUT, "migliore prefill: %s tok/s · %s" % (fmt(bp["tok_s"]), bp.get("id", ""))))
    while len(lines) < hero_h:
        lines.append("")
    return [pad(l, W) for l in lines[:hero_h]]


def pad_col(s, w):
    return pad(s, w)


# ---------------------------------------------------------------- pannello: richieste
def panel_req(M, ui, W, H):
    """pannello richieste: tabella compatta + striscia finale con i dati chiave.
    La priorità visiva è l'hero in alto: qui serve poco spazio."""
    live = M.get("live") or {}
    reqs = M.get("requests") or []
    total = ((live.get("slots") or {}).get("total")) or 1
    multi = total > 1
    out = []
    # coda, solo se c'è
    q = live.get("queue") or []
    nq = live.get("queued") or 0
    if nq or q:
        toks = sum(r.get("prompt_tokens") or 0 for r in q)
        out.append(sec_right("Coda", "%d prompt in attesa · %s tok da leggere" % (max(nq, len(q)), fmt(toks)), W))
        for r in q[:2]:
            waited = r.get("waited_s") or 0
            out.append(C(FG2, "  %s · %s tok · attesa %d:%02d" % (str(r.get("api") or "-"),
                       fmt(r.get("prompt_tokens")), int(waited // 60), int(waited % 60))))
    # tabella compatta
    rows = []
    if not multi and live.get("state") in ("reading", "generating"):
        rows.append({"t": time.time() - (live.get("elapsed_s") or 0), "id": None, "path": "",
                     "out": live.get("generated"), "tps": live.get("tok_s"),
                     "dur": live.get("elapsed_s"), "live": True})
    for r in reqs:
        rows.append({"t": r.get("time"), "id": r.get("id"), "slot": r.get("slot"), "path": r.get("path"),
                     "out": r.get("output_tokens"), "tps": r.get("decode_tok_s"),
                     "dur": r.get("duration_s"), "finish": r.get("finish")})
    out.append(sec("Richieste recenti"))
    if not rows:
        out.append(C(MUT, "  nessuna richiesta ancora"))
    else:
        strips = 1 if H <= 8 else 2
        ell = 1 if H >= 10 else 0
        max_rows = max(1, H - len(out) - 1 - strips - ell)
        hdr = [C(MUT, "Ora".ljust(8)), C(MUT, "ID".ljust(8))]
        if multi:
            hdr.append(C(MUT, "Slot".ljust(7)))
        hdr += [C(MUT, "Endpoint".ljust(10)), C(MUT, "Output".rjust(8)),
                C(MUT, "tok/s".rjust(8)), C(MUT, "Durata".rjust(8))]
        out.append("  " + "  ".join(hdr))
        for r in rows[:max_rows]:
            odd = r.get("finish") and r["finish"] != "stop"
            idc = C(ERR if r.get("finish") == "error" else WARN if odd else FG2,
                    (r["id"] or "In esecuzione").ljust(8))
            if odd and r["id"]:
                idc += C(WARN, " " + str(r["finish"]))
            t = clock(r["t"]) if r.get("t") else "-"
            pre = G.live + " " if r.get("live") else "  "
            parts = [C(MUT, t.ljust(8)), idc]
            if multi:
                parts.append(C(MUT, (("slot %d" % ((r.get("slot") or 0) + 1)) if is_num(r.get("slot")) else "-").ljust(7)))
            parts.append(C(FG2, ("-".ljust(10)) if r.get("live") else ep(r.get("path")).ljust(10)))
            parts.append((fmt(r.get("out")) + " tok").rjust(8) if r.get("out") else "-".rjust(8))
            parts.append(num(r.get("tps"), 1).rjust(8) if is_num(r.get("tps")) else "-".rjust(8))
            parts.append((num(r.get("dur"), 1) + " s").rjust(8) if is_num(r.get("dur")) else "-".rjust(8))
            out.append(pre + "  " + "  ".join(parts))
        if ell and len(rows) > max_rows:
            out.append(C(MUT, "  ... altre %d richieste" % (len(rows) - max_rows)))
    # striscia finale: i dati chiave in una riga
    r0 = reqs[0] if reqs else None
    best = M.get("best") or {}
    bd = best.get("decode")
    bp = best_read(best, reqs)
    tot = M.get("totals") or {}
    conv = M.get("conversation") or {}
    strip1 = []
    if r0:
        s = "ultima: "
        if is_num(r0.get("decode_tok_s")):
            s += "%s tok/s" % num(r0["decode_tok_s"], 1)
        if (r0.get("prompt_tokens") or 0) > 0 and is_num(r0.get("reused")):
            s += " · prompt %s (cache %d%%)" % (fmt(r0["prompt_tokens"]), round(r0["reused"] / r0["prompt_tokens"] * 100))
        strip1.append(s)
    if bd and is_num(bd.get("tok_s")):
        strip1.append("migliore dec %s tok/s" % fmt(bd["tok_s"], 1))
    if bp and is_num(bp.get("tok_s")):
        strip1.append("pref %s tok/s" % fmt(bp["tok_s"]))
    if strip1:
        out.append(C(MUT, "  " + " · ".join(strip1)))
    strip2 = []
    if is_num(tot.get("requests")):
        strip2.append("%s richieste · %s prompt · %s output" % (fmt(tot["requests"]), big(tot.get("prompt")), big(tot.get("written"))))
        if tot.get("since"):
            strip2.append("attivo da %s" % dur((time.time() - tot["since"]) * 1000))
    if conv.get("parked"):
        strip2.append("cache: %s chat · %s GiB" % (fmt(conv["parked"]), gib(conv.get("bytes", 0))))
    if strip2 and H > 8:
        out.append(C(MUT, "  " + " · ".join(strip2)))
    return out


# ---------------------------------------------------------------- pannello: slot
def panel_slots(M, ui, W, H):
    live = M.get("live") or {}
    slots = M.get("slots") or []
    reqs = M.get("requests") or []
    hist = M.get("history") or {}
    total = ((live.get("slots") or {}).get("total")) or 1
    if not slots:
        return [C(MUT, "  nessuno slot attivo (%d disponibili)" % total)]
    out = []
    series = hist.get("slot_tok_s") or []
    for k, s in enumerate(slots):
        run = s.get("is_processing")
        state = s.get("state") or ("decoding" if run else "idle")
        word = {"idle": "inattivo", "prefill": "lettura", "decoding": "decodifica"}.get(state, state)
        api = {"openai": "OpenAI", "anthropic": "Anthropic"}.get(s.get("api")) or s.get("api") or word
        head = C(ACC, G.sec) + " " + C(FG, "Slot %d" % (s.get("id", 0) + 1), bold=True) \
            + C(MUT, " · ") + C(ACC if run else FG2, api) \
            + (C(MUT, " · " + ep(s.get("path"))) if s.get("path") else "")
        out.append(head)
        # richiesta corrente/ultima
        mine = [r for r in reqs if r.get("slot") == s.get("id") or (r.get("slot") is None and s.get("id") == 0)]
        last = mine[0] if mine else None
        a = series[k] if k < len(series) else []
        busy = [v for v in a if is_num(v) and v > 0]
        avg = sum(busy) / len(busy) if busy else None
        reading = run and state == "prefill"
        if reading:
            pd_, pt_ = s.get("prefill_done") or 0, s.get("prompt_tokens") or 0
            fig = ("%d%% letto" % min(100, round(pd_ / pt_ * 100))) if pt_ else "-"
            out.append("  " + C(FG, fig, bold=True))
        else:
            rate = s.get("tok_s") if run else (last.get("decode_tok_s") if last else None)
            if not is_num(rate):
                rate = avg
            fig = (num(rate, 1) + " tok/s") if is_num(rate) else "-"
            out.append("  " + (C(FG, fig, bold=True) if is_num(rate) else C(MUT, fig)))
        det = []
        gen = s.get("generated") or (last.get("output_tokens") if last else None)
        if run and is_num(s.get("max_tokens")):
            det.append("output %s/%s" % (fmt(gen), lim(s["max_tokens"])))
        elif gen is not None:
            det.append("output %s tok" % fmt(gen))
        pt = s.get("prompt_tokens") or (last.get("prompt_tokens") if last else None)
        if pt:
            det.append("prompt %s tok" % fmt(pt))
        ttft = s.get("ttft_s") if run else (last.get("ttft_s") if last else None)
        if is_num(ttft):
            det.append("TTFT %s s" % num(ttft, 1))
        if run and is_num(s.get("started")):
            det.append("trascorso %s" % dur((time.time() - s["started"]) * 1000))
        elif last and is_num(last.get("duration_s")):
            det.append("durata %s s" % num(last["duration_s"], 1))
        out.append(C(FG2, "  " + " · ".join(det)))
        # contesto
        n_ctx = s.get("n_ctx") or 0
        used = s.get("ctx_used") or 0
        if run or not last:
            prompt_t = s.get("prompt_tokens") or 0
            reused = min(s.get("reused") or 0, prompt_t)
        else:
            prompt_t = last.get("prompt_tokens") or 0
            reused = min(last.get("reused") or 0, prompt_t)
        read = max(0, prompt_t - reused)
        gen_t = s.get("generated") or (last.get("output_tokens") if last else 0) or 0
        known = reused + read + gen_t
        kk = min(1, used / known) if known > 0 else 0
        parts = [(reused * kk, FG), ((read + max(0, used - known * kk)) * kk, FG2), (gen_t * kk, ACC)]
        ctx = "  contesto %s/%s (%d%%)" % (kt(used), kt(n_ctx), round(used / n_ctx * 100) if n_ctx else 0)
        out.append(ctx + "  " + stacked_bar([(p[0] / max(1, n_ctx), p[1]) for p in parts], min(30, W - vlen(ctx) - 4)))
        hit = round(reused / prompt_t * 100) if prompt_t > 0 else None
        leg = []
        if hit is not None:
            leg.append("cache hit %d%%" % hit)
        if reused:
            leg.append("prefisso %s" % kt(round(reused)))
        if read:
            leg.append("letto %s" % kt(round(read)))
        rms = s.get("prompt_ms") if run else (last.get("prompt_ms") if last else None)
        if is_num(rms):
            leg.append("lettura %s s" % num(rms / 1000, 2))
        if leg:
            out.append(C(MUT, "  " + " · ".join(leg)))
        # drafting
        acc = accept_pct(s)
        dl = s.get("draft_len")
        if is_num(s.get("drafts_offered")) or is_num(dl):
            d = []
            if acc is not None:
                d.append("%d%% accettati" % acc)
            if is_num(dl):
                d.append("finestra media %s" % num(dl, 1))
            if is_num(s.get("drafts_offered")):
                d.append("bozze %s/%s" % (fmt(s.get("drafts_accepted")), fmt(s.get("drafts_offered"))))
            if is_num(dl) and acc is not None:
                d.append("%s token/passo" % num(1 + dl * acc / 100, 2))
                d.append("%s rifiutati" % fmt((s.get("drafts_offered") or 0) - (s.get("drafts_accepted") or 0)))
            pos = s.get("accept_pos") or []
            pos_s = ""
            if pos:
                pos_s = " · posizioni " + " ".join("█" * max(1, round(p * 4)) if p else "·" for p in pos)
            out.append(C(FG2, "  drafting: " + " · ".join(d) + C(MUT, pos_s)))
        # lookup esperti
        h = s.get("hit")
        if h:
            e = []
            e.append("%s%% in VRAM" % num((h.get("vram") or 0) * 100, 1))
            if is_num(h.get("lookups_s")):
                e.append("%s lookup/s" % kt(h["lookups_s"]))
            if h.get("peer"):
                e.append("%s/s via PCIe" % kt(h.get("peer_s") or 0))
            if is_num(h.get("ram_s")):
                e.append("%s/s da RAM" % kt(h["ram_s"]))
            out.append(C(FG2, "  lookup esperti: " + " · ".join(e)))
        # recenti
        H6 = mine[:4]
        if H6:
            out.append(C(MUT, "  recenti:"))
            for r in H6:
                out.append("    %s  %s  %s tok  %s" % (
                    clock(r["time"]) if r.get("time") else "-", ep(r.get("path")).ljust(6),
                    fmt(r.get("output_tokens")).rjust(6),
                    (num(r["decode_tok_s"], 1) + " tok/s") if is_num(r.get("decode_tok_s")) else "-"))
        # strip 60s (grafico a blocchetti pieno)
        if a:
            mx = nice(max([20] + [v for v in a if is_num(v)]))
            out.append(C(FG2, "  decodifica 60s") + C(MUT, "  max %s tok/s" % kt(mx)))
            out.extend("  " + l for l in area_chart(a, W - 4, 3, ACC, live=bool(run)))
        out.append("")
    return out


# ---------------------------------------------------------------- pannello: hardware
def gpu_hist(M, idx):
    for h in ((M.get("history") or {}).get("gpus") or []):
        if h.get("index") == idx:
            return h
    return {}


def mb_fmt(v):
    if not is_num(v):
        return "-"
    return ("%.1f GB/s" % v) if v >= 1000 else ("%d MB/s" % round(v))


def panel_hw(M, ui, W, H):
    hw = M.get("hardware") or {}
    st = M.get("hardware_static") or {}
    eng = M.get("engine") or {}
    out = []
    Gs = hw.get("gpus") or []
    named = {g.get("index"): g.get("name", "") for g in (st.get("gpus") or [])}
    for g in Gs:
        i = g.get("index", 0)
        h = gpu_hist(M, i)
        nm = short_gpu(named.get(i, "GPU %d" % i))
        meta = []
        if is_num(g.get("temp")):
            meta.append("%d °C" % round(g["temp"]))
        link = ""
        if is_num(g.get("pcie_gen_max", g.get("pcie_gen"))):
            link = "Gen%s" % (g.get("pcie_gen_max") or g.get("pcie_gen"))
            if is_num(g.get("pcie_width")):
                link += " x%d" % g["pcie_width"]
        if link:
            meta.append(link)
        if g.get("throttle"):
            meta.append(C(WARN, "throttling: %s" % g["throttle"]))
        out.append(sec_right("GPU %d · %s" % (i, nm), " · ".join(meta), W))
        # --- grafici a blocchetti affiancati: carico · potenza · temperatura
        util = g.get("util")
        uh = h.get("util") or []
        uvals = [v for v in uh if is_num(v)]
        u_lbl = "carico %s" % (("%d%%" % round(util)) if is_num(util) else "-")
        if uvals:
            u_lbl += " · min %d · med %d" % (min(uvals), round(sum(uvals) / len(uvals)))
        pw, pl = g.get("power"), g.get("power_limit")
        ph = h.get("power") or []
        pvals = [v for v in ph if is_num(v)]
        p_lbl = "potenza %s%s W" % (("%d" % round(pw)) if is_num(pw) else "-",
                                    (" / %d" % round(pl)) if is_num(pl) else "")
        if pvals:
            p_lbl += " · med %d" % round(sum(pvals) / len(pvals))
        th = h.get("temp") or []
        temp = g.get("temp")
        t_lbl = "temp %s °C" % (("%d" % round(temp)) if is_num(temp) else "-")
        lab, crows = side_charts([(u_lbl, uh, ACC), (p_lbl, ph, WARN),
                                  (t_lbl, th, blend(ACC, WARN, 0.5))], W - 4, rows=3, indent="  ")
        out.append(lab)
        out.extend(crows)
        # --- VRAM (barra + ripartizione sulla stessa riga)
        mu, mt = g.get("mem_used"), g.get("mem_total")
        vp = g.get("vram_parts") or {}
        seg = []
        if vp.get("experts"):
            seg.append("esperti %s" % gib(vp["experts"]))
        if vp.get("kv"):
            seg.append("KV %s" % gib(vp["kv"]))
        if vp.get("other"):
            seg.append("altro %s" % gib(vp["other"]))
        seg.append("libera %s" % gib(max(0, (mt or 0) - (mu or 0))))
        out.append("  VRAM %s / %s GiB  %s  %s" % (
            gib(mu), gib(mt), hbar((mu or 0) / mt if mt else 0, min(22, max(8, W - 46)), color=KVC),
            C(MUT, " · ".join(seg) + " GiB")))
        # --- dettagli
        det = []
        if is_num(g.get("sm_clock")):
            det.append("clock SM %s MHz" % fmt(g["sm_clock"]))
        if is_num(g.get("mem_clock")):
            det.append("mem %s MHz" % fmt(g["mem_clock"]))
        if is_num(g.get("pcie_rx_mb")):
            det.append("%s↓ %s↑" % (mb_fmt(g["pcie_rx_mb"]), mb_fmt(g.get("pcie_tx_mb"))))
        if is_num(g.get("expert_slots")):
            det.append("esperti custoditi %s" % fmt(g["expert_slots"]))
        if not g.get("throttle"):
            det.append("throttling: nessuno")
        out.append(C(MUT, "  " + " · ".join(det)))
        out.append("")
    # --- sistema
    out.append(sec_right("Sistema", "", W))
    cpu = hw.get("cpu")
    cpu_name = short_cpu(st.get("cpu_name")) or "CPU"
    ccd = hw.get("cpu_ccd") or []
    ccd_s = ""
    for i2, v in enumerate(ccd):
        ccd_s += "  CCD%d %s %s" % (i2, hbar((v or 0) / 100, 8, color=ACC),
                                    ("%d%%" % round(v)) if is_num(v) else "-")
    ru, rt = hw.get("ram_used"), hw.get("ram_total")
    rp = hw.get("ram_parts") or {}
    rseg = []
    if rp.get("experts"):
        rseg.append("esperti %s" % gib(rp["experts"]))
    if rp.get("other"):
        rseg.append("altro %s" % gib(rp["other"]))
    if rp.get("page_cache"):
        rseg.append("cache %s" % gib(rp["page_cache"]))
    sys_row = C(FG, "  %s %s" % (cpu_name, ("%d%%" % round(cpu)) if is_num(cpu) else "-"))
    sys_row += C(FG2, ccd_s)
    sys_row += "   RAM %s / %s GiB  %s" % (gib(ru), gib(rt), hbar((ru or 0) / rt if rt else 0, min(18, max(8, W - 52)), color=CPUC))
    if rseg:
        sys_row += C(MUT, "  " + " · ".join(rseg))
    out.append(sys_row)
    # --- lettura disco (grafico a blocchetti)
    dh = hw.get("disk_hist") or []
    dr = hw.get("disk_read_mb")
    out.append(C(FG2, "  lettura disco %s MB/s" % (("%.1f" % dr) if is_num(dr) else "-")))
    out.extend("  " + l for l in area_chart(dh, W - 4, 3, KVC))
    # --- info
    held = ""
    if is_num(eng.get("expert_slots")) and is_num(eng.get("expert_total")) and eng["expert_total"] > 0:
        held = "esperti in VRAM %s di %s" % (fmt(eng["expert_slots"]), fmt(eng["expert_total"]))
    info = []
    if st.get("driver"):
        info.append("driver %s · CUDA %s" % (st["driver"], st.get("cuda") or "-"))
    if eng.get("version"):
        info.append("Basalt %s%s" % (eng["version"], (" (%s)" % eng["commit"]) if eng.get("commit") else ""))
    if held:
        info.append(held)
    tot = M.get("totals") or {}
    if tot.get("since"):
        info.append("attivo da %s" % dur((time.time() - tot["since"]) * 1000))
    if st.get("cores"):
        info.append("%d core / %d thread" % (st["cores"], st.get("threads") or 0))
    out.append(C(MUT, "  " + " · ".join(info)))
    return out

def vlen_plain(s):
    return vlen(s)


# ---------------------------------------------------------------- pannello: log
def panel_logs(M, ui, logs_buf, state, W, H):
    out = []
    status = state.get("log_status", "connecting")
    st_word = {"connecting": "connessione…", "live": "live", "offline": "disconnesso, riprovo…",
               "locked": "chiave API richiesta"}.get(status, status)
    st_col = {"live": OK, "connecting": WARN}.get(status, ERR)
    if ui.warn_only:
        filt = C(FG2, "[Tutti]") + C(MUT, " · ") + C(WARN, "[Avvisi]", bold=True)
    else:
        filt = C(FG2, "[Tutti]", bold=True) + C(MUT, " · ") + C(FG2, "[Avvisi]")
    head = "Log · %s · %s righe · %s avvisi" % (C(st_col, st_word), fmt(state.get("log_count", 0)),
                                                fmt(state.get("warn_count", 0)))
    out.append(sec_right(head, filt + C(MUT, "  (w)"), W))
    lines = list(logs_buf)
    if ui.warn_only:
        lines = [l for l in lines if l.get("lvl") in ("warn", "err")]
    # righe disponibili: tolta l'intestazione (e la nota di scorrimento, se c'è)
    avail = max(1, H - 1)
    max_scroll = max(0, len(lines) - (avail - 1))
    ui.scroll = scroll = max(0, min(ui.scroll, max_scroll))
    if scroll > 0:
        avail = max(1, avail - 1)
        end = len(lines) - scroll
        view = lines[max(0, end - avail):end]
    else:
        view = lines[-avail:]
    for l in view:
        lvl = l.get("lvl", "info")
        col = {"warn": WARN, "err": ERR}.get(lvl, FG)
        msg = short_log(l.get("msg", ""))
        out.append("  %s  %s  %s" % (C(MUT, clock(l["t"]) if l.get("t") else "-:--:--"),
                                      C(MUT, SRC_IT.get(l.get("src"), l.get("src", "")).ljust(7)),
                                      C(col, msg)))
    if not view:
        out.append(C(MUT, "  nessuna riga di log ancora" if not ui.warn_only else "  nessun avviso"))
    if scroll > 0:
        out.append(C(WARN, "  %s vista a %d righe dal fondo — %s per tornare in coda" % (G.up, scroll, C(ACC, "f"))))
    return out


# ---------------------------------------------------------------- footer e suggerimenti
def render_footer(M, logs_buf, W):
    tot = (M or {}).get("totals") or {}
    right = ""
    if is_num(tot.get("requests")):
        cost = ""
        if is_num(tot.get("cost_usd")) and tot["cost_usd"] > 0:
            cost = C(ACC, usd(tot["cost_usd"]) + " · ")
        right = cost + C(FG2, "%s richieste · %s prompt · %s output" % (
            fmt(tot["requests"]), big(tot.get("prompt")), big(tot.get("written"))))
    left = ""
    if logs_buf:
        l = logs_buf[-1]
        left = "%s  %s  %s" % (C(MUT, clock(l["t"]) if l.get("t") else "-"),
                               C(MUT, SRC_IT.get(l.get("src"), "")),
                               C({"warn": WARN, "err": ERR}.get(l.get("lvl"), FG2), short_log(l.get("msg", ""))))
    avail = max(3, W - vlen(right) - 3)
    return pad(left, avail - 3) + "   " + right



def render_hints(W):
    parts = [(C(ACC, "1-4"), "schede"), (C(ACC, "b"), "bench"), (C(ACC, "s"), "migliori"),
             (C(ACC, "m"), "modelli"), (C(ACC, "i"), "info"), (C(ACC, "g"), "logo"),
             (C(ACC, "L"), "log"), (C(ACC, "w"), "avvisi"), (C(ACC, "q"), "esci")]
    out = ""
    for key, name in parts:
        seg = key + C(MUT, " " + name)
        cand = (out + C(MUT, " · ") + seg) if out else seg
        if vlen(cand) > W - 1:
            break
        out = cand
    return out


# ---------------------------------------------------------------- frame completo

def build_frame(state, ui):
    M = state.get("M")
    status = state.get("status", "connecting")
    W, H = ui.W, ui.H
    if ui.overlay:
        try:
            ov = overlay_for(ui, state)
        except Exception:
            ov = None
        if ov is not None:
            return ov
    if M is None:
        dot = {"live": OK, "connecting": WARN, "searching": WARN}.get(status, ERR)
        lines = []
        if ui.logo:
            lines.extend(render_logo(W))
            lines.append("")
        url = ui.ctx.get("url") or ""
        lines += [
            "",
            "  " + C(ACC, "Basalt", bold=True) + " — monitor da terminale",
            "",
            "  " + C(dot, G.dot) + " " + C(FG, STATUS_IT.get(status, status))
            + (C(MUT, "  " + url) if url else ""),
        ]
        if status == "locked":
            lines += ["  " + C(FG2, "Il server Basalt è protetto da una chiave API. Riavvia il monitor con:"),
                      "  " + C(ACC, "--key LA_TUA_CHIAVE") + C(FG2, "   (oppure imposta la variabile BASALT_KEY)")]
        elif status in ("offline", "searching") and not state.get("tries"):
            lines.append("  " + C(FG2, "Cerco il server Basalt su questo PC…" if ui.auto else "Collegamento in corso…"))
        elif status in ("offline", "searching"):
            if ui.auto:
                ports = ", ".join(u.rsplit(":", 1)[-1] for u in state.get("searched") or [])
                lines.append("  " + C(FG2, "Nessun Basalt acceso su questo PC (porte provate: %s)." % ports))
            else:
                lines.append("  " + C(FG2, "Basalt non risponde a questo indirizzo."))
            lines += ["",
                      "  " + C(FG2, "· avvia Basalt: il monitor si collega da solo appena risponde;"),
                      "  " + C(FG2, "· porta diversa?  ") + C(ACC, "--port 9000"),
                      "  " + C(FG2, "· Basalt su un altro PC?  ") + C(ACC, "--url http://192.168.1.20:8080")]
        lines += ["", "  " + C(MUT, "Nuova prova ogni 2 secondi · %s per uscire" % C(ACC, "q"))]
        while len(lines) < H:
            lines.append("")
        return [pad(l, W) for l in lines[:H]]
    lines = []
    lines.append(render_topbar(M, status, W, wordmark=not ui.logo))
    logo_h = 0
    gap = 0
    if ui.logo:
        lg = render_logo(W)
        logo_h = len(lg)
        lines.extend(lg)
        gap = 2 if H >= 30 else 1   # aria tra la scritta BASALT e il resto
        lines.extend([""] * gap)
    chrome = 7 + logo_h + gap       # topbar + 3 separatori + tabs + footer + hints
    # hero grande su Richieste; compatto su Slot/Hardware/Log per dare aria ai pannelli
    hero_h = max(8, min(14, H - chrome - 5)) if ui.tab == "req" \
        else max(6, min(8, H - chrome - 5))
    lines.extend(render_hero(M, W, hero_h))
    lines.append(sep_line(W))
    lines = [pad(l, W) for l in lines]
    tabs = [("req", "Richieste"), ("slots", "Slot"), ("hw", "Hardware"), ("logs", "Log")]
    live = M.get("live") or {}
    reqs = M.get("requests") or []
    slots = M.get("slots") or []
    gpus = (M.get("hardware") or {}).get("gpus") or []
    nq = live.get("queued") or 0
    act = sum(1 for s in slots if s.get("is_processing"))
    badges = {
        "req": ("%d" % nq, WARN) if nq else (("%d" % len(reqs)) if reqs else "", FG2),
        "slots": (("%d attivi" % act) if act else "", ACC),
        "hw": (("%d GPU" % len(gpus)) if gpus else "", FG2),
        "logs": (("%d" % state.get("warn_count", 0)) if state.get("warn_count") else "", WARN),
    }
    tbar = ""
    for i, (key, name) in enumerate(tabs):
        on = ui.tab == key
        b, bc = badges[key]
        label = "%d %s" % (i + 1, name)
        if on:
            seg = "\x1b[48;2;%d;%d;%dm\x1b[38;2;%d;%d;%dm\x1b[1m %s \x1b[0m" % (
                ACC[0], ACC[1], ACC[2], BG[0], BG[1], BG[2], label)
        else:
            seg = C(FG2, " %s " % label)
        if b:
            seg += C(bc, " " + b)
        tbar += ("   " if tbar else " ") + seg
    lines.append(tbar)
    lines.append(sep_line(W))
    panel_h = H - len(lines) - 3
    with state.get("lock"):
        logs_snapshot = list(state.get("logs_buf") or [])
    if ui.tab == "req":
        pl = panel_req(M, ui, W, panel_h)
    elif ui.tab == "slots":
        pl = panel_slots(M, ui, W, panel_h)
    elif ui.tab == "hw":
        pl = panel_hw(M, ui, W, panel_h)
    else:
        pl = panel_logs(M, ui, logs_snapshot, state, W, panel_h)
    if len(pl) > panel_h:
        pl = pl[:panel_h]
    while len(pl) < panel_h:
        pl.append("")
    lines.extend(pl)
    lines.append(sep_line(W))
    lines.append(render_footer(M, logs_snapshot, W))
    lines.append(render_hints(W))
    lines = [pad(l, W) for l in lines]
    while len(lines) < H:
        lines.append("")
    return lines[:H]


# ---------------------------------------------------------------- input (cmd/Windows)



KEYS_EXT = {"H": "up", "P": "down", "I": "pgup", "Q": "pgdn",
            "K": "left", "M": "right", "G": "home", "O": "end"}

def handle_key(k, ui):
    ov = ui.overlay
    if ov:
        if k in ("q", "\x1b"):
            if ov == "bench" and ui.bench.get("active") and ui.bench.get("abort"):
                ui.bench["abort"].set()
            ui.overlay = None
            return
        if ov == "bench":
            if k in ("r", "R", "\r"):
                bench_start(ui, ui.state)
            return
        if ov == "models":
            models = ((ui.state or {}).get("M") or {}).get("models") or []
            n = max(1, len(models))
            if k == "up":
                ui.model_sel = (ui.model_sel - 1) % n
            elif k in ("down", "\t"):
                ui.model_sel = (ui.model_sel + 1) % n
            elif k in ("\r", "c", "C"):
                model_op(ui, ui.state, "load")
            elif k in ("u", "U"):
                model_op(ui, ui.state, "unload")
            return
        return  # best / info: si chiudono solo con Esc o q
    if k in ("q", "Q"):   # Esc non esce: serve solo a chiudere i pannelli
        ui.quit = True
        return
    if k in ("1", "2", "3", "4"):
        ui.tab = ["req", "slots", "hw", "logs"][int(k) - 1]
        return
    if k in ("l", "L"):
        ui.tab = "logs"
        return
    if k in ("w", "W"):
        ui.warn_only = not ui.warn_only
        ui.scroll = 0
        return
    if k == "f" or k == "end":
        ui.scroll = 0
        return
    if k == "up":
        ui.scroll += 1
        return
    if k == "down":
        ui.scroll = max(0, ui.scroll - 1)
        return
    if k == "pgup":
        ui.scroll += 20
        return
    if k == "pgdn":
        ui.scroll = max(0, ui.scroll - 20)
        return
    if k == "home":
        ui.scroll = 100000
        return
    if k in ("b", "B"):
        ui.overlay = "bench"
        return
    if k in ("s", "S"):
        ui.overlay = "best"
        return
    if k == "m":
        ui.overlay = "models"
        models = ((ui.state or {}).get("M") or {}).get("models") or []
        for i, m in enumerate(models):
            if (m.get("status") or {}).get("value") == "loaded" and not m.get("asleep"):
                ui.model_sel = i
                break
        return
    if k == "i":
        ui.overlay = "info"
        threading.Thread(target=fetch_props, args=(ui,), daemon=True).start()
        return
    if k == "g":
        ui.logo = not ui.logo
        return



class UnixKeys:
    """tastiera su Linux/macOS: terminale in modalità cbreak, lettura senza attese"""
    SEQ = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end",
           "1~": "home", "7~": "home", "4~": "end", "8~": "end", "5~": "pgup", "6~": "pgdn"}

    def __init__(self):
        self.fd = None
        self.old = None

    def start(self):
        if IS_WIN or not sys.stdin.isatty():
            return
        try:
            import termios
            import tty
            self.fd = sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        except Exception:
            self.fd = None

    def stop(self):
        if self.fd is not None and self.old is not None:
            try:
                import termios
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)
            except Exception:
                pass

    def read(self):
        if self.fd is None:
            return []
        import select
        data = ""
        try:
            while select.select([self.fd], [], [], 0)[0]:
                chunk = os.read(self.fd, 64)
                if not chunk:
                    break
                data += chunk.decode("utf-8", "ignore")
        except Exception:
            return []
        return self.parse(data)

    @classmethod
    def parse(cls, data):
        """byte letti dal terminale -> nomi dei tasti (frecce, PgSu/PgGiù, Home/Fine)"""
        keys, i = [], 0
        while i < len(data):
            ch = data[i]
            if ch == "\x1b" and i + 1 < len(data) and data[i + 1] in "[O":
                j = i + 2
                while j < len(data) and not (data[j].isalpha() or data[j] == "~"):
                    j += 1
                body = data[i + 2:j + 1]
                keys.append(cls.SEQ.get(body, cls.SEQ.get(body[-1:], "")))
                i = j + 1
                continue
            keys.append("\r" if ch == "\n" else ch)
            i += 1
        return keys


UNIX_KEYS = UnixKeys()


def poll_keys(ui):
    if not IS_WIN:
        for k in UNIX_KEYS.read():
            if k:
                handle_key(k, ui)
        return
    while msvcrt.kbhit():
        try:
            ch = msvcrt.getwch()
        except Exception:
            return
        if ch in ("\x00", "\xe0"):
            try:
                ch2 = msvcrt.getwch()
            except Exception:
                return
            handle_key(KEYS_EXT.get(ch2, ""), ui)
        else:
            handle_key(ch, ui)


# ---------------------------------------------------------------- console
def setup_console():
    if not IS_WIN:
        return
    try:
        k32 = ctypes.windll.kernel32
        for std in (-10, -11, -12):  # stdin, stdout, stderr
            mode = ctypes.c_uint32()
            if k32.GetConsoleMode(std, ctypes.byref(mode)):
                k32.SetConsoleMode(std, mode.value | 0x0004)  # VT processing
    except Exception:
        pass
    try:
        ctypes.windll.kernel32.SetConsoleTitleW("Basalt TUI")
    except Exception:
        pass


def console_font_info():
    """(nFont, faceName, FontFamily) del font della console; (None, "", 0) se non reperibile."""
    if not IS_WIN:
        return None, ""
    try:
        k32 = ctypes.windll.kernel32

        class COORD(ctypes.Structure):
            _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

        class FONT_EX(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint32), ("nFont", ctypes.c_uint32),
                        ("dwFontSize", COORD), ("FontFamily", ctypes.c_uint32),
                        ("FontWeight", ctypes.c_uint32), ("FaceName", ctypes.c_wchar * 32)]

        f = FONT_EX()
        f.cbSize = ctypes.sizeof(FONT_EX)
        if k32.GetCurrentConsoleFontEx(k32.GetStdHandle(-11), False, ctypes.byref(f)):
            return f.nFont, f.FaceName.rstrip("\x00"), f.FontFamily
    except Exception:
        pass
    return None, "", 0


def font_is_raster():
    """True se il console usa un font raster ( glyph limitati: niente ▁▂●▶ )"""
    nfont, face, family = console_font_info()
    return raster_font(nfont, face, family)


def modern_terminal():
    """Windows Terminal, VS Code, ConEmu...: il font lo sceglie il terminale, non la console"""
    return bool(os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM")
                or os.environ.get("ConEmuANSI") == "ON")


def raster_font(nfont, face, family):
    """font a mappa di bit del vecchio cmd (pochi simboli): né TrueType (0x4) né vettoriale (0x2)"""
    if nfont is None or modern_terminal():
        return False
    return (face or "").lower() == "terminal" or not (family & 0x6)


# font la cui faccia include i punti braille U+2800..U+28FF (verificati a mano)
BRAILLE_FONTS = ("cascadia", "sarasa", "iosevka", "maple mono", "recursive", "fantasque")


def braille_font_ok(face):
    f = (face or "").lower()
    return any(k in f for k in BRAILLE_FONTS)


def term_size():
    try:
        import shutil
        s = shutil.get_terminal_size((120, 30))
        return s.columns, s.lines
    except Exception:
        return 120, 30


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Monitor Basalt CMD — monitor da terminale di Basalt (stessi dati della web UI)")
    ap.add_argument("--url", default=os.environ.get("BASALT_URL", ""),
                    help="indirizzo di Basalt (es. http://192.168.1.20:8080); senza, lo cerca su questo PC")
    ap.add_argument("--port", type=int, default=0, help="porta di Basalt su questo PC (es. 8090)")
    ap.add_argument("--key", default=os.environ.get("BASALT_KEY", ""), help="chiave API, se il server la richiede")
    ap.add_argument("--ascii", action="store_true", help="caratteri semplici (font del cmd limitati)")
    ap.add_argument("--unicode", action="store_true", help="forza i caratteri Unicode anche con font raster")
    ap.add_argument("--braille", action="store_true", help="forza i grafici braille (curve morbide; serve un font che le supporti)")
    ap.add_argument("--no-braille", action="store_true", help="disattiva i grafici braille (mezzi blocchi)")
    ap.add_argument("--once", action="store_true", help="stampa un fotogramma ed esce")
    ap.add_argument("--interval", type=float, default=0.5, help="secondi tra un redraw e l'altro")
    args = ap.parse_args()

    global G
    nfont, face, family = console_font_info()
    raster = raster_font(nfont, face, family)
    ascii_mode = args.ascii or (not args.unicode and raster)
    G = Glyphs(ascii_mode)
    # i terminali di Linux e macOS hanno quasi sempre un font con i punti braille
    G.braille = bool(args.braille) or (not args.no_braille and not ascii_mode
                                       and (not IS_WIN or modern_terminal() or braille_font_ok(face)))

    url = (args.url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    if url:
        candidates, auto = [url], False
    elif args.port:
        candidates, auto = ["http://127.0.0.1:%d" % args.port], False
    else:
        candidates, auto = ["http://127.0.0.1:%d" % p for p in DEFAULT_PORTS], True

    state = {"lock": threading.Lock(), "M": None, "status": "connecting", "ts": 0,
             "log_status": "connecting", "logs_buf": deque(), "log_count": 0, "warn_count": 0}
    ctx = {"url": "", "key": args.key}
    client = BasaltClient(candidates, auto, ctx, state["logs_buf"], state)
    client.start()

    tty = sys.stdout.isatty()
    once = args.once or not tty
    ui = UIState()
    ui.ctx = ctx
    ui.auto = auto
    ui.state = state
    ui.font = face
    setup_console()

    if once:
        # --once o stdout non terminale: raccogli dati e stampa un fotogramma
        t_end = time.time() + 8.0
        while time.time() < t_end and state.get("M") is None and state.get("status") != "locked":
            time.sleep(0.2)
        time.sleep(0.5)
        W, H = term_size() if tty else (120, 30)
        ui.W, ui.H = W, H
        frame = build_frame(state, ui)
        sys.stdout.write("\n".join(frame) + "\n")
        sys.stdout.flush()
        client.stop()
        return

    UNIX_KEYS.start()
    sys.stdout.write("\x1b[?1049h\x1b[2J\x1b[H\x1b[?25l")   # schermo alternativo: all'uscita il terminale torna com'era
    sys.stdout.flush()
    last_size = term_size()
    try:
        while not ui.quit:
            poll_keys(ui)
            W, H = term_size()
            ui.W, ui.H = W, H
            now = time.time()
            if now - ui.last_draw >= args.interval or (W, H) != last_size:
                last_size = (W, H)
                ui.last_draw = now
                try:
                    frame = build_frame(state, ui)
                    out = ["\x1b[H"]
                    for i, ln in enumerate(frame[:H]):
                        out.append("\x1b[2K" + ln + ("\n" if i < H - 1 else ""))
                    out.append("\x1b[0J")
                    sys.stdout.write("".join(out))
                    sys.stdout.flush()
                except Exception as e:
                    sys.stdout.write("\x1b[H\x1b[2K" + C(ERR, "errore di rendering: %s" % e) + "\n")
                    sys.stdout.flush()
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        UNIX_KEYS.stop()
        client.stop()


if __name__ == "__main__":
    main()