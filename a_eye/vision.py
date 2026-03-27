"""
A-Eye v0.2 — Vision Layer
=========================
Gorunmez overlay + ekran kayit + zone OCR + JSON state map

Ekrani surekli capture eder, her zone'da OCR calistirir,
neyin nerede oldugunu JSON'a yazar. AI foto cekmeden ekrani bilir.

Calisma mantigi:
  1. Ilk frame -> TUM zone'larda OCR (initial state map)
  2. Sonraki frame'ler -> diff hesapla -> SADECE degisen zone'larda OCR
  3. Her frame -> video'ya overlay cizgili yaz
  4. State map -> JSONL log'a yaz

Requirements:
    pip install mss Pillow psutil numpy opencv-python rapidocr-onnxruntime

Usage:
    python a_eye_vision.py                          # Default: 2 FPS, 60s
    python a_eye_vision.py --fps 2 --duration 300   # 5 dakika
    python a_eye_vision.py --no-ocr                 # OCR olmadan (sadece visual)
    python a_eye_vision.py --no-video               # Video kayit olmadan
"""

import argparse
import json
import os
import sys
import time
import threading
from datetime import datetime
from pathlib import Path

import cv2
import mss
import numpy as np
import psutil
from PIL import Image

# OCR — opsiyonel (thread sayisi sinirli)
import os as _os
_os.environ["ORT_GLOBAL_THREAD_POOL_SIZE"] = "4"  # OCR max 4 thread
try:
    from rapidocr_onnxruntime import RapidOCR
    OCR_ENGINE = RapidOCR()
    OCR_AVAILABLE = True
except ImportError:
    OCR_ENGINE = None
    OCR_AVAILABLE = False

# Windows UI Automation — native pencereler icin
try:
    import uiautomation as auto
    UIA_AVAILABLE = True
except ImportError:
    UIA_AVAILABLE = False

# ─── Config ───
GRID_ROWS = 8
GRID_COLS = 12
SESSION_DIR = Path("./a_eye_sessions")
CHANGE_THRESHOLD = 5
CHANGE_MIN_RATIO = 0.02
FULL_SCAN_INTERVAL = 30    # Her X frame'de full-frame OCR (2FPS'de ~15s)


class ZoneState:
    """Tek bir zone'nun bilinen durumu"""
    __slots__ = ["zone_id", "region", "text", "ui_type", "avg_color",
                 "brightness", "edge_density", "last_ocr_frame", "changed",
                 "source"]

    def __init__(self, zone_id, region):
        self.zone_id = zone_id
        self.region = region
        self.text = ""
        self.ui_type = "unknown"
        self.avg_color = [0, 0, 0]
        self.brightness = 0
        self.edge_density = 0.0
        self.last_ocr_frame = -999
        self.changed = True
        self.source = ""  # "ocr" veya "uia" — bilgi nereden geldi

    def to_dict(self):
        d = {
            "zone": self.zone_id,
            "region": self.region,
            "ui_type": self.ui_type,
            "brightness": self.brightness,
            "edge_pct": self.edge_density,
            "color": self.avg_color,
        }
        if self.text:
            d["text"] = self.text
        if self.source:
            d["src"] = self.source
        return d


class VisionEngine:
    """Ekrani capture eder, zone'lari analiz eder, state map gunceller"""

    def __init__(self, monitor, ocr_enabled=True):
        self.monitor = monitor
        self.ocr_enabled = ocr_enabled and OCR_AVAILABLE
        self.w = monitor["width"]
        self.h = monitor["height"]
        self.zone_h = self.h // GRID_ROWS
        self.zone_w = self.w // GRID_COLS
        self.prev_frame = None

        # State map — her zone'nun bilinen durumu
        self.zones = {}
        for r in range(GRID_ROWS):
            for c in range(GRID_COLS):
                zid = f"r{r}c{c}"
                region = {
                    "x1": c * self.zone_w, "y1": r * self.zone_h,
                    "x2": (c + 1) * self.zone_w, "y2": (r + 1) * self.zone_h,
                }
                self.zones[zid] = ZoneState(zid, region)

    # ── Capture ──
    def capture(self, sct):
        raw = sct.grab(self.monitor)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return np.array(img)

    # ── Diff — hangi zone'lar degisti ──
    def compute_diff(self, frame_np):
        changed_zones = set()
        if self.prev_frame is None:
            # Ilk frame, hepsi "degismis" say
            changed_zones = set(self.zones.keys())
        else:
            diff = np.abs(frame_np.astype(np.int16) - self.prev_frame.astype(np.int16))
            gray = diff.mean(axis=2) if diff.ndim == 3 else diff

            for r in range(GRID_ROWS):
                for c in range(GRID_COLS):
                    y1 = r * self.zone_h
                    y2 = (r + 1) * self.zone_h
                    x1 = c * self.zone_w
                    x2 = (c + 1) * self.zone_w
                    zone_diff = gray[y1:y2, x1:x2]
                    changed_px = np.sum(zone_diff > CHANGE_THRESHOLD)
                    ratio = changed_px / zone_diff.size if zone_diff.size else 0
                    if ratio > CHANGE_MIN_RATIO:
                        changed_zones.add(f"r{r}c{c}")

        self.prev_frame = frame_np
        return changed_zones

    # ── Zone analizi (visual features only — hizli) ──
    def analyze_zone_visual(self, frame_np, zone_state):
        r = zone_state.region
        crop = frame_np[r["y1"]:r["y2"], r["x1"]:r["x2"]]

        zone_state.avg_color = crop.mean(axis=(0, 1)).astype(int).tolist()
        zone_state.brightness = int(np.mean(zone_state.avg_color))

        gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 50, 150)
        zone_state.edge_density = round(np.sum(edges > 0) / edges.size * 100, 1)

        zone_state.ui_type = self._guess_type(zone_state)

    # ── AKILLI OCR ──
    # Ilk karsılasma: "tanimiyorum, her seyi oku" → full frame OCR
    # Sonra: "sadece degisenleri oku, geri kalanini biliyorum" → delta OCR
    # Text ihtimali olmayan zone'lari atla (background, video frame)

    def ocr_full_frame(self, frame_np, skip_zones=None):
        """Tum ekrani OCR — UIA zone'larini atla"""
        if not self.ocr_enabled:
            return
        skip = skip_zones or set()
        try:
            h, w = frame_np.shape[:2]
            small = cv2.resize(frame_np, (w // 2, h // 2),
                               interpolation=cv2.INTER_AREA)
            result, _ = OCR_ENGINE(small)
            if not result:
                return

            # Sadece OCR zone'larinin text'ini temizle (UIA'ya dokunma)
            for zid, zs in self.zones.items():
                if zid not in skip:
                    zs.text = ""

            self._map_ocr_results(result, skip)

        except Exception:
            pass

    def ocr_changed_only(self, frame_np, changed_zones):
        """Sadece degisen zone'larin oldugu bolgeyi OCR — akilli mod"""
        if not self.ocr_enabled or not changed_zones:
            return

        # Degisen zone'lardan text ihtimali olanlari filtrele
        ocr_candidates = []
        for zid in changed_zones:
            zs = self.zones[zid]
            # Text ihtimali dusuk olanlari atla:
            # - Edge density < 3 → duz arka plan, text yok
            # - Brightness < 10 → kapkaranlik, text yok
            if zs.edge_density < 3 and zs.brightness < 10:
                continue
            ocr_candidates.append(zid)

        if not ocr_candidates:
            return

        try:
            # Degisen zone'larin kapsadigi minimum dikdortgeni bul
            min_x, min_y = self.w, self.h
            max_x, max_y = 0, 0
            for zid in ocr_candidates:
                r = self.zones[zid].region
                min_x = min(min_x, r["x1"])
                min_y = min(min_y, r["y1"])
                max_x = max(max_x, r["x2"])
                max_y = max(max_y, r["y2"])

            # Bolgeyi crop et
            crop = frame_np[min_y:max_y, min_x:max_x]

            # Kucult (hız icin)
            ch, cw = crop.shape[:2]
            if cw > 400 or ch > 300:
                scale = min(400 / cw, 300 / ch, 0.5)
                crop = cv2.resize(crop, (int(cw * scale), int(ch * scale)),
                                  interpolation=cv2.INTER_AREA)
            else:
                scale = 1.0

            result, _ = OCR_ENGINE(crop)
            if not result:
                # OCR bos dondu → degisen zone'lardaki text temizle
                for zid in ocr_candidates:
                    self.zones[zid].text = ""
                    self.zones[zid].ui_type = self._guess_type(self.zones[zid])
                return

            # Sadece degisen zone'larin text'ini temizle (geri kalanina dokunma)
            for zid in ocr_candidates:
                self.zones[zid].text = ""

            # OCR sonuclarini zone'lara maple (crop offset'i hesaba kat)
            for bbox, text, conf in result:
                if conf < 0.5:
                    continue
                # Crop icindeki koordinatlari orijinale cevir
                cx = int((bbox[0][0] + bbox[2][0]) / 2 / scale) + min_x
                cy = int((bbox[0][1] + bbox[2][1]) / 2 / scale) + min_y

                col = min(cx // self.zone_w, GRID_COLS - 1)
                row = min(cy // self.zone_h, GRID_ROWS - 1)
                zid = f"r{row}c{col}"

                # Sadece degisen zone'lara yaz
                if zid not in ocr_candidates:
                    continue

                safe_text = text.encode("ascii", errors="replace").decode("ascii").strip()
                if safe_text:
                    if self.zones[zid].text:
                        self.zones[zid].text += " " + safe_text
                    else:
                        self.zones[zid].text = safe_text

            for zid in ocr_candidates:
                self.zones[zid].text = self.zones[zid].text[:200]
                self.zones[zid].ui_type = self._guess_type(self.zones[zid])

        except Exception:
            pass

    def _map_ocr_results(self, result, skip_zones=None):
        """OCR sonuclarini zone'lara maple — UIA zone'larini atla"""
        skip = skip_zones or set()
        for bbox, text, conf in result:
            if conf < 0.5:
                continue
            cx = int((bbox[0][0] + bbox[2][0]) / 2) * 2
            cy = int((bbox[0][1] + bbox[2][1]) / 2) * 2
            col = min(cx // self.zone_w, GRID_COLS - 1)
            row = min(cy // self.zone_h, GRID_ROWS - 1)
            zid = f"r{row}c{col}"

            if zid in skip:
                continue  # UIA zaten bu zone'u doldurdu

            safe_text = text.encode("ascii", errors="replace").decode("ascii").strip()
            if safe_text:
                zs = self.zones[zid]
                if zs.text:
                    zs.text += " " + safe_text
                else:
                    zs.text = safe_text
                zs.source = "ocr"

        for zid, zs in self.zones.items():
            if zid not in skip:
                zs.text = zs.text[:200]
                zs.ui_type = self._guess_type(zs)

    def _guess_type(self, zs):
        """Basit heuristik ile UI element tipi"""
        has_text = bool(zs.text.strip())
        ed = zs.edge_density
        br = zs.brightness
        std = 0  # placeholder

        if br < 15 and ed < 2:
            return "empty_dark"
        if br > 240 and ed < 2:
            return "empty_light"
        if ed < 3:
            return "background"
        if has_text and len(zs.text.strip()) < 15 and ed > 10:
            return "button_or_label"
        if has_text and len(zs.text.strip()) >= 15:
            return "text_content"
        if ed > 25 and not has_text:
            return "image_or_video"
        if 5 < ed < 25:
            return "panel"
        return "unknown"

    # ── WINDOWS UI AUTOMATION — native pencereler icin ──

    def scan_native_windows(self, monitor_left=0):
        """
        Windows UI Automation ile native pencereleri tara.
        Dialog, popup, menu gibi native elementleri yakalar.
        OCR'nin yakalayamadigi kucuk dialog'lari bulur.
        ~50ms surer, her frame'de calistirilabilir.
        """
        if not UIA_AVAILABLE:
            return []

        native_elements = []
        try:
            root = auto.GetRootControl()
            for win in root.GetChildren():
                try:
                    rect = win.BoundingRectangle
                    if not rect or rect.width() < 30 or rect.height() < 30:
                        continue

                    # Bu monitorde mi?
                    win_center_x = rect.left + rect.width() // 2
                    if win_center_x < monitor_left or win_center_x >= monitor_left + self.w:
                        continue

                    name = (win.Name or "").strip()
                    cls = win.ClassName or ""
                    ctype = win.ControlTypeName or ""

                    # Chrome/browser/buyuk uygulamalar → OCR halleder, atla
                    if cls in ("Chrome_WidgetWin_1", "MozillaWindowClass",
                               "SDL_app", "Progman", "Shell_TrayWnd",
                               "Shell_SecondaryTrayWnd"):
                        continue

                    # Bu native bir pencere/dialog — detay al
                    elem = {
                        "name": name[:100],
                        "class": cls,
                        "type": ctype,
                        "rect": {
                            "x": rect.left - monitor_left,
                            "y": rect.top,
                            "w": rect.width(),
                            "h": rect.height()
                        },
                        "children": []
                    }

                    # Child elementleri tara (butonlar, input'lar)
                    for ch in win.GetChildren():
                        try:
                            cr = ch.BoundingRectangle
                            if not cr or cr.width() < 5:
                                continue
                            ch_name = (ch.Name or "").strip()
                            ch_type = ch.ControlTypeName or ""
                            if ch_name or ch_type in ("ButtonControl", "EditControl",
                                                       "ComboBoxControl", "CheckBoxControl",
                                                       "TextControl"):
                                child = {
                                    "name": ch_name[:80],
                                    "type": ch_type,
                                    "x": cr.left - monitor_left,
                                    "y": cr.top,
                                    "w": cr.width(),
                                    "h": cr.height()
                                }
                                elem["children"].append(child)

                                # 2. seviye (dropdown icindeki input vs)
                                for ch2 in ch.GetChildren():
                                    try:
                                        cr2 = ch2.BoundingRectangle
                                        ch2_name = (ch2.Name or "").strip()
                                        ch2_type = ch2.ControlTypeName or ""
                                        if ch2_name or ch2_type in ("EditControl", "ButtonControl"):
                                            child2 = {
                                                "name": ch2_name[:60],
                                                "type": ch2_type,
                                                "x": cr2.left - monitor_left,
                                                "y": cr2.top
                                            }
                                            elem["children"].append(child2)
                                    except Exception:
                                        pass
                        except Exception:
                            pass

                    native_elements.append(elem)
                except Exception:
                    pass
        except Exception:
            pass

        return native_elements

    def apply_native_to_zones(self, native_elements):
        """
        Native element bilgilerini zone state'lerine yaz.
        UIA'dan gelen bilgi OCR'den daha guvenilir → ustune yazar.
        """
        for elem in native_elements:
            r = elem["rect"]

            # Ana pencere — hangi zone'lara dusuyor?
            for child in elem["children"]:
                cx = child.get("x", r["x"]) + child.get("w", 0) // 2
                cy = child.get("y", r["y"]) + child.get("h", 0) // 2
                col = min(max(cx // self.zone_w, 0), GRID_COLS - 1)
                row = min(max(cy // self.zone_h, 0), GRID_ROWS - 1)
                zid = f"r{row}c{col}"

                if child["name"]:
                    # UIA bilgisi OCR'den once gelir — source="uia"
                    zs = self.zones[zid]
                    uia_text = child["name"].encode("ascii", errors="replace").decode("ascii")
                    if zs.source != "uia":
                        zs.text = uia_text
                    else:
                        if uia_text not in zs.text:
                            zs.text += " " + uia_text
                    zs.text = zs.text[:200]
                    zs.source = "uia"

                    # Tip ata
                    ct = child["type"]
                    if ct == "ButtonControl":
                        zs.ui_type = "button"
                    elif ct == "EditControl":
                        zs.ui_type = "input"
                    elif ct == "ComboBoxControl":
                        zs.ui_type = "dropdown"
                    elif ct == "CheckBoxControl":
                        zs.ui_type = "checkbox"
                    elif ct == "TextControl":
                        zs.ui_type = "label"

            # Pencere basligini da kaydet
            if elem["name"]:
                wcx = r["x"] + r["w"] // 2
                wcy = r["y"] + 15  # baslik genelde ustte
                col = min(max(wcx // self.zone_w, 0), GRID_COLS - 1)
                row = min(max(wcy // self.zone_h, 0), GRID_ROWS - 1)
                zid = f"r{row}c{col}"
                zs = self.zones[zid]
                win_name = elem["name"].encode("ascii", errors="replace").decode("ascii")
                if zs.source != "uia":
                    zs.text = f"[{win_name}]"
                    zs.source = "uia"
                    zs.ui_type = "window_title"

    # ── Full frame analizi — Akilli Hybrid ──
    def process_frame(self, frame_np, frame_id, monitor_left=0):
        """
        AKILLI HYBRID:
        1. UI Automation → native dialog/popup/menu (hizli, guvenilir)
        2. Diff → hangi zone'lar degisti
        3. Visual → edge, color, brightness
        4. OCR → sadece web icerik + degisen zone'lar (async, agir)

        Native pencere varsa → UIA bilgisi kazanir, OCR o zone'lari atlar
        """
        changed = self.compute_diff(frame_np)

        # KATMAN 1: UI Automation — native pencereler (~50ms)
        native = self.scan_native_windows(monitor_left)
        if native:
            self.apply_native_to_zones(native)

        # Hangi zone'lar UIA ile dolduruldu? OCR bunlari atlayacak
        uia_zones = {zid for zid, zs in self.zones.items() if zs.source == "uia"}

        # KATMAN 2: Visual features — degisen zone'lar (hizli)
        for zid, zs in self.zones.items():
            zs.changed = zid in changed
            if zs.changed or frame_id == 0:
                self.analyze_zone_visual(frame_np, zs)

        # KATMAN 3: OCR — sadece UIA'nin kapsamadigi zone'lar (async)
        if frame_id == 0 or frame_id % FULL_SCAN_INTERVAL == 0:
            self._run_ocr_async(self.ocr_full_frame, frame_np.copy(),
                                uia_zones)
        elif changed and frame_id % 10 == 0:
            ocr_changed = changed - uia_zones  # UIA zone'larini cikar
            if ocr_changed:
                self._run_ocr_async(self.ocr_changed_only,
                                    frame_np.copy(), ocr_changed)

        return changed

    def _run_ocr_async(self, func, *args):
        """OCR'yi arka plan thread'inde calistir — ana donguyu bloklama"""
        if hasattr(self, '_ocr_thread') and self._ocr_thread.is_alive():
            return
        self._ocr_thread = threading.Thread(target=func, args=args, daemon=True)
        self._ocr_thread.start()

    # ── State map export ──
    def get_state_map(self, frame_id, ts, changed_zones):
        return {
            "frame_id": frame_id,
            "ts": round(ts, 3),
            "changed_count": len(changed_zones),
            "zones": {zid: zs.to_dict() for zid, zs in self.zones.items()
                      if zs.text or zs.ui_type not in ("background", "empty_dark", "empty_light")}
        }

    def get_summary(self):
        """Kisa ozet — AI'in hizlica okuyabilecegi format"""
        summary = {}
        for zid, zs in self.zones.items():
            if zs.ui_type in ("background", "empty_dark", "empty_light"):
                continue
            entry = {"type": zs.ui_type}
            if zs.text:
                entry["text"] = zs.text[:80]
            summary[zid] = entry
        return summary


class OverlayRenderer:
    """Frame uzerine grid + zone bilgisi cizer (sadece video icin)"""

    GRID_COLOR = (0, 255, 0)   # Yesil grid cizgileri
    TEXT_COLOR = (255, 255, 0)  # Sari text
    CHANGED_COLOR = (0, 0, 255)  # Kirmizi — degisen zone

    @staticmethod
    def draw(frame_bgr, engine, changed_zones):
        overlay = frame_bgr.copy()
        h, w = overlay.shape[:2]
        zh = h // GRID_ROWS
        zw = w // GRID_COLS

        # Grid cizgileri
        for r in range(1, GRID_ROWS):
            cv2.line(overlay, (0, r * zh), (w, r * zh),
                     OverlayRenderer.GRID_COLOR, 1)
        for c in range(1, GRID_COLS):
            cv2.line(overlay, (c * zw, 0), (c * zw, h),
                     OverlayRenderer.GRID_COLOR, 1)

        # Zone etiketleri
        for r in range(GRID_ROWS):
            for c in range(GRID_COLS):
                zid = f"r{r}c{c}"
                x = c * zw + 4
                y = r * zh + 14
                zs = engine.zones[zid]

                # Degisen zone'lari isaretla
                if zid in changed_zones:
                    cv2.rectangle(overlay,
                                  (c * zw, r * zh),
                                  ((c + 1) * zw, (r + 1) * zh),
                                  OverlayRenderer.CHANGED_COLOR, 2)

                # Zone id + type
                label = f"{zid}"
                cv2.putText(overlay, label, (x, y),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.35,
                            OverlayRenderer.GRID_COLOR, 1)

                # Text varsa kucuk goster
                if zs.text:
                    short = zs.text[:18]
                    cv2.putText(overlay, short, (x, y + 14),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.3,
                                OverlayRenderer.TEXT_COLOR, 1)

        # Overlay'i %30 opacity ile karistir (gorunmez efekt)
        return cv2.addWeighted(overlay, 0.3, frame_bgr, 0.7, 0)


class VisionDaemon:
    """Ana daemon — capture + analiz + video + JSON log"""

    def __init__(self, fps=2, duration=60, region=None,
                 ocr=True, record_video=True):
        self.fps = fps
        self.duration = duration
        self.interval = 1.0 / fps

        # Session
        self.session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.session_dir = SESSION_DIR / f"vision_{self.session_id}"
        self.session_dir.mkdir(parents=True, exist_ok=True)

        # Screen
        self.sct = mss.mss()
        if region:
            self.monitor = {
                "left": region[0], "top": region[1],
                "width": region[2] - region[0],
                "height": region[3] - region[1],
            }
        else:
            self.monitor = self.sct.monitors[1]

        # Engine
        self.engine = VisionEngine(self.monitor, ocr_enabled=ocr)

        # JSON log
        self.log_path = self.session_dir / "state_map.jsonl"
        self.summary_path = self.session_dir / "summary.json"
        self.log_file = open(self.log_path, "a", encoding="utf-8")

        # Video — H264 codec (XVID'den ~%50 daha kucuk)
        self.video_writer = None
        self.video_path_str = ""
        if record_video:
            # H264 dene, olmazsa XVID'e fallback
            for codec, ext in [("avc1", "mp4"), ("H264", "mp4"), ("XVID", "avi")]:
                vpath = str(self.session_dir / f"recording.{ext}")
                fourcc = cv2.VideoWriter_fourcc(*codec)
                writer = cv2.VideoWriter(
                    vpath, fourcc, fps,
                    (self.monitor["width"], self.monitor["height"]),
                )
                if writer.isOpened():
                    self.video_writer = writer
                    self.video_path_str = vpath
                    break
                writer.release()

    def run(self):
        w, h = self.monitor["width"], self.monitor["height"]
        proc = psutil.Process(os.getpid())
        cpu_count = psutil.cpu_count()
        sys_mem_total = psutil.virtual_memory().total / (1024**3)

        print(f"\n{'='*60}")
        print(f"  A-Eye Vision v0.2 — Benchmark Mode")
        print(f"  Session    : {self.session_id}")
        print(f"  Screen     : {w}x{h}")
        print(f"  Grid       : {GRID_ROWS}x{GRID_COLS} ({GRID_ROWS*GRID_COLS} zones)")
        print(f"  FPS        : {self.fps}")
        print(f"  Duration   : {self.duration}s ({self.duration/60:.0f} min)")
        print(f"  OCR        : {'ON' if self.engine.ocr_enabled else 'OFF'}")
        print(f"  Video      : {'ON' if self.video_writer else 'OFF'}")
        print(f"  System     : {cpu_count} cores, {sys_mem_total:.1f} GB RAM")
        print(f"  Dir        : {self.session_dir}")
        print(f"{'='*60}\n")
        print("[*] Capturing... Ctrl+C to stop.\n")

        # Resource tracking
        resource_snapshots = []
        frame_times = []
        capture_times = []
        analyze_times = []
        video_times = []
        ocr_frame_count = 0

        start = time.time()
        frame_id = 0
        log_interval = max(1, self.fps * 2)
        resource_interval = 10  # Her 10 saniyede resource snapshot
        last_resource_time = start
        proc.cpu_percent(interval=None)  # baseline

        # Disk I/O baseline
        try:
            io_base = proc.io_counters()
            disk_r_base = io_base.read_bytes
            disk_w_base = io_base.write_bytes
        except Exception:
            disk_r_base = disk_w_base = 0

        try:
            while (time.time() - start) < self.duration:
                t0 = time.time()

                # 1. Capture
                tc = time.time()
                frame_rgb = self.engine.capture(self.sct)
                capture_ms = (time.time() - tc) * 1000
                capture_times.append(capture_ms)

                # 2. Analyze
                ta = time.time()
                changed = self.engine.process_frame(
                    frame_rgb, frame_id,
                    monitor_left=self.monitor.get("left", 0))
                analyze_ms = (time.time() - ta) * 1000
                analyze_times.append(analyze_ms)

                # 3. Video
                tv = time.time()
                if self.video_writer:
                    frame_bgr = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
                    rendered = OverlayRenderer.draw(frame_bgr, self.engine,
                                                    changed)
                    self.video_writer.write(rendered)
                video_ms = (time.time() - tv) * 1000
                video_times.append(video_ms)

                # 4. JSON log
                if frame_id % log_interval == 0:
                    state = self.engine.get_state_map(
                        frame_id, time.time(), changed)
                    self.log_file.write(
                        json.dumps(state, ensure_ascii=False) + "\n")
                    self.log_file.flush()

                frame_id += 1
                frame_time = time.time() - t0
                frame_times.append(frame_time)

                # Resource snapshot — her 10 saniye
                now = time.time()
                if now - last_resource_time >= resource_interval:
                    mem = proc.memory_info()
                    cpu = proc.cpu_percent(interval=None)
                    sys_ram = psutil.virtual_memory().percent
                    try:
                        io = proc.io_counters()
                        dr = (io.read_bytes - disk_r_base) / (1024**2)
                        dw = (io.write_bytes - disk_w_base) / (1024**2)
                    except Exception:
                        dr = dw = 0

                    elapsed = now - start
                    snap = {
                        "ts": round(now, 1),
                        "elapsed_s": round(elapsed, 0),
                        "time": datetime.now().strftime("%H:%M:%S"),
                        "cpu_pct": round(cpu, 1),
                        "ram_mb": round(mem.rss / (1024**2), 1),
                        "ram_vms_mb": round(mem.vms / (1024**2), 1),
                        "threads": proc.num_threads(),
                        "disk_read_mb": round(dr, 2),
                        "disk_write_mb": round(dw, 2),
                        "sys_ram_pct": round(sys_ram, 1),
                        "frames": frame_id,
                        "actual_fps": round(frame_id / elapsed, 1),
                    }
                    resource_snapshots.append(snap)
                    last_resource_time = now

                    log_kb = self.log_path.stat().st_size / 1024 if self.log_path.exists() else 0
                    ocr_zones = len([z for z in self.engine.zones.values() if z.text])
                    sys.stdout.write(
                        f"\r  [{elapsed:5.0f}s/{self.duration}s] "
                        f"FPS:{snap['actual_fps']:.1f} | "
                        f"F:{frame_id} | "
                        f"CPU:{cpu:.0f}% | "
                        f"RAM:{snap['ram_mb']:.0f}MB | "
                        f"DiskW:{dw:.1f}MB | "
                        f"Log:{log_kb:.0f}KB | "
                        f"OCR:{ocr_zones}"
                    )
                    sys.stdout.flush()

                # Sleep
                elapsed_frame = time.time() - t0
                sleep = self.interval - elapsed_frame
                if sleep > 0:
                    time.sleep(sleep)

        except KeyboardInterrupt:
            print("\n\n[!] Interrupted.")

        # Cleanup
        self.log_file.close()
        if self.video_writer:
            self.video_writer.release()

        total = time.time() - start
        actual_fps = frame_id / total if total > 0 else 0

        # Dosya boyutlari
        log_size = self.log_path.stat().st_size if self.log_path.exists() else 0
        video_path = Path(self.video_path_str) if self.video_path_str else self.session_dir / "recording.avi"
        video_size = video_path.stat().st_size if video_path.exists() else 0
        total_storage = log_size + video_size

        # Frame time stats
        ft = frame_times
        ct = capture_times
        at = analyze_times
        vt = video_times

        def pct(arr, p):
            if not arr:
                return 0
            return sorted(arr)[int(len(arr) * p / 100)]

        # Resource stats
        cpus = [s["cpu_pct"] for s in resource_snapshots] if resource_snapshots else [0]
        rams = [s["ram_mb"] for s in resource_snapshots] if resource_snapshots else [0]

        # Final summary JSON
        summary = {
            "session_id": self.session_id,
            "duration_s": round(total, 1),
            "total_frames": frame_id,
            "actual_fps": round(actual_fps, 1),
            "config": {
                "target_fps": self.fps,
                "resolution": f"{w}x{h}",
                "grid": f"{GRID_ROWS}x{GRID_COLS}",
                "ocr": self.engine.ocr_enabled,
                "video": self.video_writer is not None,
            },
            "performance": {
                "frame_time_ms": {
                    "avg": round(sum(ft)/len(ft)*1000, 1) if ft else 0,
                    "min": round(min(ft)*1000, 1) if ft else 0,
                    "max": round(max(ft)*1000, 1) if ft else 0,
                    "p50": round(pct(ft, 50)*1000, 1),
                    "p95": round(pct(ft, 95)*1000, 1),
                    "p99": round(pct(ft, 99)*1000, 1),
                },
                "capture_ms": {
                    "avg": round(sum(ct)/len(ct), 1) if ct else 0,
                    "max": round(max(ct), 1) if ct else 0,
                },
                "analyze_ms": {
                    "avg": round(sum(at)/len(at), 1) if at else 0,
                    "max": round(max(at), 1) if at else 0,
                },
                "video_write_ms": {
                    "avg": round(sum(vt)/len(vt), 1) if vt else 0,
                    "max": round(max(vt), 1) if vt else 0,
                },
            },
            "resources": {
                "cpu_avg_pct": round(sum(cpus)/len(cpus), 1),
                "cpu_max_pct": round(max(cpus), 1),
                "cpu_min_pct": round(min(cpus), 1),
                "ram_avg_mb": round(sum(rams)/len(rams), 1),
                "ram_max_mb": round(max(rams), 1),
                "ram_min_mb": round(min(rams), 1),
                "ram_growth_mb": round(rams[-1] - rams[0], 1) if len(rams) > 1 else 0,
                "snapshots": resource_snapshots,
            },
            "storage": {
                "log_bytes": log_size,
                "log_mb": round(log_size / (1024**2), 2),
                "video_bytes": video_size,
                "video_mb": round(video_size / (1024**2), 1),
                "total_mb": round(total_storage / (1024**2), 1),
                "per_frame_bytes": round(log_size / frame_id, 0) if frame_id else 0,
                "est_1hr_log_mb": round(log_size / total * 3600 / (1024**2), 1) if total else 0,
                "est_1hr_video_mb": round(video_size / total * 3600 / (1024**2), 0) if total else 0,
                "est_1hr_total_mb": round(total_storage / total * 3600 / (1024**2), 0) if total else 0,
            },
            "screen_map": self.engine.get_summary(),
        }

        bench_path = self.session_dir / "benchmark.json"
        with open(bench_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, ensure_ascii=False)
        with open(self.summary_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, ensure_ascii=False)

        # ─── RAPOR CIKTISI ───
        p = summary["performance"]
        r = summary["resources"]
        s = summary["storage"]
        ftm = p["frame_time_ms"]

        print(f"""

{'='*60}
  A-EYE VISION v0.2 — BENCHMARK RAPORU
{'='*60}

  GENEL
  Session          : {self.session_id}
  Sure             : {total:.0f}s ({total/60:.1f} dakika)
  Toplam frame     : {frame_id}
  Gercek FPS       : {actual_fps:.1f} (hedef: {self.fps})
  Cozunurluk       : {w}x{h}
  OCR              : {'ACIK' if self.engine.ocr_enabled else 'KAPALI'}
  Video            : {'ACIK' if self.video_writer is not None else 'KAPALI'}

  --- PERFORMANS (Frame Timing) ---
  Frame time avg   : {ftm['avg']:.0f}ms
  Frame time p50   : {ftm['p50']:.0f}ms
  Frame time p95   : {ftm['p95']:.0f}ms
  Frame time p99   : {ftm['p99']:.0f}ms
  Frame time max   : {ftm['max']:.0f}ms
  Capture avg      : {p['capture_ms']['avg']:.0f}ms
  Analyze avg      : {p['analyze_ms']['avg']:.0f}ms
  Video write avg  : {p['video_write_ms']['avg']:.0f}ms

  --- KAYNAK TUKETIMI ---
  CPU ortalama     : {r['cpu_avg_pct']:.1f}%
  CPU maksimum     : {r['cpu_max_pct']:.1f}%
  CPU minimum      : {r['cpu_min_pct']:.1f}%
  RAM ortalama     : {r['ram_avg_mb']:.0f} MB
  RAM maksimum     : {r['ram_max_mb']:.0f} MB
  RAM minimum      : {r['ram_min_mb']:.0f} MB
  RAM artis        : {r['ram_growth_mb']:+.1f} MB {'(SIZINTI RISKI!)' if r['ram_growth_mb'] > 50 else '(stabil)'}

  --- DEPOLAMA ---
  JSON log         : {s['log_mb']:.2f} MB
  Video kayit      : {s['video_mb']:.1f} MB
  TOPLAM           : {s['total_mb']:.1f} MB
  Frame basina     : {s['per_frame_bytes']:.0f} byte
  Tahmini 1 saat   : ~{s['est_1hr_total_mb']:.0f} MB
    JSON           : ~{s['est_1hr_log_mb']:.1f} MB
    Video          : ~{s['est_1hr_video_mb']:.0f} MB

  --- ZAMAN DAMGALI KAYNAK GRAFIGI ---""")

        # ASCII grafikler
        bar_w = 35
        for snap in resource_snapshots:
            cpu_bar = int(snap["cpu_pct"] / 100 * bar_w)
            bar = "#" * cpu_bar + "." * (bar_w - cpu_bar)
            print(f"  {snap['time']} {snap['elapsed_s']:>4.0f}s "
                  f"[{bar}] CPU:{snap['cpu_pct']:5.1f}%  "
                  f"RAM:{snap['ram_mb']:.0f}MB  "
                  f"FPS:{snap['actual_fps']:.1f}  "
                  f"DiskW:{snap['disk_write_mb']:.1f}MB")

        print(f"""
  --- 1 SAATLIK PROJEKSIYON ---
  CPU              : ~{r['cpu_avg_pct']:.0f}% ortalama
  RAM              : ~{r['ram_max_mb']:.0f} MB {'(buyuyebilir!)' if r['ram_growth_mb'] > 50 else '(sabit)'}
  Disk yazimi      : ~{s['est_1hr_total_mb']:.0f} MB
    JSON log       : ~{s['est_1hr_log_mb']:.1f} MB/saat
    Video          : ~{s['est_1hr_video_mb']:.0f} MB/saat
{'='*60}
""")

        # Dosya konumlari
        print(f"  [+] Benchmark : {bench_path}")
        print(f"  [+] State log : {self.log_path}")
        if video_path.exists():
            print(f"  [+] Video     : {video_path}")
        print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="A-Eye Vision v0.2")
    parser.add_argument("--fps", type=int, default=2,
                        help="Target FPS (default: 2)")
    parser.add_argument("--duration", type=int, default=60,
                        help="Duration in seconds (default: 60)")
    parser.add_argument("--region", type=str, default=None,
                        help="Screen region: x1,y1,x2,y2")
    parser.add_argument("--no-ocr", action="store_true",
                        help="Disable OCR (visual features only)")
    parser.add_argument("--no-video", action="store_true",
                        help="Disable video recording")
    args = parser.parse_args()

    region = None
    if args.region:
        try:
            region = list(map(int, args.region.split(",")))
            assert len(region) == 4
        except (ValueError, AssertionError):
            print("[!] Invalid region. Use: x1,y1,x2,y2")
            sys.exit(1)

    if not OCR_AVAILABLE and not args.no_ocr:
        print("[!] rapidocr-onnxruntime not found. Running without OCR.")
        print("    pip install rapidocr-onnxruntime")

    daemon = VisionDaemon(
        fps=args.fps,
        duration=args.duration,
        region=region,
        ocr=not args.no_ocr,
        record_video=not args.no_video,
    )
    daemon.run()
