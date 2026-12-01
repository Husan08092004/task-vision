"""
Task Vision - kamera orqali obyektlarni real vaqtda aniqlash (YOLO).

Ishga tushirish:
    python vision.py                 # kompyuter kamerasi (0)
    python vision.py --source 1      # ikkinchi kamera
    python vision.py --source http://192.168.1.5:8080/video   # telefon kamerasi
    python vision.py --no-gender     # jinsni aniqlashsiz (tezroq)

Rejimlar (tugmalar):
    1 - Barcha obyektlarni aniqlash
    2 - Odam sanash (hozir / eng ko'p / jami, erkak va ayol alohida)
    3 - Chiziqdan o'tish: kirdi / chiqdi sanagich (erkak va ayol alohida)
        (sichqoncha bilan bosib chiziq joyini o'zgartirasiz)
    4 - Xavfli zona: zonaga odam kirsa signal + rasm saqlanadi
        (sichqoncha bilan tortib zonani chizasiz)
    5 - Yuz tanish + jins: bazadagi odamlarni ismi va jinsi bilan taniydi,
        notanishlarni rasmga olib unknown/ papkaga saqlaydi

Boshqa tugmalar:
    f        - kameradagi yuzni bazaga qo'shish (ismni terminalda yozasiz)
    e        - Excel hisobotni hozir saqlash (reports/)
    r        - sanagichlarni nolga qaytarish
    s        - skrinshot saqlash (screenshots/)
    q / ESC  - chiqish (Excel hisobot avtomatik saqlanadi)

Excel hisobot har 60 soniyada va chiqishda avtomatik yangilanadi.
"""

import argparse
import os
import time
import urllib.request
from collections import Counter

import cv2
import numpy as np
from ultralytics import YOLO

try:
    import winsound  # faqat Windowsda bor
except ImportError:
    winsound = None

PERSON = 0  # COCO datasetida "person" klassi raqami
WINDOW = "Task Vision"
MODES = {
    1: "Barcha obyektlar",
    2: "Odam sanash",
    3: "Chiziqdan o'tish",
    4: "Xavfli zona",
    5: "Yuz tanish",
}

GREEN = (0, 255, 0)
YELLOW = (0, 255, 255)
RED = (0, 0, 255)
BLUE = (255, 128, 0)
PINK = (203, 102, 255)
WHITE = (255, 255, 255)
GRAY = (180, 180, 180)

MALE, FEMALE = "Erkak", "Ayol"
GENDER_COLOR = {MALE: BLUE, FEMALE: PINK, None: GREEN}

# Jins modeli (OpenCV DNN, Caffe). Birinchi ishga tushishda yuklab olinadi.
MODEL_DIR = "models"
GENDER_FILES = {
    "gender_deploy.prototxt":
        "https://raw.githubusercontent.com/smahesh29/Gender-and-Age-Detection/master/gender_deploy.prototxt",
    "gender_net.caffemodel":
        "https://github.com/smahesh29/Gender-and-Age-Detection/raw/master/gender_net.caffemodel",
}
GENDER_MEAN = (78.4263377603, 87.7689143744, 114.895847746)
GENDER_CHECK_EVERY = 5    # har bir odamni har necha kadrda bir tekshirish
GENDER_MIN_VOTES = 3      # qaror qilish uchun kamida nechta yuz namunasi
GENDER_MAX_VOTES = 15     # shuncha namunadan keyin tekshirishni to'xtatish

REPORT_DIR = "reports"
AUTOSAVE_SEC = 60

# Yuz tanish modellari (OpenCV Zoo: YuNet - yuz topish, SFace - yuzni tanish)
FACE_FILES = {
    "face_detection_yunet_2023mar.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
FACES_DIR = "faces"          # faces/<Ism>/*.jpg - tanish odamlar bazasi
UNKNOWN_DIR = "unknown"      # notanish yuzlar rasmlari
FACE_THRESH = 0.363          # o'xshashlik chegarasi (SFace uchun tavsiya etilgan)
FACE_LOG_EVERY = 30          # bitta odamni Excelga necha soniyada bir yozish
UNKNOWN_LOG_EVERY = 10       # notanish yuzni necha soniyada bir saqlash


def parse_args():
    p = argparse.ArgumentParser(description="Kamera orqali obyekt aniqlash")
    p.add_argument("--source", default="0",
                   help="Kamera raqami (0, 1, ...) yoki telefon kamerasi URL manzili")
    p.add_argument("--model", default="yolov8n.pt",
                   help="YOLO modeli: yolov8n.pt (tez), yolov8s.pt, yolov8m.pt (aniqroq)")
    p.add_argument("--conf", type=float, default=0.4,
                   help="Ishonch chegarasi (0..1)")
    p.add_argument("--mode", type=int, default=1, choices=MODES.keys(),
                   help="Boshlang'ich rejim (1-4)")
    p.add_argument("--no-gender", action="store_true",
                   help="Jinsni aniqlashni o'chirish")
    p.add_argument("--no-face", action="store_true",
                   help="Yuz tanishni o'chirish")
    return p.parse_args()


def open_camera(source):
    src = int(source) if source.isdigit() else source
    if isinstance(src, int) and os.name == "nt":
        cap = cv2.VideoCapture(src, cv2.CAP_DSHOW)  # Windowsda tezroq ochiladi
    else:
        cap = cv2.VideoCapture(src)
    if not cap.isOpened():
        raise SystemExit(
            f"Kamerani ochib bo'lmadi: {source}\n"
            "- Kompyuter kamerasi uchun: boshqa dastur (Zoom, Telegram) kamerani band qilmaganini tekshiring yoki --source 1 sinab ko'ring.\n"
            "- Telefon uchun: telefon va kompyuter bitta Wi-Fi tarmog'ida ekanini va URL to'g'riligini tekshiring."
        )
    return cap


def text(img, msg, pos, color=WHITE, scale=0.7):
    """Qora fon ustida o'qilishi oson matn."""
    x, y = pos
    (w, h), _ = cv2.getTextSize(msg, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)
    cv2.rectangle(img, (x - 4, y - h - 6), (x + w + 4, y + 6), (0, 0, 0), -1)
    cv2.putText(img, msg, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, 2)


def download(files):
    """Model fayllari yo'q bo'lsa internetdan yuklab oladi."""
    os.makedirs(MODEL_DIR, exist_ok=True)
    for name, url in files.items():
        path = os.path.join(MODEL_DIR, name)
        if not os.path.exists(path):
            print(f"Model yuklanmoqda: {name} ...")
            tmp = path + ".part"
            urllib.request.urlretrieve(url, tmp)
            os.replace(tmp, path)


def imread_any(path):
    """Windowsda kirill/o'zbek harfli yo'llarni ham o'qiydi."""
    data = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def imwrite_any(path, img):
    ok, buf = cv2.imencode(os.path.splitext(path)[1] or ".jpg", img)
    if ok:
        buf.tofile(path)
    return ok


# ---------------------------------------------------------------- yuz tanish

class FaceID:
    """Yuzlarni topadi va faces/ papkadagi odamlar bilan solishtiradi."""

    def __init__(self):
        download(FACE_FILES)
        self.det = cv2.FaceDetectorYN.create(
            os.path.join(MODEL_DIR, "face_detection_yunet_2023mar.onnx"), "",
            (320, 320), 0.8, 0.3, 5000)
        self.rec = cv2.FaceRecognizerSF.create(
            os.path.join(MODEL_DIR, "face_recognition_sface_2021dec.onnx"), "")
        self.known = {}  # ism -> [yuz belgilari (feature)]
        self.load()

    def detect(self, img):
        h, w = img.shape[:2]
        self.det.setInputSize((w, h))
        _, faces = self.det.detect(img)
        return [] if faces is None else list(faces)

    def feature(self, img, face):
        return self.rec.feature(self.rec.alignCrop(img, face)).copy()

    def load(self):
        os.makedirs(FACES_DIR, exist_ok=True)
        self.known.clear()
        for name in sorted(os.listdir(FACES_DIR)):
            folder = os.path.join(FACES_DIR, name)
            if not os.path.isdir(folder):
                continue
            for fn in os.listdir(folder):
                if not fn.lower().endswith((".jpg", ".jpeg", ".png", ".bmp")):
                    continue
                img = imread_any(os.path.join(folder, fn))
                if img is None:
                    continue
                faces = self.detect(img)
                if not faces:
                    print(f"  Yuz topilmadi, o'tkazib yuborildi: {name}/{fn}")
                    continue
                face = max(faces, key=lambda f: f[2] * f[3])
                self.known.setdefault(name, []).append(self.feature(img, face))
        total = sum(len(v) for v in self.known.values())
        print(f"Yuz bazasi: {len(self.known)} kishi, {total} ta rasm")

    def identify(self, feat):
        """(ism yoki None, o'xshashlik 0..1)"""
        best, best_score = None, 0.0
        for name, feats in self.known.items():
            for k in feats:
                s = self.rec.match(feat, k, cv2.FaceRecognizerSF_FR_COSINE)
                if s > best_score:
                    best, best_score = name, s
        return (best if best_score >= FACE_THRESH else None), best_score

    def register(self, img, name):
        """Kadrdagi eng katta yuzni 'name' nomi bilan bazaga qo'shadi."""
        faces = self.detect(img)
        if not faces:
            return False
        face = max(faces, key=lambda f: f[2] * f[3])
        x, y, w, h = map(int, face[:4])
        H, W = img.shape[:2]
        crop = img[max(y - h, 0):min(y + 2 * h, H), max(x - w, 0):min(x + 2 * w, W)]
        folder = os.path.join(FACES_DIR, name)
        os.makedirs(folder, exist_ok=True)
        imwrite_any(os.path.join(folder, time.strftime("%Y%m%d_%H%M%S.jpg")), crop)
        self.known.setdefault(name, []).append(self.feature(img, face))
        return True


def load_face(disabled):
    if disabled:
        return None
    try:
        return FaceID()
    except Exception as e:
        print(f"Yuz tanish o'chirildi: {e}\n"
              f"Fayllarni qo'lda yuklab '{MODEL_DIR}/' papkasiga qo'ying:")
        for name, url in FACE_FILES.items():
            print(f"  {name}: {url}")
        return None


# ---------------------------------------------------------------- jins

class GenderEstimator:
    """Odam ramkasi ichidan yuzni topib, erkak/ayol ehtimolini qaytaradi."""

    def __init__(self):
        download(GENDER_FILES)
        self.net = cv2.dnn.readNet(os.path.join(MODEL_DIR, "gender_net.caffemodel"),
                                   os.path.join(MODEL_DIR, "gender_deploy.prototxt"))
        self.face = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml")

    def male_prob(self, frame, x1, y1, x2, y2):
        """Erkak bo'lish ehtimoli (0..1) yoki yuz ko'rinmasa None."""
        h, w = frame.shape[:2]
        x1, y1 = max(x1, 0), max(y1, 0)
        x2, y2 = min(x2, w), min(y1 + int((y2 - y1) * 0.6), h)  # yuz yuqori qismda
        crop = frame[y1:y2, x1:x2]
        if crop.shape[0] < 40 or crop.shape[1] < 30:
            return None
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        faces = self.face.detectMultiScale(gray, 1.1, 5, minSize=(24, 24))
        if len(faces) == 0:
            return None
        return self.male_prob_face(crop, *max(faces, key=lambda f: f[2] * f[3]))

    def male_prob_face(self, img, fx, fy, fw, fh):
        """Yuz to'rtburchagi ma'lum bo'lsa, erkak bo'lish ehtimoli (0..1)."""
        fx, fy, fw, fh = int(fx), int(fy), int(fw), int(fh)
        pad = int(0.2 * fw)
        ch, cw = img.shape[:2]
        face = img[max(fy - pad, 0):min(fy + fh + pad, ch),
                   max(fx - pad, 0):min(fx + fw + pad, cw)]
        if face.size == 0:
            return None
        blob = cv2.dnn.blobFromImage(face, 1.0, (227, 227), GENDER_MEAN, swapRB=False)
        self.net.setInput(blob)
        return float(self.net.forward()[0][0])  # [Erkak, Ayol]


def load_gender(disabled):
    if disabled:
        return None
    try:
        return GenderEstimator()
    except Exception as e:  # internet yo'q yoki fayl buzilgan
        if "Caffe importer has been removed" in str(e):
            print("\n!!! Jinsni aniqlash O'CHIQ: OpenCV 5 jins modelini o'qiy olmaydi.\n"
                  "!!! Yoqish uchun terminalda bajaring:\n"
                  "!!!     pip install \"opencv-python>=4.8,<5\"\n")
            return None
        print(f"Jinsni aniqlash o'chirildi: {e}\n"
              f"Fayllarni qo'lda yuklab '{MODEL_DIR}/' papkasiga qo'ying:")
        for name, url in GENDER_FILES.items():
            print(f"  {name}: {url}")
        return None


# ---------------------------------------------------------------- holat

class State:
    """Rejimlar uchun sanagichlar va sozlamalar."""

    def __init__(self, mode):
        self.mode = mode
        # sichqoncha bilan o'zgartiriladigan narsalar (kadr o'lchamiga nisbatan 0..1)
        self.line_y = 0.5
        self.zone = (0.55, 0.15, 0.95, 0.85)  # x1, y1, x2, y2
        self.drag_start = None
        self.drag_now = None
        self.frame_size = (640, 480)
        self.frame_idx = 0
        self.fid = None          # FaceID (main() da o'rnatiladi)
        self.ge = None           # GenderEstimator (main() da o'rnatiladi)
        self.name_votes = {}     # ism -> [erkak ehtimollari yig'indisi, soni]
        self.started = time.localtime()
        self.events = []         # (vaqt, hodisa, track id, izoh) - Excel uchun
        self.reset()

    def log(self, kind, tid, note=""):
        self.events.append((time.time(), kind, tid, note))

    def reset(self):
        self.max_people = 0
        self.seen_ids = set()
        self.last_y = {}         # track id -> oldingi markaz y
        self.in_ids = []         # chiziqdan pastga o'tganlar (track id)
        self.out_ids = []        # chiziqdan yuqoriga o'tganlar
        self.last_alarm = 0.0
        self.alarm_count = 0
        self.in_zone = set()     # hozir zonada turgan track id lar
        self.zone_ids = []       # zonaga kirganlar (har kirish alohida)
        self.face_stats = {}     # ism -> [birinchi ko'rilgan, oxirgi, necha marta yozildi]
        self.face_last_log = {}  # ism -> oxirgi Excelga yozilgan vaqt
        self.last_unknown = 0.0
        self.unknown_count = 0
        self.votes = {}          # track id -> [erkak ehtimollari yig'indisi, soni]
        self.last_check = {}     # track id -> oxirgi tekshirilgan kadr

    def gender(self, tid):
        v = self.votes.get(tid)
        if tid is None or not v or v[1] < GENDER_MIN_VOTES:
            return None
        return MALE if v[0] / v[1] >= 0.5 else FEMALE

    def gender_counts(self, ids):
        c = Counter(self.gender(t) for t in ids)
        return c[MALE], c[FEMALE], c[None]


def update_genders(st, ge, frame, people):
    if ge is None:
        return
    for tid, *box in people:
        if tid is None:
            continue
        v = st.votes.setdefault(tid, [0.0, 0])
        if v[1] >= GENDER_MAX_VOTES:
            continue
        if st.frame_idx - st.last_check.get(tid, -GENDER_CHECK_EVERY) < GENDER_CHECK_EVERY:
            continue
        st.last_check[tid] = st.frame_idx
        p = ge.male_prob(frame, *box)
        if p is not None:
            v[0] += p
            v[1] += 1


def gender_line(title, ids, st, color):
    m, f, u = st.gender_counts(ids)
    return (f"{title}: {len(ids)}  (E {m} / A {f} / ? {u})", color)


def on_mouse(event, x, y, flags, st):
    w, h = st.frame_size
    if st.mode == 3 and event == cv2.EVENT_LBUTTONDOWN:
        st.line_y = y / h
        st.last_y.clear()
    elif st.mode == 4:
        if event == cv2.EVENT_LBUTTONDOWN:
            st.drag_start = (x, y)
            st.drag_now = (x, y)
        elif event == cv2.EVENT_MOUSEMOVE and st.drag_start:
            st.drag_now = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and st.drag_start:
            (x1, y1), (x2, y2) = st.drag_start, (x, y)
            if abs(x2 - x1) > 10 and abs(y2 - y1) > 10:
                st.zone = (min(x1, x2) / w, min(y1, y2) / h,
                           max(x1, x2) / w, max(y1, y2) / h)
            st.drag_start = st.drag_now = None


def get_people(results):
    """Kadrdagi odamlar: [(track_id yoki None, x1, y1, x2, y2), ...]"""
    boxes = results.boxes
    if boxes is None or len(boxes) == 0:
        return []
    ids = boxes.id.int().tolist() if boxes.id is not None else [None] * len(boxes)
    out = []
    for tid, cls, xyxy in zip(ids, boxes.cls.int().tolist(), boxes.xyxy.tolist()):
        if cls == PERSON:
            out.append((tid, *map(int, xyxy)))
    return out


def draw_person(img, st, tid, x1, y1, x2, y2, color=None):
    g = st.gender(tid)
    color = color or GENDER_COLOR[g]
    cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
    label = g or "Odam"
    if tid is not None:
        label += f" #{tid}"
    text(img, label, (x1 + 4, max(y1 - 6, 20)), color, 0.55)


# ---------------------------------------------------------------- rejimlar

def mode_all(frame, results, model, st, people, panel):
    img = results.plot()
    names = [model.names[int(c)] for c in results.boxes.cls]
    for name, n in Counter(names).most_common(8):
        panel.append((f"{name}: {n}", YELLOW))
    return img


def mode_people(frame, results, model, st, people, panel):
    img = frame.copy()
    now_ids = []
    for tid, *box in people:
        draw_person(img, st, tid, *box)
        if tid is not None:
            now_ids.append(tid)
    st.max_people = max(st.max_people, len(people))
    m, f, _ = st.gender_counts(now_ids)
    panel.append((f"Hozir kadrda: {len(people)}  (E {m} / A {f})", GREEN))
    panel.append((f"Eng ko'p bir vaqtda: {st.max_people}", YELLOW))
    panel.append(gender_line("Jami har xil odam", st.seen_ids, st, YELLOW))
    return img


def mode_line(frame, results, model, st, people, panel):
    img = frame.copy()
    h, w = img.shape[:2]
    ly = int(st.line_y * h)
    cv2.line(img, (0, ly), (w, ly), YELLOW, 3)
    text(img, "chiziq (joyini o'zgartirish: sichqoncha bilan bosing)",
         (10, max(ly - 10, 20)), YELLOW, 0.5)

    for tid, x1, y1, x2, y2 in people:
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        draw_person(img, st, tid, x1, y1, x2, y2)
        cv2.circle(img, (cx, cy), 5, YELLOW, -1)
        if tid is None:
            continue
        prev = st.last_y.get(tid)
        if prev is not None:
            if prev < ly <= cy:
                st.in_ids.append(tid)
                st.log("Kirdi", tid)
            elif prev >= ly > cy:
                st.out_ids.append(tid)
                st.log("Chiqdi", tid)
        st.last_y[tid] = cy

    panel.append(gender_line("Kirdi (pastga)", st.in_ids, st, GREEN))
    panel.append(gender_line("Chiqdi (yuqoriga)", st.out_ids, st, RED))
    panel.append((f"Ichkarida: {max(len(st.in_ids) - len(st.out_ids), 0)}", YELLOW))
    return img


def mode_zone(frame, results, model, st, people, panel):
    img = frame.copy()
    h, w = img.shape[:2]
    zx1, zy1, zx2, zy2 = (int(st.zone[0] * w), int(st.zone[1] * h),
                          int(st.zone[2] * w), int(st.zone[3] * h))

    intruders = []
    for tid, x1, y1, x2, y2 in people:
        # odamning oyog'i (pastki markaz) zona ichidami
        fx, fy = (x1 + x2) // 2, y2
        inside = zx1 <= fx <= zx2 and zy1 <= fy <= zy2
        # yoki ramkalar sezilarli kesishadimi
        ix = max(0, min(x2, zx2) - max(x1, zx1))
        iy = max(0, min(y2, zy2) - max(y1, zy1))
        overlap = ix * iy / max((x2 - x1) * (y2 - y1), 1)
        if inside or overlap > 0.4:
            intruders.append(tid)
            draw_person(img, st, tid, x1, y1, x2, y2, RED)
        else:
            draw_person(img, st, tid, x1, y1, x2, y2)

    now_in = {t for t in intruders if t is not None}
    for tid in now_in - st.in_zone:
        st.zone_ids.append(tid)
        st.log("Zonaga kirdi", tid)
    st.in_zone = now_in

    alarm = len(intruders) > 0
    zone_color = RED if alarm else YELLOW
    overlay = img.copy()
    cv2.rectangle(overlay, (zx1, zy1), (zx2, zy2), zone_color, -1)
    cv2.addWeighted(overlay, 0.2 if alarm else 0.1, img, 0.8 if alarm else 0.9, 0, img)
    cv2.rectangle(img, (zx1, zy1), (zx2, zy2), zone_color, 3)
    text(img, "XAVFLI ZONA", (zx1 + 6, zy1 + 26), zone_color, 0.6)

    if st.drag_start and st.drag_now:
        cv2.rectangle(img, st.drag_start, st.drag_now, WHITE, 2)

    now = time.time()
    if alarm:
        if int(now * 4) % 2 == 0:  # miltillovchi qizil ramka
            cv2.rectangle(img, (0, 0), (w - 1, h - 1), RED, 12)
        text(img, f"DIQQAT! Zonada {len(intruders)} ta odam",
             (w // 2 - 170, h - 40), RED, 0.8)
        if now - st.last_alarm > 5:  # har 5 soniyada ko'pi bilan 1 marta
            st.last_alarm = now
            st.alarm_count += 1
            os.makedirs("alerts", exist_ok=True)
            path = os.path.join("alerts", time.strftime("alert_%Y%m%d_%H%M%S.jpg"))
            cv2.imwrite(path, img)
            st.log("Signal", None, path)
            print(f"[SIGNAL] Zonaga odam kirdi -> {path}")
            if winsound:
                winsound.Beep(1500, 300)

    m, f, _ = st.gender_counts([t for t in intruders if t is not None])
    panel.append((f"Zonada hozir: {len(intruders)}  (E {m} / A {f})",
                  RED if alarm else GREEN))
    panel.append((f"Signallar soni: {st.alarm_count}", YELLOW))
    panel.append(("Zonani chizish: sichqoncha bilan torting", WHITE))
    return img


def mode_face(frame, results, model, st, people, panel):
    img = frame.copy()
    fid = st.fid
    if fid is None:
        panel.append(("Yuz tanish o'chiq (model yuklanmagan)", RED))
        return img

    now = time.time()
    names_now, unknown_faces = [], []
    genders = Counter()
    for face in fid.detect(frame):
        x, y, w, h = map(int, face[:4])
        name, score = fid.identify(fid.feature(frame, face))

        # jins: tanilgan odam uchun ism bo'yicha ovozlar yig'iladi (barqarorroq)
        gender = None
        if st.ge is not None:
            p = st.ge.male_prob_face(frame, x, y, w, h)
            if p is not None:
                if name:
                    v = st.name_votes.setdefault(name, [0.0, 0])
                    if v[1] < 30:
                        v[0] += p
                        v[1] += 1
                    p = v[0] / v[1]
                gender = MALE if p >= 0.5 else FEMALE
        genders[gender] += 1
        gtxt = f", {gender}" if gender else ""

        if name:
            color, label = GREEN, f"{name}{gtxt} ({score * 100:.0f}%)"
            names_now.append(name)
            s = st.face_stats.setdefault(name, [now, now, 0])
            s[1] = now
            if now - st.face_last_log.get(name, 0) > FACE_LOG_EVERY:
                st.face_last_log[name] = now
                s[2] += 1
                st.log("Tanildi", None, f"{name}{gtxt}")
        else:
            color, label = RED, f"Notanish{gtxt}"
            unknown_faces.append((x, y, w, h))
        cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
        text(img, label, (x, max(y - 8, 20)), color, 0.6)

    if unknown_faces and now - st.last_unknown > UNKNOWN_LOG_EVERY:
        st.last_unknown = now
        st.unknown_count += 1
        os.makedirs(UNKNOWN_DIR, exist_ok=True)
        path = os.path.join(UNKNOWN_DIR, time.strftime("notanish_%Y%m%d_%H%M%S.jpg"))
        imwrite_any(path, img)
        st.log("Notanish yuz", None, path)
        print(f"[NOTANISH] {len(unknown_faces)} ta notanish yuz -> {path}")

    panel.append((f"Bazada: {len(fid.known)} kishi", YELLOW))
    panel.append((f"Hozir tanildi: {', '.join(names_now) or '-'}", GREEN))
    panel.append((f"Notanish yuzlar: {len(unknown_faces)}",
                  RED if unknown_faces else GREEN))
    if st.ge is not None:
        panel.append((f"Yuzlar: Erkak {genders[MALE]} / Ayol {genders[FEMALE]}", YELLOW))
    panel.append(("Yangi odam qo'shish: f tugmasi", WHITE))
    return img


MODE_FUNCS = {1: mode_all, 2: mode_people, 3: mode_line, 4: mode_zone, 5: mode_face}


# ---------------------------------------------------------------- Excel

def save_excel(st):
    """Hisobotni reports/hisobot_<sana>.xlsx ga yozadi. Fayl yo'lini qaytaradi."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="305496")

    def sheet(ws, headers, rows, widths):
        ws.append(headers)
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(horizontal="center")
        for r in rows:
            ws.append(r)
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A2"

    def g(tid):
        return st.gender(tid) or "Aniqlanmagan"

    wb = Workbook()

    # 1) Xulosa
    ws = wb.active
    ws.title = "Xulosa"
    rows = [("Boshlangan vaqt", time.strftime("%Y-%m-%d %H:%M:%S", st.started), "", "", ""),
            ("Oxirgi saqlash", time.strftime("%Y-%m-%d %H:%M:%S"), "", "", ""),
            ("", "", "", "", "")]
    for title, ids in (("Jami har xil odam", st.seen_ids), ("Kirdi", st.in_ids),
                       ("Chiqdi", st.out_ids), ("Zonaga kirdi", st.zone_ids)):
        m, f, u = st.gender_counts(ids)
        rows.append((title, len(ids), m, f, u))
    rows.append(("Ichkarida (kirdi - chiqdi)",
                 max(len(st.in_ids) - len(st.out_ids), 0), "", "", ""))
    rows.append(("Eng ko'p bir vaqtda", st.max_people, "", "", ""))
    rows.append(("Zona signallari", st.alarm_count, "", "", ""))
    rows.append(("Tanilgan kishilar", len(st.face_stats), "", "", ""))
    rows.append(("Notanish yuz rasmlari", st.unknown_count, "", "", ""))
    sheet(ws, ["Ko'rsatkich", "Jami", "Erkak", "Ayol", "Aniqlanmagan"], rows,
          [28, 20, 10, 10, 14])

    # 2) Barcha hodisalar
    rows = [(time.strftime("%Y-%m-%d", time.localtime(t)),
             time.strftime("%H:%M:%S", time.localtime(t)),
             kind, tid if tid is not None else "",
             g(tid) if tid is not None else "", note)
            for t, kind, tid, note in st.events]
    sheet(wb.create_sheet("Hodisalar"),
          ["Sana", "Vaqt", "Hodisa", "Odam ID", "Jinsi", "Izoh"], rows,
          [12, 10, 16, 10, 14, 45])

    # 3) Soatlik statistika
    hours = {}
    for t, kind, tid, _ in st.events:
        h = time.strftime("%Y-%m-%d %H:00", time.localtime(t))
        d = hours.setdefault(h, Counter())
        d[kind] += 1
        if tid is not None:
            d[(kind, st.gender(tid))] += 1
    rows = []
    for h in sorted(hours):
        d = hours[h]
        rows.append((h,
                     d["Yangi odam"], d[("Yangi odam", MALE)], d[("Yangi odam", FEMALE)],
                     d["Kirdi"], d[("Kirdi", MALE)], d[("Kirdi", FEMALE)],
                     d["Chiqdi"], d[("Chiqdi", MALE)], d[("Chiqdi", FEMALE)],
                     d["Zonaga kirdi"], d["Signal"]))
    sheet(wb.create_sheet("Soatlik"),
          ["Soat", "Yangi odam", "Erkak", "Ayol", "Kirdi", "Erkak", "Ayol",
           "Chiqdi", "Erkak", "Ayol", "Zonaga kirdi", "Signallar"], rows,
          [18] + [11] * 11)

    # 4) Tanilgan odamlar
    fmt = "%Y-%m-%d %H:%M:%S"
    rows = [(name, time.strftime(fmt, time.localtime(s[0])),
             time.strftime(fmt, time.localtime(s[1])), s[2])
            for name, s in sorted(st.face_stats.items())]
    sheet(wb.create_sheet("Tanilganlar"),
          ["Ism", "Birinchi ko'rilgan", "Oxirgi ko'rilgan", "Necha marta"], rows,
          [22, 20, 20, 12])

    os.makedirs(REPORT_DIR, exist_ok=True)
    path = os.path.join(REPORT_DIR, time.strftime("hisobot_%Y%m%d_%H%M%S.xlsx", st.started))
    wb.save(path)
    return path


def try_save_excel(st, quiet=False):
    try:
        path = save_excel(st)
        if not quiet:
            print("Excel hisobot saqlandi:", path)
    except PermissionError:
        print("Excel faylga yozib bo'lmadi: fayl Excelda ochiq turibdi. Uni yoping.")
    except ImportError:
        print("Excel uchun 'openpyxl' kerak: pip install openpyxl")
    except Exception as e:
        print("Excel hisobotda xato:", e)


def main():
    args = parse_args()
    print("Model yuklanmoqda (birinchi marta internetdan yuklab olinadi)...")
    model = YOLO(args.model)
    ge = load_gender(args.no_gender)
    fid = load_face(args.no_face)
    cap = open_camera(args.source)
    os.makedirs("screenshots", exist_ok=True)

    st = State(args.mode)
    st.fid = fid
    st.ge = ge
    cv2.namedWindow(WINDOW)
    cv2.setMouseCallback(WINDOW, on_mouse, st)

    print("Tayyor. Rejimlar: 1-5, yuz qo'shish: f, Excel: e, nollash: r, skrinshot: s, chiqish: q")
    prev = time.time()
    last_save = prev
    fps = 0.0

    while True:
        ok, frame = cap.read()
        if not ok:
            print("Kameradan kadr kelmadi, qayta urinilmoqda...")
            time.sleep(0.5)
            continue
        st.frame_size = (frame.shape[1], frame.shape[0])
        st.frame_idx += 1

        # track() har bir obyektga doimiy ID beradi - odamlarni sanash uchun kerak
        if st.mode == 5:  # yuz tanishga YOLO kerak emas - tezroq ishlaydi
            results, people = None, []
        else:
            results = model.track(frame, conf=args.conf, persist=True, verbose=False)[0]
            people = get_people(results)
        if st.mode != 1:
            update_genders(st, ge, frame, people)
            for tid, *_ in people:
                if tid is not None and tid not in st.seen_ids:
                    st.seen_ids.add(tid)
                    st.log("Yangi odam", tid)

        panel = []
        img = MODE_FUNCS[st.mode](frame, results, model, st, people, panel)

        now = time.time()
        fps = 0.9 * fps + 0.1 * (1.0 / max(now - prev, 1e-6))
        prev = now

        status = f"[{st.mode}] {MODES[st.mode]}   FPS: {fps:.1f}"
        if ge is None:
            status += "   (jins: o'chiq)"
        text(img, status, (10, 28), GREEN)
        y = 28
        for msg, color in panel:
            y += 30
            text(img, msg, (10, y), color)
        if now - last_save > AUTOSAVE_SEC:
            last_save = now
            try_save_excel(st, quiet=True)

        text(img, "1-5: rejim  f: yuz qo'shish  e: Excel  r: nollash  s: rasm  q: chiqish",
             (10, img.shape[0] - 12), GRAY, 0.45)

        cv2.imshow(WINDOW, img)
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        if ord("1") <= key <= ord("5"):
            st.mode = key - ord("0")
            print("Rejim:", MODES[st.mode])
        elif key == ord("f"):
            if fid is None:
                print("Yuz tanish o'chiq - model yuklanmagan.")
            else:
                print("\n>>> Kameraga qarab turgan odamning ismini yozing va Enter bosing")
                print(">>> (bekor qilish uchun shunchaki Enter):")
                name = input("Ism: ").strip()
                if name:
                    if fid.register(frame, name):
                        print(f"'{name}' bazaga qo'shildi. Aniqroq bo'lishi uchun "
                              f"turli burchakdan yana 2-3 marta f bosing.")
                    else:
                        print("Kadrda yuz topilmadi. Kameraga yaqinroq va to'g'ri qarab, qayta f bosing.")
        elif key == ord("e"):
            try_save_excel(st)
        elif key == ord("r"):
            try_save_excel(st, quiet=True)  # nollashdan oldin saqlab qo'yamiz
            st.reset()
            st.log("Nollandi", None, "Sanagichlar nolga qaytarildi")
            print("Sanagichlar nolga qaytarildi")
        elif key == ord("s"):
            path = os.path.join("screenshots", time.strftime("shot_%Y%m%d_%H%M%S.jpg"))
            cv2.imwrite(path, img)
            print("Saqlandi:", path)

    cap.release()
    cv2.destroyAllWindows()

    def fmt(ids):
        m, f, u = st.gender_counts(ids)
        return f"{len(ids)} (erkak {m}, ayol {f}, aniqlanmagan {u})"

    print("\n===== Yakuniy natija =====")
    print("Jami har xil odam:", fmt(st.seen_ids))
    print("Kirdi:            ", fmt(st.in_ids))
    print("Chiqdi:           ", fmt(st.out_ids))
    print("Zonaga kirdi:     ", fmt(st.zone_ids))
    print("Signallar:        ", st.alarm_count)
    print("Tanilganlar:      ", ", ".join(sorted(st.face_stats)) or "-")
    try_save_excel(st)


if __name__ == "__main__":
    main()
