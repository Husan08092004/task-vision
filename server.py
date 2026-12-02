"""
Task Vision server: sayt fayllari, login, ma'lumotlar bazasi (SQLite), kassa API, AI tahlil.

Ishga tushirish:
    python server.py                 # http://localhost:8000 (va mahalliy tarmoq)
    python server.py --port 9000
    python server.py --local-only    # faqat shu kompyuterdan kirish

Faqat Python standart kutubxonasi kerak. AI tahlil uchun qo'shimcha: pip install anthropic
"""

import argparse
import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import socket
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(BASE, "telefon")
DATA = os.environ.get("TV_DATA") or os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA, "taskvision.db")
SESSION_DAYS = 14
ROLES = ("admin", "menejer", "kuzatuvchi")
WRITE_ROLES = ("admin", "menejer")
AI_MODEL = "claude-opus-5-5"

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")

_db_lock = threading.Lock()
_login_tries = {}


# ---------------------------------------------------------------- baza

def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    os.makedirs(DATA, exist_ok=True)
    with _db_lock, db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw TEXT NOT NULL,
            role TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS hist(day TEXT NOT NULL, skey TEXT NOT NULL, store TEXT, agg TEXT NOT NULL, updated REAL NOT NULL,
            PRIMARY KEY(day, skey));
        CREATE TABLE IF NOT EXISTS faces(day TEXT NOT NULL, sid TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(day, sid));
        CREATE TABLE IF NOT EXISTS sales(day TEXT NOT NULL, hour INTEGER NOT NULL, store TEXT NOT NULL, receipts INTEGER NOT NULL,
            revenue REAL NOT NULL, PRIMARY KEY(day, hour, store));
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agents(id INTEGER PRIMARY KEY, name TEXT NOT NULL, key_hash TEXT NOT NULL, created TEXT NOT NULL,
            last_seen REAL, info TEXT);
        CREATE TABLE IF NOT EXISTS cameras(id INTEGER PRIMARY KEY, name TEXT NOT NULL, store TEXT NOT NULL, url TEXT NOT NULL,
            agent_id INTEGER, enabled INTEGER NOT NULL DEFAULT 1, cfg TEXT NOT NULL DEFAULT '{}', status TEXT DEFAULT 'kutilmoqda',
            status_msg TEXT, last_seen REAL, live TEXT, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS cam_events(id INTEGER PRIMARY KEY, t REAL NOT NULL, camera_id INTEGER, kind TEXT NOT NULL, text TEXT);
        CREATE TABLE IF NOT EXISTS people_img(id INTEGER PRIMARY KEY, store TEXT NOT NULL, name TEXT NOT NULL, created TEXT NOT NULL);
        """)
        os.makedirs(os.path.join(DATA, "snaps"), exist_ok=True)
        os.makedirs(os.path.join(DATA, "people"), exist_ok=True)
        if not con.execute("SELECT 1 FROM settings WHERE key='pos_key'").fetchone():
            con.execute("INSERT INTO settings VALUES('pos_key', ?)", (secrets.token_urlsafe(24),))
        for k, v in (("retention_days", "90"), ("faces_days", "14")):
            con.execute("INSERT OR IGNORE INTO settings VALUES(?, ?)", (k, v))


def setting(key, default=None):
    with db() as con:
        r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(key, value):
    with _db_lock, db() as con:
        con.execute("INSERT INTO settings VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def prune():
    """Saqlash muddati o'tgan ma'lumotlarni o'chiradi."""
    keep = int(setting("retention_days", "90") or 90)
    faces = int(setting("faces_days", "14") or 14)
    cut = (date.today() - timedelta(days=keep)).isoformat()
    fcut = (date.today() - timedelta(days=faces)).isoformat()
    with _db_lock, db() as con:
        con.execute("DELETE FROM hist WHERE day < ?", (cut,))
        con.execute("DELETE FROM sales WHERE day < ?", (cut,))
        con.execute("DELETE FROM faces WHERE day < ?", (fcut,))
        con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))


def pruner():
    threading.Thread(target=watchdog, daemon=True).start()
    while True:
        try:
            prune()
        except Exception as e:  # noqa: BLE001 - fon vazifasi to'xtamasin
            print("Tozalashda xato:", e)
        time.sleep(6 * 3600)


# ---------------------------------------------------------------- kameralar, agentlar, Telegram

def tg_send(text):
    """Server sozlamalaridagi Telegram botga xabar (fon oqimida)."""
    token, chat = setting("tg_token", ""), setting("tg_chat", "")
    if not token or not chat:
        return

    def run():
        try:
            import urllib.request
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                         data=json.dumps({"chat_id": chat, "text": text[:4000]}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:  # noqa: BLE001
            print("Telegram xatosi:", e)
    threading.Thread(target=run, daemon=True).start()


def cam_event(con, camera_id, kind, text, notify=True):
    con.execute("INSERT INTO cam_events(t, camera_id, kind, text) VALUES(?,?,?,?)", (time.time(), camera_id, kind, text))
    con.execute("DELETE FROM cam_events WHERE id NOT IN (SELECT id FROM cam_events ORDER BY id DESC LIMIT 2000)")
    if notify:
        tg_send(f"Task Vision: {text}\n{datetime.now().strftime('%d.%m %H:%M')}")


def watchdog():
    """Agent 2 daqiqadan ko'p xabar yubormasa, uning kameralari 'uzilgan' deb belgilanadi."""
    while True:
        time.sleep(60)
        try:
            with _db_lock, db() as con:
                for r in con.execute("SELECT id, name, store FROM cameras WHERE status='ishlayapti' AND enabled=1 AND last_seen < ?",
                                     (time.time() - 120,)).fetchall():
                    con.execute("UPDATE cameras SET status='uzilgan', status_msg='agentdan xabar kelmayapti' WHERE id=?", (r["id"],))
                    cam_event(con, r["id"], "uzildi", f"{r['store']} / {r['name']}: kamera yoki agent uzildi")
        except Exception as e:  # noqa: BLE001
            print("Kuzatuvda xato:", e)


def mask_url(url):
    """rtsp://login:parol@ip -> rtsp://login:***@ip"""
    try:
        u = urlparse(url)
        if u.password:
            return url.replace(":" + u.password + "@", ":***@", 1)
    except ValueError:
        pass
    return url


def key_hash(k):
    return hashlib.sha256(k.encode()).hexdigest()


def people_list(stores=None):
    """Bazadagi odamlar: ism, xodimmi, yuz rasmlari (agent tanishi uchun)."""
    out = {}
    with db() as con:
        rows = con.execute("SELECT id, store, name FROM people_img ORDER BY id").fetchall()
        known = {r["key"].split(":", 1)[0]: json.loads(r["value"]) for r in con.execute("SELECT key, value FROM kv WHERE key LIKE '%:known'")}
    for r in rows:
        if stores is not None and r["store"] not in stores:
            continue
        p = out.setdefault((r["store"], r["name"]), {"store": r["store"], "name": r["name"], "staff": False, "imgs": []})
        p["imgs"].append(r["id"])
    for (st, nm), p in out.items():
        p["staff"] = any(k.get("name") == nm and k.get("staff") for k in known.get(st, []))
    return list(out.values())


def send_file(handler, path, ctype):
    if not os.path.exists(path):
        handler.send_response(404)
        handler.end_headers()
        return
    with open(path, "rb") as f:
        data = f.read()
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


# ---------------------------------------------------------------- parollar

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${h}"


def check_pw(pw, stored):
    salt, _, h = stored.partition("$")
    return hmac.compare_digest(hash_pw(pw, salt), stored)


# ---------------------------------------------------------------- AI

AI_SYSTEM = (
    "Siz do'kon va ofislar uchun videoanalitika tizimining tahlilchisisiz. Sizga kamera hisoblagan raqamlar JSON ko'rinishida beriladi: "
    "mijozlar soni, jins, yosh, soatlar, kirdi/chiqdi, zonalar, kayfiyat, savdo (cheklar, tushum), prognoz. "
    "Raqamlarni tahlil qilib, do'kon egasi uchun qisqa va amaliy xulosa yozing: 1) asosiy natijalar, 2) e'tiborga loyiq o'zgarishlar, "
    "3) 3-5 ta aniq tavsiya (masalan, qaysi soatda kassaga qo'shimcha xodim kerak). Faqat berilgan raqamlarga tayaning, "
    "ma'lumot yetarli bo'lmasa shuni ayting. Raqamlar kamera taxmini ekanini unutmang. Markdown sarlavhalarsiz, oddiy matn va ro'yxat bilan yozing."
)
AI_LANG = {"uz": "Javobni o'zbek tilida (lotin yozuvida) yozing.", "ru": "Ответьте на русском языке.", "en": "Answer in English."}


def ai_analyse(data, question, lang):
    try:
        import anthropic
    except ImportError:
        return 400, {"error": "AI uchun 'anthropic' paketi o'rnatilmagan. Terminalda: pip install anthropic"}
    key = setting("ai_key", "")
    client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    prompt = "Ma'lumotlar (JSON):\n" + json.dumps(data, ensure_ascii=False)[:60000]
    if question:
        prompt += "\n\nFoydalanuvchi savoli: " + question[:2000]
    try:
        resp = client.beta.messages.create(
            model=AI_MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium"},
            system=AI_SYSTEM + " " + AI_LANG.get(lang, AI_LANG["uz"]),
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError:
        return 400, {"error": "AI kaliti noto'g'ri. Sozlamalarda Claude API kalitini tekshiring."}
    except anthropic.PermissionDeniedError:
        return 400, {"error": "Bu API kalitiga ruxsat yo'q."}
    except anthropic.RateLimitError:
        return 429, {"error": "So'rovlar ko'p bo'lib ketdi. Bir daqiqadan keyin qayta urining."}
    except anthropic.BadRequestError as e:
        return 400, {"error": "AI so'rovi qabul qilinmadi: " + str(e.message)[:300]}
    except anthropic.APIStatusError as e:
        return 502, {"error": f"AI xizmatida xato ({e.status_code}). Keyinroq urining."}
    except anthropic.APIConnectionError:
        return 502, {"error": "AI xizmatiga ulanib bo'lmadi. Internetni tekshiring."}
    except Exception as e:  # noqa: BLE001 - kalit topilmagan va boshqa holatlar
        return 400, {"error": "AI ishga tushmadi: " + str(e)[:300] + ". Sozlamalarda Claude API kalitini kiriting."}
    if resp.stop_reason == "refusal":
        return 200, {"text": "AI bu so'rovga javob bermadi. Savolni boshqacha yozib ko'ring."}
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    return 200, {"text": text or "AI bo'sh javob qaytardi."}


# ---------------------------------------------------------------- HTTP

def lan_ips():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


class Handler(BaseHTTPRequestHandler):
    server_version = "TaskVision/1.0"

    def log_message(self, fmt, *args):  # faqat xatolarni chiqaramiz
        if args and str(args[1]).startswith(("4", "5")) and "/api/status" not in str(args[0]):
            print("%s - %s" % (self.address_string(), fmt % args))

    # -- yordamchilar
    def client_ip(self):
        """nginx orqasida haqiqiy mijoz manzili (faqat mahalliy proksidan kelsa ishoniladi)."""
        ip = self.client_address[0]
        fwd = self.headers.get("X-Forwarded-For", "")
        if ip in ("127.0.0.1", "::1") and fwd:
            return fwd.split(",")[-1].strip()[:64]
        return ip

    def cookie_flags(self):
        https = self.headers.get("X-Forwarded-Proto", "") == "https" and self.client_address[0] in ("127.0.0.1", "::1")
        return "; HttpOnly; SameSite=Strict" + ("; Secure" if https else "")

    def send_json(self, code, obj, extra=None):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 50 * 1024 * 1024:
            raise ValueError("juda katta")
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw or b"{}")

    def user(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        tok = c.get("tv_sess")
        if not tok:
            return None
        with db() as con:
            r = con.execute("SELECT u.id, u.username, u.role FROM sessions s JOIN users u ON u.id=s.user_id "
                            "WHERE s.token=? AND s.expires>?", (tok.value, time.time())).fetchone()
        return dict(r) if r else None

    def agent(self):
        k = self.headers.get("X-Agent-Key", "")
        if not k:
            self.send_json(401, {"error": "Agent kaliti yo'q"})
            return None
        with db() as con:
            r = con.execute("SELECT id, name FROM agents WHERE key_hash=?", (key_hash(k),)).fetchone()
        if not r:
            self.send_json(401, {"error": "Agent kaliti noto'g'ri"})
            return None
        return dict(r)

    def agent_snap(self, q):
        a = self.agent()
        if not a:
            return
        cid = int((q.get("camera") or ["0"])[0])
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= 3 * 1024 * 1024:
            return self.send_json(400, {"error": "Rasm hajmi noto'g'ri"})
        data = self.rfile.read(n)
        with db() as con:
            ok = con.execute("SELECT 1 FROM cameras WHERE id=? AND agent_id=?", (cid, a["id"])).fetchone()
        if not ok or not data.startswith(b"\xff\xd8"):
            return self.send_json(400, {"error": "Kamera yoki rasm noto'g'ri"})
        with open(os.path.join(DATA, "snaps", f"{cid}.jpg"), "wb") as f:
            f.write(data)
        self.send_json(200, {"ok": True})

    def need(self, roles=None):
        u = self.user()
        if not u:
            self.send_json(401, {"error": "Kirish talab qilinadi"})
            return None
        if roles and u["role"] not in roles:
            self.send_json(403, {"error": "Bu amal uchun ruxsatingiz yo'q"})
            return None
        return u

    # -- statik fayllar
    def static(self, path):
        rel = path.lstrip("/") or "index.html"
        full = os.path.realpath(os.path.join(WEB, rel))
        if not full.startswith(os.path.realpath(WEB)) or not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "text/javascript", "application/manifest+json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            data = f.read()
        if rel == "index.html":  # sahifa kodirovkasi va PWA uchun to'liq hujjat
            data = (b'<!doctype html><html lang="uz"><head><meta charset="utf-8"><link rel="manifest" href="manifest.webmanifest">'
                    b'<meta name="theme-color" content="#141517"><link rel="icon" href="icon-192.png"></head><body>' + data + b"</body></html>")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache" if rel.endswith((".html", ".js", ".webmanifest")) else "max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    # -- marshrutlar
    def do_GET(self):
        u = urlparse(self.path)
        if not u.path.startswith("/api/"):
            return self.static(u.path)
        q = parse_qs(u.query)
        try:
            self.api_get(u.path, q)
        except Exception as e:  # noqa: BLE001
            self.send_json(500, {"error": "Server xatosi: " + str(e)[:200]})

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        u = urlparse(self.path)
        if method == "POST" and u.path == "/api/agent/snap":
            try:
                return self.agent_snap(parse_qs(u.query))
            except Exception as e:  # noqa: BLE001
                return self.send_json(500, {"error": str(e)[:200]})
        try:
            body = self.body() if method in ("POST", "PUT") else {}
            getattr(self, "api_" + method.lower())(u.path, parse_qs(u.query), body)
        except (ValueError, json.JSONDecodeError):
            self.send_json(400, {"error": "Noto'g'ri so'rov"})
        except Exception as e:  # noqa: BLE001
            self.send_json(500, {"error": "Server xatosi: " + str(e)[:200]})

    # ---------------------------------------------------------------- GET
    def api_get(self, path, q):
        store = (q.get("store") or [""])[0][:60]
        if path == "/api/status":
            with db() as con:
                n = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            u = self.user()
            return self.send_json(200, {"tv": True, "setup_needed": n == 0, "user": u, "ai": bool(setting("ai_key")),
                                        "ips": lan_ips(), "port": self.server.server_address[1]})
        if path == "/api/agent/config":
            a = self.agent()
            if not a:
                return
            with _db_lock, db() as con:
                con.execute("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), a["id"]))
                rows = con.execute("SELECT id, name, store, url, enabled, cfg FROM cameras WHERE agent_id=?", (a["id"],)).fetchall()
            cams = [dict(r, cfg=json.loads(r["cfg"] or "{}")) for r in rows]
            return self.send_json(200, {"agent": a, "cameras": cams})
        if path in ("/api/agent/people",) or path.startswith("/api/agent/people/img/"):
            a = self.agent()
            if not a:
                return
            with db() as con:
                stores = {r["store"] for r in con.execute("SELECT store FROM cameras WHERE agent_id=?", (a["id"],))}
            if path == "/api/agent/people":
                return self.send_json(200, {"people": people_list(stores)})
            iid = int(path.rsplit("/", 1)[1])
            with db() as con:
                r = con.execute("SELECT store FROM people_img WHERE id=?", (iid,)).fetchone()
            if not r or r["store"] not in stores:
                return self.send_json(404, {"error": "Topilmadi"})
            return send_file(self, os.path.join(DATA, "people", f"{iid}.jpg"), "image/jpeg")
        u = self.need()
        if not u:
            return
        if path == "/api/cameras":
            admin = u["role"] == "admin"
            with db() as con:
                cams = [dict(r) for r in con.execute("SELECT * FROM cameras ORDER BY store, name")]
                agents = [dict(r) for r in con.execute("SELECT id, name, created, last_seen, info FROM agents ORDER BY id")]
                evs = [dict(r) for r in con.execute("SELECT * FROM cam_events ORDER BY id DESC LIMIT 100")]
            for c in cams:
                c["cfg"] = json.loads(c["cfg"] or "{}")
                c["live"] = json.loads(c["live"]) if c["live"] else None
                c["has_snap"] = os.path.exists(os.path.join(DATA, "snaps", f"{c['id']}.jpg"))
                if not admin:
                    c["url"] = mask_url(c["url"])
            return self.send_json(200, {"cameras": cams, "agents": agents, "events": evs, "now": time.time()})
        if path == "/api/people":
            if u["role"] not in WRITE_ROLES:
                return self.send_json(403, {"error": "Ruxsat yo'q"})
            store = (q.get("store") or [""])[0][:60]
            return self.send_json(200, {"people": people_list({store} if store else None)})
        if path.startswith("/api/people/img/"):
            if u["role"] not in WRITE_ROLES:
                return self.send_json(403, {"error": "Ruxsat yo'q"})
            return send_file(self, os.path.join(DATA, "people", f"{int(path.rsplit('/', 1)[1])}.jpg"), "image/jpeg")
        if path.startswith("/api/cameras/") and path.endswith("/snap"):
            cid = int(path.split("/")[3])
            fp = os.path.join(DATA, "snaps", f"{cid}.jpg")
            if not os.path.exists(fp):
                self.send_response(404)
                self.end_headers()
                return
            with open(fp, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/state":
            with db() as con:
                rows = con.execute("SELECT key, value FROM kv WHERE key LIKE ?", (store + ":%",)).fetchall()
            return self.send_json(200, {r["key"].split(":", 1)[1]: json.loads(r["value"]) for r in rows})
        if path == "/api/hist":
            days = min(int((q.get("days") or ["60"])[0]), 400)
            cut = (date.today() - timedelta(days=days)).isoformat()
            out = {}
            with db() as con:
                for r in con.execute("SELECT day, skey, agg FROM hist WHERE day >= ?", (cut,)):
                    out.setdefault(r["day"], {"sessions": {}})["sessions"][r["skey"]] = json.loads(r["agg"])
            return self.send_json(200, {"days": out})
        if path == "/api/faces":
            out = {}
            with db() as con:
                for r in con.execute("SELECT day, sid, data FROM faces"):
                    out.setdefault(r["day"], {})[r["sid"]] = json.loads(r["data"])
            return self.send_json(200, out)
        if path == "/api/sales":
            days = min(int((q.get("days") or ["60"])[0]), 400)
            cut = (date.today() - timedelta(days=days)).isoformat()
            with db() as con:
                rows = [dict(r) for r in con.execute("SELECT * FROM sales WHERE day >= ? ORDER BY day, hour", (cut,))]
            return self.send_json(200, {"rows": rows})
        if path == "/api/users":
            if not self.need(("admin",)):
                return
            with db() as con:
                rows = [dict(r) for r in con.execute("SELECT id, username, role, created FROM users ORDER BY id")]
            return self.send_json(200, {"users": rows})
        if path == "/api/settings":
            if not self.need(("admin",)):
                return
            return self.send_json(200, {"pos_key": setting("pos_key"), "retention_days": int(setting("retention_days", "90")),
                                        "faces_days": int(setting("faces_days", "14")), "ai_set": bool(setting("ai_key")),
                                        "tg_set": bool(setting("tg_token")), "tg_chat": setting("tg_chat", "")})
        if path == "/api/backup":
            if not self.need(("admin",)):
                return
            out = {"version": 1, "created": datetime.now().isoformat(timespec="seconds")}
            with db() as con:
                for t in ("users", "kv", "hist", "faces", "sales", "people_img"):
                    out[t] = [dict(r) for r in con.execute(f"SELECT * FROM {t}")]
            import base64
            out["people_files"] = {}
            for r in out["people_img"]:
                fp = os.path.join(DATA, "people", f"{r['id']}.jpg")
                if os.path.exists(fp):
                    with open(fp, "rb") as f:
                        out["people_files"][str(r["id"])] = base64.b64encode(f.read()).decode()
            with db() as con:
                out["settings"] = [dict(r) for r in con.execute("SELECT * FROM settings WHERE key != 'ai_key'")]
            name = "taskvision_zaxira_" + datetime.now().strftime("%Y%m%d_%H%M") + ".json"
            return self.send_json(200, out, {"Content-Disposition": f'attachment; filename="{name}"'})
        self.send_json(404, {"error": "Topilmadi"})

    # ---------------------------------------------------------------- POST
    def api_post(self, path, q, b):
        ip = self.client_ip()
        if path == "/api/setup":
            with _db_lock, db() as con:
                if con.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
                    return self.send_json(400, {"error": "Administrator allaqachon yaratilgan"})
                name, pw = str(b.get("username", "")).strip()[:40], str(b.get("password", ""))
                if not name or len(pw) < 6:
                    return self.send_json(400, {"error": "Login kiriting, parol kamida 6 belgi bo'lsin"})
                con.execute("INSERT INTO users(username, pw, role, created) VALUES(?,?,?,?)",
                            (name, hash_pw(pw), "admin", datetime.now().isoformat(timespec="seconds")))
            return self.login(name, pw)
        if path == "/api/login":
            tries = [t for t in _login_tries.get(ip, []) if time.time() - t < 60]
            if len(tries) >= 8:
                return self.send_json(429, {"error": "Juda ko'p urinish. Bir daqiqa kuting."})
            _login_tries[ip] = tries + [time.time()]
            return self.login(str(b.get("username", "")).strip(), str(b.get("password", "")))
        if path == "/api/logout":
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            if c.get("tv_sess"):
                with _db_lock, db() as con:
                    con.execute("DELETE FROM sessions WHERE token=?", (c["tv_sess"].value,))
            return self.send_json(200, {"ok": True}, {"Set-Cookie": "tv_sess=; Path=/; Max-Age=0" + self.cookie_flags()})
        if path == "/api/pos":
            # Kassa dasturi uchun: X-API-Key sarlavhasi bilan
            if not hmac.compare_digest(self.headers.get("X-API-Key", ""), setting("pos_key", "")):
                return self.send_json(401, {"error": "API kaliti noto'g'ri"})
            now = datetime.now()
            day = str(b.get("day") or now.date().isoformat())[:10]
            hour = int(b.get("hour", now.hour))
            store = str(b.get("store") or "Asosiy")[:60]
            with _db_lock, db() as con:
                if "amount" in b:  # bitta chek: hisoblagichga qo'shiladi
                    con.execute("INSERT INTO sales VALUES(?,?,?,1,?) ON CONFLICT(day,hour,store) DO UPDATE SET "
                                "receipts=receipts+1, revenue=revenue+excluded.revenue", (day, hour, store, float(b["amount"])))
                else:  # yig'indi: almashtiriladi
                    con.execute("INSERT INTO sales VALUES(?,?,?,?,?) ON CONFLICT(day,hour,store) DO UPDATE SET "
                                "receipts=excluded.receipts, revenue=excluded.revenue",
                                (day, hour, store, int(b.get("receipts", 0)), float(b.get("revenue", 0))))
            return self.send_json(200, {"ok": True})
        if path.startswith("/api/agent/"):
            return self.agent_post(path, b)
        u = self.need()
        if not u:
            return
        if path == "/api/cameras":
            if u["role"] not in WRITE_ROLES:
                return self.send_json(403, {"error": "Ruxsat yo'q"})
            name, url = str(b.get("name", "")).strip()[:60], str(b.get("url", "")).strip()[:500]
            if not name or not url:
                return self.send_json(400, {"error": "Kamera nomi va manzilini kiriting"})
            with _db_lock, db() as con:
                cur = con.execute("INSERT INTO cameras(name, store, url, agent_id, enabled, cfg, created) VALUES(?,?,?,?,?,?,?)",
                                  (name, str(b.get("store") or "Asosiy do'kon")[:60], url, b.get("agent_id") or None,
                                   1 if b.get("enabled", True) else 0, json.dumps(b.get("cfg") or {}), datetime.now().isoformat(timespec="seconds")))
            return self.send_json(200, {"ok": True, "id": cur.lastrowid})
        if path == "/api/people/img":
            if u["role"] not in WRITE_ROLES:
                return self.send_json(403, {"error": "Ruxsat yo'q"})
            import base64
            name, store = str(b.get("name", "")).strip()[:60], str(b.get("store") or "Asosiy do'kon")[:60]
            raw = str(b.get("jpg", "")).split(",", 1)[-1]
            try:
                data = base64.b64decode(raw, validate=True)
            except ValueError:
                return self.send_json(400, {"error": "Rasm noto'g'ri"})
            if not name or not data.startswith(b"\xff\xd8") or len(data) > 2 * 1024 * 1024:
                return self.send_json(400, {"error": "Ism va JPEG rasm (2 MB gacha) kerak"})
            with _db_lock, db() as con:
                if con.execute("SELECT COUNT(*) FROM people_img WHERE store=? AND name=?", (store, name)).fetchone()[0] >= 10:
                    return self.send_json(400, {"error": "Bir odamga 10 tagacha rasm"})
                cur = con.execute("INSERT INTO people_img(store, name, created) VALUES(?,?,?)",
                                  (store, name, datetime.now().isoformat(timespec="seconds")))
            with open(os.path.join(DATA, "people", f"{cur.lastrowid}.jpg"), "wb") as f:
                f.write(data)
            return self.send_json(200, {"ok": True, "id": cur.lastrowid})
        if path == "/api/agents":
            if u["role"] != "admin":
                return self.send_json(403, {"error": "Faqat administrator"})
            name = str(b.get("name", "")).strip()[:60]
            if not name:
                return self.send_json(400, {"error": "Agent nomini kiriting (masalan: Chilonzor kompyuteri)"})
            k = "tva_" + secrets.token_urlsafe(24)
            with _db_lock, db() as con:
                cur = con.execute("INSERT INTO agents(name, key_hash, created) VALUES(?,?,?)",
                                  (name, key_hash(k), datetime.now().isoformat(timespec="seconds")))
            return self.send_json(200, {"ok": True, "id": cur.lastrowid, "key": k})
        if path == "/api/hist":
            day, skey, agg = str(b["day"])[:10], str(b["skey"])[:120], b["agg"]
            with _db_lock, db() as con:
                con.execute("INSERT INTO hist VALUES(?,?,?,?,?) ON CONFLICT(day,skey) DO UPDATE SET agg=excluded.agg, "
                            "store=excluded.store, updated=excluded.updated",
                            (day, skey, str(agg.get("store", ""))[:60], json.dumps(agg, ensure_ascii=False), time.time()))
            return self.send_json(200, {"ok": True})
        if path == "/api/faces":
            with _db_lock, db() as con:
                con.execute("INSERT OR REPLACE INTO faces VALUES(?,?,?)", (str(b["day"])[:10], str(b["sid"])[:40], json.dumps(b["list"][:300])))
            return self.send_json(200, {"ok": True})
        if path == "/api/sales":
            if u["role"] not in WRITE_ROLES:
                return self.send_json(403, {"error": "Ruxsat yo'q"})
            n = 0
            with _db_lock, db() as con:
                for r in b.get("rows", [])[:20000]:
                    con.execute("INSERT INTO sales VALUES(?,?,?,?,?) ON CONFLICT(day,hour,store) DO UPDATE SET "
                                "receipts=excluded.receipts, revenue=excluded.revenue",
                                (str(r["day"])[:10], int(r.get("hour", -1)), str(r.get("store") or "Asosiy")[:60],
                                 int(r.get("receipts", 0)), float(r.get("revenue", 0))))
                    n += 1
            return self.send_json(200, {"ok": True, "n": n})
        if path == "/api/users":
            if u["role"] != "admin":
                return self.send_json(403, {"error": "Faqat administrator"})
            name, pw, role = str(b.get("username", "")).strip()[:40], str(b.get("password", "")), b.get("role")
            if not name or len(pw) < 6 or role not in ROLES:
                return self.send_json(400, {"error": "Login, kamida 6 belgili parol va rolni kiriting"})
            try:
                with _db_lock, db() as con:
                    con.execute("INSERT INTO users(username, pw, role, created) VALUES(?,?,?,?)",
                                (name, hash_pw(pw), role, datetime.now().isoformat(timespec="seconds")))
            except sqlite3.IntegrityError:
                return self.send_json(400, {"error": "Bunday login bor"})
            return self.send_json(200, {"ok": True})
        if path == "/api/password":
            with db() as con:
                r = con.execute("SELECT pw FROM users WHERE id=?", (u["id"],)).fetchone()
            if not check_pw(str(b.get("old", "")), r["pw"]):
                return self.send_json(400, {"error": "Eski parol noto'g'ri"})
            if len(str(b.get("new", ""))) < 6:
                return self.send_json(400, {"error": "Yangi parol kamida 6 belgi bo'lsin"})
            with _db_lock, db() as con:
                con.execute("UPDATE users SET pw=? WHERE id=?", (hash_pw(str(b["new"])), u["id"]))
            return self.send_json(200, {"ok": True})
        if path == "/api/ai":
            code, out = ai_analyse(b.get("data", {}), str(b.get("question", "")), str(b.get("lang", "uz")))
            return self.send_json(code, out)
        if path == "/api/restore":
            if u["role"] != "admin":
                return self.send_json(403, {"error": "Faqat administrator"})
            cols = {"users": ("id", "username", "pw", "role", "created"), "kv": ("key", "value", "updated"),
                    "hist": ("day", "skey", "store", "agg", "updated"), "faces": ("day", "sid", "data"),
                    "sales": ("day", "hour", "store", "receipts", "revenue"), "settings": ("key", "value"),
                    "people_img": ("id", "store", "name", "created")}
            import base64
            for iid, b64 in (b.get("people_files") or {}).items():
                with open(os.path.join(DATA, "people", f"{int(iid)}.jpg"), "wb") as f:
                    f.write(base64.b64decode(b64))
            with _db_lock, db() as con:
                for t, cs in cols.items():
                    if t not in b:
                        continue
                    if t == "users" and not b[t]:
                        continue  # administratorsiz qolmaslik uchun
                    con.execute(f"DELETE FROM {t}" + (" WHERE key != 'ai_key'" if t == "settings" else ""))
                    for r in b[t]:
                        con.execute(f"INSERT OR REPLACE INTO {t}({','.join(cs)}) VALUES({','.join('?' * len(cs))})",
                                    tuple(r.get(c) for c in cs))
            return self.send_json(200, {"ok": True})
        self.send_json(404, {"error": "Topilmadi"})

    # ---------------------------------------------------------------- agent API
    def agent_post(self, path, b):
        a = self.agent()
        if not a:
            return
        now = time.time()
        with _db_lock, db() as con:
            con.execute("UPDATE agents SET last_seen=?, info=COALESCE(?, info) WHERE id=?",
                        (now, json.dumps(b.get("info")) if path == "/api/agent/report" and b.get("info") else None, a["id"]))
            mine = {r["id"]: dict(r) for r in con.execute("SELECT id, name, store, status FROM cameras WHERE agent_id=?", (a["id"],))}
            if path == "/api/agent/report":
                for c in b.get("cameras", [])[:200]:
                    cam = mine.get(int(c.get("id", 0)))
                    if not cam:
                        continue
                    st = "ishlayapti" if c.get("status") == "ok" else "uzilgan"
                    con.execute("UPDATE cameras SET status=?, status_msg=?, last_seen=?, live=? WHERE id=?",
                                (st, str(c.get("msg") or "")[:200], now, json.dumps(c.get("live") or {}), cam["id"]))
                    if st != cam["status"] and cam["status"] in ("ishlayapti", "uzilgan"):
                        txt = f"{cam['store']} / {cam['name']}: " + ("kamera qayta ulandi" if st == "ishlayapti" else "kamera uzildi")
                        cam_event(con, cam["id"], "ulandi" if st == "ishlayapti" else "uzildi", txt)
                return self.send_json(200, {"ok": True})
            if path == "/api/agent/hist":
                agg = b["agg"]
                con.execute("INSERT INTO hist VALUES(?,?,?,?,?) ON CONFLICT(day,skey) DO UPDATE SET agg=excluded.agg, "
                            "store=excluded.store, updated=excluded.updated",
                            (str(b["day"])[:10], "agent:" + str(b["skey"])[:100], str(agg.get("store", ""))[:60],
                             json.dumps(agg, ensure_ascii=False), now))
                return self.send_json(200, {"ok": True})
            if path == "/api/agent/event":
                cam = mine.get(int(b.get("camera_id", 0)))
                if not cam:
                    return self.send_json(400, {"error": "Kamera topilmadi"})
                cam_event(con, cam["id"], str(b.get("kind", "signal"))[:30], f"{cam['store']} / {cam['name']}: {str(b.get('text', ''))[:300]}")
                return self.send_json(200, {"ok": True})
        self.send_json(404, {"error": "Topilmadi"})

    def login(self, name, pw):
        with db() as con:
            r = con.execute("SELECT id, username, role, pw FROM users WHERE username=?", (name,)).fetchone()
        if not r or not check_pw(pw, r["pw"]):
            return self.send_json(401, {"error": "Login yoki parol noto'g'ri"})
        tok = secrets.token_urlsafe(32)
        with _db_lock, db() as con:
            con.execute("INSERT INTO sessions VALUES(?,?,?)", (tok, r["id"], time.time() + SESSION_DAYS * 86400))
        return self.send_json(200, {"user": {"id": r["id"], "username": r["username"], "role": r["role"]}},
                              {"Set-Cookie": f"tv_sess={tok}; Path=/; Max-Age={SESSION_DAYS * 86400}" + self.cookie_flags()})

    # ---------------------------------------------------------------- PUT
    def api_put(self, path, q, b):
        store = (q.get("store") or [""])[0][:60]
        if path.startswith("/api/state/"):
            if not self.need(WRITE_ROLES):
                return
            key = path.rsplit("/", 1)[1]
            if key not in ("cfg", "known"):
                return self.send_json(400, {"error": "Noma'lum kalit"})
            with _db_lock, db() as con:
                con.execute("INSERT INTO kv VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                            (store + ":" + key, json.dumps(b, ensure_ascii=False), time.time()))
            return self.send_json(200, {"ok": True})
        if path.startswith("/api/cameras/"):
            u = self.need(WRITE_ROLES)
            if not u:
                return
            cid = int(path.rsplit("/", 1)[1])
            with _db_lock, db() as con:
                old = con.execute("SELECT * FROM cameras WHERE id=?", (cid,)).fetchone()
                if not old:
                    return self.send_json(404, {"error": "Kamera topilmadi"})
                url = str(b.get("url", old["url"])).strip()[:500]
                if "***" in url or (u["role"] != "admin" and url == mask_url(old["url"])):
                    url = old["url"]  # yashirilgan parol o'zgarmagan bo'lsa, eskisi qoladi
                con.execute("UPDATE cameras SET name=?, store=?, url=?, agent_id=?, enabled=?, cfg=? WHERE id=?",
                            (str(b.get("name", old["name"])).strip()[:60] or old["name"], str(b.get("store", old["store"]))[:60],
                             url, b.get("agent_id", old["agent_id"]) or None, 1 if b.get("enabled", old["enabled"]) else 0,
                             json.dumps(b["cfg"]) if "cfg" in b else old["cfg"], cid))
            return self.send_json(200, {"ok": True})
        if path == "/api/settings":
            if not self.need(("admin",)):
                return
            if "ai_key" in b:
                set_setting("ai_key", str(b["ai_key"]).strip())
            for k in ("retention_days", "faces_days"):
                if k in b:
                    set_setting(k, max(1, min(3650, int(b[k]))))
            if b.get("regen_pos"):
                set_setting("pos_key", secrets.token_urlsafe(24))
            for k in ("tg_token", "tg_chat"):
                if k in b:
                    set_setting(k, str(b[k]).strip()[:200])
            prune()
            return self.send_json(200, {"ok": True})
        self.send_json(404, {"error": "Topilmadi"})

    # ---------------------------------------------------------------- DELETE
    def api_delete(self, path, q, b):
        if path.startswith("/api/users/"):
            u = self.need(("admin",))
            if not u:
                return
            uid = int(path.rsplit("/", 1)[1])
            if uid == u["id"]:
                return self.send_json(400, {"error": "O'zingizni o'chira olmaysiz"})
            with _db_lock, db() as con:
                con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
                con.execute("DELETE FROM users WHERE id=?", (uid,))
            return self.send_json(200, {"ok": True})
        if path.startswith("/api/cameras/"):
            if not self.need(WRITE_ROLES):
                return
            cid = int(path.rsplit("/", 1)[1])
            with _db_lock, db() as con:
                con.execute("DELETE FROM cameras WHERE id=?", (cid,))
            try:
                os.remove(os.path.join(DATA, "snaps", f"{cid}.jpg"))
            except OSError:
                pass
            return self.send_json(200, {"ok": True})
        if path == "/api/people":
            if not self.need(WRITE_ROLES):
                return
            store, name = (q.get("store") or [""])[0], (q.get("name") or [""])[0]
            with _db_lock, db() as con:
                ids = [r["id"] for r in con.execute("SELECT id FROM people_img WHERE store=? AND name=?", (store, name))]
                con.execute("DELETE FROM people_img WHERE store=? AND name=?", (store, name))
            for i in ids:
                try:
                    os.remove(os.path.join(DATA, "people", f"{i}.jpg"))
                except OSError:
                    pass
            return self.send_json(200, {"ok": True, "n": len(ids)})
        if path.startswith("/api/agents/"):
            if not self.need(("admin",)):
                return
            aid = int(path.rsplit("/", 1)[1])
            with _db_lock, db() as con:
                con.execute("UPDATE cameras SET agent_id=NULL WHERE agent_id=?", (aid,))
                con.execute("DELETE FROM agents WHERE id=?", (aid,))
            return self.send_json(200, {"ok": True})
        if path == "/api/hist":
            if not self.need(("admin",)):
                return
            with _db_lock, db() as con:
                con.execute("DELETE FROM hist")
                con.execute("DELETE FROM faces")
            return self.send_json(200, {"ok": True})
        if path == "/api/sales":
            if not self.need(WRITE_ROLES):
                return
            day, store = (q.get("day") or [""])[0], (q.get("store") or [""])[0]
            with _db_lock, db() as con:
                con.execute("DELETE FROM sales WHERE day=? AND store=?", (day, store))
            return self.send_json(200, {"ok": True})
        self.send_json(404, {"error": "Topilmadi"})


def main():
    ap = argparse.ArgumentParser(description="Task Vision server")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--local-only", action="store_true", help="faqat shu kompyuterdan kirish")
    args = ap.parse_args()
    init_db()
    threading.Thread(target=pruner, daemon=True).start()
    host = "127.0.0.1" if args.local_only else "0.0.0.0"
    srv = ThreadingHTTPServer((host, args.port), Handler)
    print("=" * 56)
    print(" Task Vision server ishga tushdi")
    print(f"   Shu kompyuterda:  http://localhost:{args.port}")
    if not args.local_only:
        for ip in lan_ips():
            print(f"   Telefon/boshqa kompyuter (bitta Wi-Fi): http://{ip}:{args.port}")
    print(f"   Ma'lumotlar bazasi: {DB_PATH}")
    print(" To'xtatish: Ctrl+C yoki shu oynani yoping")
    print("=" * 56)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
