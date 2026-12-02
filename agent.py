"""
Task Vision kamera agenti.

Ko'p IP (RTSP) va USB kameralarni bir vaqtda tahlil qiladi va natijani markaziy serverga yuboradi:
odamlar soni, kirdi/chiqdi, zonalar (tashrif, turish vaqti), xavfli zona, transport, soatlar bo'yicha.
Video serverga yuborilmaydi: faqat raqamlar va har 30 soniyada bitta kichik kadr (sozlash uchun).

Kameralar saytdagi "Kameralar" sahifasida qo'shiladi. Agent ularni o'zi serverdan oladi.

Ishga tushirish:
    python agent.py --server http://192.168.1.10:8000 --key tva_XXXXXXXX
    python agent.py --server https://sizning-manzil.trycloudflare.com --key tva_XXXX --device 0   # NVIDIA videokarta bilan

Kalit saytdagi "Kameralar" sahifasida agent yaratilganda beriladi.
"""

import argparse
import json
import os
import platform
import signal
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime

os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;10000000|timeout;10000000")

import cv2  # noqa: E402
from ultralytics import YOLO  # noqa: E402

PERSON = 0
VEH = {2: "Mashina", 3: "Mototsikl", 5: "Avtobus", 7: "Yuk mashinasi"}
CONFIG_EVERY = 60      # sozlamalarni serverdan qayta olish (soniya)
REPORT_EVERY = 10      # holat va jonli raqamlar
HIST_EVERY = 60        # kunlik yig'indini saqlash
SNAP_EVERY = 30        # kichik kadr (sozlash va ko'rish uchun)
LINE_MARGIN = 0.03     # kirdi/chiqdi chizig'i atrofidagi o'lik zona (kadr kengligining 3%)


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- server bilan aloqa

class Api:
    def __init__(self, server, key):
        self.base = server.rstrip("/")
        self.key = key

    def _req(self, method, path, body=None, ctype="application/json"):
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"X-Agent-Key": self.key, "Content-Type": ctype})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            return json.loads(raw) if raw and ctype == "application/json" else {}

    def get(self, path):
        return self._req("GET", path)

    def post(self, path, obj):
        return self._req("POST", path, obj)

    def post_jpeg(self, path, data):
        return self._req("POST", path, data, "image/jpeg")

    def get_bytes(self, path):
        req = urllib.request.Request(self.base + path, headers={"X-Agent-Key": self.key})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read()


# ---------------------------------------------------------------- yuz tanish (OpenCV YuNet + SFace)

MODEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
FACE_FILES = {
    "face_detection_yunet_2023mar.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
FACE_THRESH = 0.363     # SFace uchun tavsiya etilgan o'xshashlik chegarasi (kosinus)
FACE_VOTES = 2          # ism berish uchun kerakli mos kelishlar soni


class FaceID:
    """Saytda bazaga qo'shilgan odamlarning yuz rasmlarini serverdan olib, kameradagi yuzlar bilan solishtiradi."""

    def __init__(self, api):
        os.makedirs(MODEL_DIR, exist_ok=True)
        for name, url in FACE_FILES.items():
            p = os.path.join(MODEL_DIR, name)
            if not os.path.exists(p):
                log("Yuz modeli yuklanmoqda:", name)
                urllib.request.urlretrieve(url, p + ".part")
                os.replace(p + ".part", p)
        self.api = api
        self.det = cv2.FaceDetectorYN.create(os.path.join(MODEL_DIR, "face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.7, 0.3, 50)
        self.rec = cv2.FaceRecognizerSF.create(os.path.join(MODEL_DIR, "face_recognition_sface_2021dec.onnx"), "")
        self.cache = {}    # rasm id -> yuz izi (yoki None, agar rasmda yuz topilmasa)
        self.people = {}   # do'kon -> [(ism, xodimmi, [izlar])]
        self.lock = threading.Lock()

    def faces(self, img):
        h, w = img.shape[:2]
        with self.lock:
            self.det.setInputSize((w, h))
            _, f = self.det.detect(img)
        return [] if f is None else list(f)

    def feature(self, img, face):
        with self.lock:
            return self.rec.feature(self.rec.alignCrop(img, face)).copy()

    def sync(self):
        data = self.api.get("/api/agent/people")["people"]
        people = {}
        for p in data:
            feats = []
            for iid in p["imgs"]:
                if iid not in self.cache:
                    try:
                        import numpy as np
                        img = cv2.imdecode(np.frombuffer(self.api.get_bytes(f"/api/agent/people/img/{iid}"), np.uint8), cv2.IMREAD_COLOR)
                        fs = self.faces(img) if img is not None else []
                        self.cache[iid] = self.feature(img, max(fs, key=lambda f: f[2] * f[3])) if fs else None
                    except Exception as e:  # noqa: BLE001
                        log("Yuz rasmini olib bo'lmadi:", iid, e)
                        continue
                if self.cache[iid] is not None:
                    feats.append(self.cache[iid])
            if feats:
                people.setdefault(p["store"], []).append((p["name"], bool(p["staff"]), feats))
        self.people = people
        return sum(len(v) for v in people.values())

    def identify(self, store, feat):
        best, bs, staff = None, 0.0, False
        for name, st, feats in self.people.get(store, []):
            for k in feats:
                with self.lock:
                    s = self.rec.match(feat, k, cv2.FaceRecognizerSF_FR_COSINE)
                if s > bs:
                    best, bs, staff = name, s, st
        return (best, staff, bs) if bs >= FACE_THRESH else (None, False, bs)


# ---------------------------------------------------------------- kameradan o'qish

class Grabber(threading.Thread):
    """Kameradan uzluksiz o'qiydi va faqat eng oxirgi kadrni saqlaydi (RTSP kechikmasligi uchun)."""

    def __init__(self, url):
        super().__init__(daemon=True)
        self.url = url
        self.frame = None
        self.frame_t = 0.0
        self.msg = "ulanmoqda"
        self.stop = False
        self.lock = threading.Lock()

    def run(self):
        backoff = 2
        while not self.stop:
            src = int(self.url) if self.url.strip().isdigit() else self.url
            cap = cv2.VideoCapture(src, cv2.CAP_DSHOW) if isinstance(src, int) and os.name == "nt" else cv2.VideoCapture(src)
            if not cap.isOpened():
                self.msg = "kameraga ulanib bo'lmadi (manzil, login/parol yoki tarmoqni tekshiring)"
                cap.release()
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            self.msg, backoff, fails = "ok", 2, 0
            while not self.stop:
                ok, fr = cap.read()
                if not ok or fr is None:
                    fails += 1
                    if fails > 25:
                        self.msg = "kameradan tasvir kelmay qoldi, qayta ulanmoqda"
                        break
                    time.sleep(0.1)
                    continue
                fails = 0
                with self.lock:
                    self.frame, self.frame_t = fr, time.time()
                if isinstance(src, int):
                    time.sleep(0.01)
            cap.release()

    def latest(self):
        with self.lock:
            return self.frame, self.frame_t


# ---------------------------------------------------------------- kuzatuv (IoU bo'yicha)

def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i
    return i / u if u > 0 else 0.0


class Tracker:
    """Kadrdan kadrga bir xil odamni bog'laydi. 3 marta ko'ringandan keyin sanaladi."""

    def __init__(self, keep=3.0):
        self.tracks, self.next_id, self.keep = [], 1, keep

    def update(self, boxes, w, h, now):
        self.tracks = [t for t in self.tracks if now - t["last"] < self.keep]
        used, cur, new = set(), [], []
        for b in boxes:
            best, bs = None, 0.2
            for t in self.tracks:
                if id(t) in used or now - t["last"] > self.keep / 2:
                    continue
                s = iou(b, t["box"])
                if s < 0.2:
                    dx = ((b[0] + b[2]) - (t["box"][0] + t["box"][2])) / 2 / w
                    dy = ((b[1] + b[3]) - (t["box"][1] + t["box"][3])) / 2 / h
                    if (dx * dx + dy * dy) ** 0.5 < 0.15:
                        s = 0.21
                if s > bs:
                    best, bs = t, s
            if best is None:
                best = {"id": 0, "box": b, "hits": 0, "last": now, "first": now, "pos": None, "zin": {}}
                self.tracks.append(best)
            used.add(id(best))
            best["box"], best["last"] = b, now
            best["hits"] += 1
            if best["hits"] == 3 and not best["id"]:
                best["id"] = self.next_id
                self.next_id += 1
                new.append(best)
            if best["id"]:
                cur.append(best)
        return cur, new


# ---------------------------------------------------------------- bitta kamera holati

class Camera:
    fid = None  # FaceID (main() da o'rnatiladi)

    def __init__(self, c, api):
        self.api = api
        self.frame_i = 0
        self.grab = None
        self.apply(c)
        self.reset_day()
        self.last_proc = self.last_snap = 0.0
        self.proc_times = []
        self.now_people, self.now_veh = [], []

    def apply(self, c):
        self.id, self.name, self.store = c["id"], c["name"], c["store"]
        self.cfg = c.get("cfg") or {}
        self.fps = max(0.5, min(15.0, float(self.cfg.get("fps") or 3)))
        url = c["url"]
        if self.grab is None or self.grab.url != url:
            if self.grab:
                self.grab.stop = True
            self.grab = Grabber(url)
            self.grab.start()

    def reset_day(self):
        self.day = date.today().isoformat()
        self.start = int(time.time())
        self.people = Tracker()
        self.vehicles = Tracker()
        self.n = self.inc = self.outc = self.veh = 0
        self.hours = [0] * 24
        self.zones = {}
        self.danger_last = {}
        self.staff = {}    # xodim ismi -> [kelgan, oxirgi ko'rilgan] (ms)
        self.known = {}    # tanilgan mijoz ismi -> necha marta

    def stop(self):
        if self.grab:
            self.grab.stop = True

    # -- bitta kadrni tahlil qilish
    def process(self, frame, res, now):
        h, w = frame.shape[:2]
        if date.today().isoformat() != self.day:
            self.push_hist()
            self.reset_day()
        people, vehs = [], []
        if res.boxes is not None and len(res.boxes):
            for cls, xyxy in zip(res.boxes.cls.int().tolist(), res.boxes.xyxy.tolist()):
                (people if cls == PERSON else vehs).append(xyxy + [cls])
        cur, new = self.people.update([p[:4] for p in people], w, h, now)
        for t in new:
            t["hour"] = datetime.now().hour
            if not t.get("staff"):  # xodimlar mijozlar soniga qo'shilmaydi
                self.n += 1
                self.hours[t["hour"]] += 1
        self.recognize(frame, cur, now)
        vcur, vnew = self.vehicles.update([v[:4] for v in vehs], w, h, now)
        for t in vnew:
            t["cls"] = next((x[4] for x in vehs if x[:4] == t["box"]), 2)
        self.veh += len(vnew)
        self.now_people, self.now_veh = cur, vcur

        line = self.cfg.get("line") or {}
        zones = self.cfg.get("zones") or []
        for t in cur:
            x1, y1, x2, y2 = t["box"]
            cx, cy = (x1 + x2) / 2 / w, (y1 + y2) / 2 / h
            fx, fy = cx, min(0.999, y2 / h)
            # kirdi / chiqdi: odam chiziqning bir tomonidan ikkinchi tomoniga aniq o'tganda sanaladi.
            # Chiziq atrofidagi 3% "o'lik zona" chiziq ustida turib qimirlaganlarni sanamaslik uchun.
            if line.get("on"):
                pos, L = (cx if line.get("vertical", True) else cy), float(line.get("pos", 0.5))
                side = -1 if pos < L - LINE_MARGIN else (1 if pos > L + LINE_MARGIN else 0)
                if side:
                    if t.get("side") == -1 and side == 1:
                        self.inc += 1
                    elif t.get("side") == 1 and side == -1:
                        self.outc += 1
                    t["side"] = side
            # zonalar: oyoq nuqtasi
            for z in zones:
                zx1, zy1, zx2, zy2 = z["z"]
                inside = zx1 <= fx <= zx2 and zy1 <= fy <= zy2
                st = self.zones.setdefault(z["name"], {"v": 0, "d": 0.0})
                if inside and not t["zin"].get(z["name"]):
                    t["zin"][z["name"]] = now
                    st["v"] += 1
                    if z.get("danger") and now - self.danger_last.get(z["name"], 0) > 60:
                        self.danger_last[z["name"]] = now
                        self.event("signal", f"xavfli zonaga ({z['name']}) odam kirdi")
                elif not inside and t["zin"].get(z["name"]):
                    st["d"] += now - t["zin"][z["name"]]
                    t["zin"][z["name"]] = 0
        # ko'rinmay qolganlar zonadan chiqqan hisoblanadi
        alive = {id(t) for t in cur}
        for t in self.people.tracks:
            if id(t) not in alive:
                for zn, t0 in list(t["zin"].items()):
                    if t0:
                        self.zones.setdefault(zn, {"v": 0, "d": 0.0})["d"] += max(0.0, t["last"] - t0)
                        t["zin"][zn] = 0

        self.proc_times = [x for x in self.proc_times if now - x < 10] + [now]
        if now - self.last_snap > SNAP_EVERY:
            self.last_snap = now
            self.snapshot(frame)

    # -- yuz tanish: har bir odamning tanasi yuqori qismidan yuz qidiriladi
    def recognize(self, frame, cur, now):
        fid = Camera.fid
        if fid is None or not fid.people.get(self.store):
            return
        self.frame_i += 1
        H, W = frame.shape[:2]
        for t in cur:
            if t.get("name"):
                if t.get("staff"):
                    self.staff[t["name"]][1] = int(now * 1000)
                continue
            if t.get("ftries", 0) >= 60 or (self.frame_i + t["id"]) % 2:
                continue
            t["ftries"] = t.get("ftries", 0) + 1
            x1, y1, x2, y2 = (int(max(0, v)) for v in t["box"])
            crop = frame[y1:min(H, y1 + int((y2 - y1) * 0.6) + 1), x1:min(W, x2)]
            if crop.shape[0] < 40 or crop.shape[1] < 30:
                continue
            if crop.shape[1] < 200:  # kichik (uzoqdagi) odamlarda yuzni kattalashtirib qidiramiz
                k = 200 / crop.shape[1]
                crop = cv2.resize(crop, None, fx=k, fy=k)
            faces = fid.faces(crop)
            if not faces:
                continue
            face = max(faces, key=lambda f: f[2] * f[3])
            if face[2] < 24:
                continue
            name, staff, _ = fid.identify(self.store, fid.feature(crop, face))
            if not name:
                continue
            v = t.setdefault("votes", {})
            v[name] = v.get(name, 0) + 1
            if v[name] >= FACE_VOTES:
                t["name"], t["staff"] = name, staff
                if staff:
                    if t["id"]:  # allaqachon mijoz deb sanalgan bo'lsa, chiqaramiz
                        self.n = max(0, self.n - 1)
                        self.hours[t.get("hour", datetime.now().hour)] = max(0, self.hours[t.get("hour", datetime.now().hour)] - 1)
                    s = self.staff.setdefault(name, [int(t["first"] * 1000), int(now * 1000)])
                    s[0], s[1] = min(s[0], int(t["first"] * 1000)), int(now * 1000)
                    log(f"[{self.name}] xodim tanildi: {name}")
                else:
                    self.known[name] = self.known.get(name, 0) + 1
                    log(f"[{self.name}] tanildi: {name}")

    # -- serverga yuborish
    def live(self):
        return {"now": len(self.now_people), "n": self.n, "in": self.inc, "out": self.outc, "veh": self.veh,
                "fps": round(len(self.proc_times) / 10, 1), "names": sorted({t["name"] for t in self.now_people if t.get("name")})}

    def agg(self):
        return {"store": self.store, "cam": self.name, "src": "agent", "n": self.n, "m": 0, "f": 0, "u": self.n,
                "in": self.inc, "out": self.outc, "veh": self.veh, "ret": 0, "hours": self.hours,
                "zones": {k: {"v": v["v"], "d": round(v["d"])} for k, v in self.zones.items()}, "staff": self.staff,
                "known": self.known, "moods": {}}

    def push_hist(self):
        if not (self.n or self.inc or self.outc or self.veh or self.staff):
            return
        try:
            self.api.post("/api/agent/hist", {"day": self.day, "skey": f"{self.id}|{self.start}", "agg": self.agg()})
        except Exception as e:  # noqa: BLE001
            log(f"[{self.name}] tarixni yuborib bo'lmadi:", e)

    def event(self, kind, text):
        log(f"[{self.name}] {text}")
        try:
            self.api.post("/api/agent/event", {"camera_id": self.id, "kind": kind, "text": text})
        except Exception as e:  # noqa: BLE001
            log("hodisani yuborib bo'lmadi:", e)

    def snapshot(self, frame):
        img = frame.copy()
        h, w = img.shape[:2]
        for t in self.now_people:
            x1, y1, x2, y2 = map(int, t["box"])
            col = (255, 140, 40) if t.get("staff") else (0, 200, 80)
            cv2.rectangle(img, (x1, y1), (x2, y2), col, max(2, w // 400))
            if t.get("name"):
                label = t["name"] + (" (xodim)" if t.get("staff") else "")
                fs = max(0.5, w / 1400)
                (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, fs, 2)
                cv2.rectangle(img, (x1, max(0, y1 - th - 10)), (x1 + tw + 8, y1), col, -1)
                cv2.putText(img, label, (x1 + 4, y1 - 5), cv2.FONT_HERSHEY_SIMPLEX, fs, (255, 255, 255), 2)
        for t in self.now_veh:
            x1, y1, x2, y2 = map(int, t["box"])
            cv2.rectangle(img, (x1, y1), (x2, y2), (160, 160, 160), max(2, w // 400))
        scale = 640 / w if w > 640 else 1.0
        if scale < 1:
            img = cv2.resize(img, (640, int(h * scale)))
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            try:
                self.api.post_jpeg(f"/api/agent/snap?camera={self.id}", buf.tobytes())
            except Exception as e:  # noqa: BLE001
                log(f"[{self.name}] kadrni yuborib bo'lmadi:", e)


# ---------------------------------------------------------------- asosiy tsikl

def main():
    ap = argparse.ArgumentParser(description="Task Vision kamera agenti")
    ap.add_argument("--server", required=True, help="Server manzili, masalan http://192.168.1.10:8000")
    ap.add_argument("--key", required=True, help="Saytdagi 'Kameralar' sahifasida berilgan agent kaliti")
    ap.add_argument("--model", default="yolov8n.pt", help="YOLO modeli (yolov8n.pt tez, yolov8s.pt aniqroq)")
    ap.add_argument("--device", default="", help="cpu yoki 0 (NVIDIA videokarta). Bo'sh: avtomatik")
    ap.add_argument("--conf", type=float, default=0.4)
    ap.add_argument("--no-face", action="store_true", help="Yuz tanishni o'chirish (faqat sanash)")
    args = ap.parse_args()

    api = Api(args.server, args.key)
    log("Serverga ulanmoqda:", args.server)
    try:
        conf = api.get("/api/agent/config")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Server kalitni qabul qilmadi ({e.code}). Saytdagi 'Kameralar' sahifasidan kalitni tekshiring.")
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"Serverga ulanib bo'lmadi: {e}\nManzil to'g'riligini va server ishlayotganini tekshiring.")
    log(f"Agent: {conf['agent']['name']}. Kameralar: {len(conf['cameras'])}")

    device = args.device
    if not device:
        try:
            import torch
            device = "0" if torch.cuda.is_available() else "cpu"
        except ImportError:
            device = "cpu"
    log("Model yuklanmoqda:", args.model, "| qurilma:", "NVIDIA videokarta" if device != "cpu" else "protsessor")
    model = YOLO(args.model)

    def sync_faces():
        if Camera.fid is None:
            return
        try:
            log(f"Yuz bazasi: {Camera.fid.sync()} kishi (rasmlari bor)")
        except Exception as e:  # noqa: BLE001
            log("Yuz bazasini olib bo'lmadi:", e)

    if not args.no_face:
        try:
            Camera.fid = FaceID(api)
        except Exception as e:  # noqa: BLE001
            log("Yuz tanish o'chirildi:", e)
    sync_faces()

    cams = {}
    running = [True]

    def sync(cfg):
        wanted = {c["id"]: c for c in cfg["cameras"] if c["enabled"]}
        for cid in list(cams):
            if cid not in wanted:
                cams[cid].push_hist()
                cams[cid].stop()
                del cams[cid]
                log("Kamera o'chirildi:", cid)
        for cid, c in wanted.items():
            if cid in cams:
                cams[cid].apply(c)
            else:
                cams[cid] = Camera(c, api)
                log(f"Kamera qo'shildi: {c['store']} / {c['name']}")

    def shutdown(*_):
        running[0] = False
    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, shutdown)

    sync(conf)
    t_conf = t_rep = t_hist = time.time()
    info = {"host": platform.node(), "device": device, "model": args.model}
    log("Ishlayapti. To'xtatish: Ctrl+C")
    while running[0]:
        now = time.time()
        batch = []
        for c in cams.values():
            fr, ft = c.grab.latest()
            if fr is not None and now - ft < 5 and now - c.last_proc >= 1.0 / c.fps:
                c.last_proc = now
                batch.append((c, fr))
        if batch:
            try:
                results = model.predict([fr for _, fr in batch], conf=args.conf, classes=[0, 2, 3, 5, 7],
                                        device=device, verbose=False)
                for (c, fr), res in zip(batch, results):
                    c.process(fr, res, now)
            except Exception as e:  # noqa: BLE001
                log("Tahlilda xato:", e)
        else:
            time.sleep(0.02)

        if now - t_rep > REPORT_EVERY:
            t_rep = now
            rep = []
            for c in cams.values():
                _, ft = c.grab.latest()
                ok = c.grab.msg == "ok" and now - ft < 15
                rep.append({"id": c.id, "status": "ok" if ok else "error", "msg": "" if ok else c.grab.msg, "live": c.live()})
            info["fps"] = round(sum(len(c.proc_times) for c in cams.values()) / 10, 1)
            try:
                api.post("/api/agent/report", {"cameras": rep, "info": info})
            except Exception as e:  # noqa: BLE001
                log("Serverga holat yuborib bo'lmadi:", e)
        if now - t_hist > HIST_EVERY:
            t_hist = now
            for c in cams.values():
                c.push_hist()
        if now - t_conf > CONFIG_EVERY:
            t_conf = now
            try:
                sync(api.get("/api/agent/config"))
            except Exception as e:  # noqa: BLE001
                log("Sozlamalarni olib bo'lmadi:", e)
            sync_faces()

    log("To'xtatilmoqda, natijalar saqlanmoqda...")
    for c in cams.values():
        c.push_hist()
        c.stop()


if __name__ == "__main__":
    main()
