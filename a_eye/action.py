"""
A-Eye v0.3 — Action Layer
==========================
A-Eye state map'ten koordinat alir, akilli tikla/yaz/scroll yapar.

3 Katmanli Karar:
  1. Hizli: zone koordinatindan direkt tikla (cogu durum)
  2. Dogrula: UI Automation ile tiklanabilir mi kontrol et
  3. Arastir: emin degilse screenshot + analiz (son care)

Kullanim:
  from a_eye_action import Agent
  agent = Agent()

  # Zone'a tikla
  agent.click("r7c10")

  # Text'e gore bul ve tikla
  agent.click_text("Send a message")

  # Zone'a text yaz
  agent.type_in("r7c10", "merhaba")

  # Scroll
  agent.scroll("r3c5", direction="down", amount=3)

  # Akilli tikla — text + UI Automation dogrulama
  agent.smart_click("Chat")
"""

import json
import time
import os
from pathlib import Path

import pyautogui

# Guvenlik — pyautogui fail-safe (kose tiklamasi durdurur)
pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.1  # Aksiyonlar arasi 100ms bekleme

# UI Automation — opsiyonel
try:
    import uiautomation as auto
    UIA_AVAILABLE = True
except ImportError:
    UIA_AVAILABLE = False

# ─── Config ───
GRID_ROWS = 8
GRID_COLS = 12
SCREEN_W = 1920
SCREEN_H = 1080
SESSION_DIR = Path("./a_eye_sessions")

CLICKABLE_TYPES = {"button_or_label", "text_content", "panel", "unknown"}
CLICKABLE_KEYWORDS = {"send", "chat", "submit", "ok", "cancel", "close",
                      "play", "pause", "next", "back", "search", "login",
                      "sign", "follow", "subscribe", "like", "share",
                      "menu", "settings", "more", "open", "new", "add"}


class ScreenState:
    """A-Eye state map'ini yukler ve sorgular"""

    def __init__(self, session_dir=None, monitor_offset=(0, 0)):
        self.zones = {}
        self.monitor_offset = monitor_offset  # multi-monitor icin
        self.zone_w = SCREEN_W // GRID_COLS
        self.zone_h = SCREEN_H // GRID_ROWS
        self.last_load_time = 0

        if session_dir:
            self.load_from_session(session_dir)

    def load_from_session(self, session_dir):
        """En son state map'i yukle"""
        sd = Path(session_dir)

        # summary.json — en temiz veri
        summary_path = sd / "summary.json"
        if summary_path.exists():
            with open(summary_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.zones = data.get("screen_map", {})
            self.last_load_time = time.time()
            return

        # state_map.jsonl — son satirdan oku
        log_path = sd / "state_map.jsonl"
        if log_path.exists():
            with open(log_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if lines:
                last = json.loads(lines[-1])
                self.zones = last.get("zones", {})
                self.last_load_time = time.time()

    def load_latest(self):
        """En son vision session'dan yukle"""
        sessions = sorted(SESSION_DIR.glob("vision_*"), reverse=True)
        if sessions:
            self.load_from_session(sessions[0])
            return str(sessions[0])
        return None

    def get_zone_center(self, zone_id):
        """Zone'un merkez koordinatini dondur (ekran piksel)"""
        # r3c5 -> row=3, col=5
        row = int(zone_id[1:zone_id.index("c")])
        col = int(zone_id[zone_id.index("c") + 1:])
        cx = col * self.zone_w + self.zone_w // 2 + self.monitor_offset[0]
        cy = row * self.zone_h + self.zone_h // 2 + self.monitor_offset[1]
        return cx, cy

    def get_zone_rect(self, zone_id):
        """Zone'un dikdortgenini dondur"""
        row = int(zone_id[1:zone_id.index("c")])
        col = int(zone_id[zone_id.index("c") + 1:])
        x1 = col * self.zone_w + self.monitor_offset[0]
        y1 = row * self.zone_h + self.monitor_offset[1]
        x2 = x1 + self.zone_w
        y2 = y1 + self.zone_h
        return x1, y1, x2, y2

    def find_zone_by_text(self, text, fuzzy=True):
        """Text iceren zone'u bul"""
        text_lower = text.lower()
        matches = []
        for zid, info in self.zones.items():
            zt = (info.get("text", "") if isinstance(info, dict)
                  else "").lower()
            if not zt:
                continue
            if text_lower in zt:
                matches.append((zid, info))
            elif fuzzy:
                # Kelime bazli eslesme
                words = text_lower.split()
                if all(w in zt for w in words):
                    matches.append((zid, info))
        return matches

    def is_likely_clickable(self, zone_id):
        """Zone tiklanabilir mi? Heuristik kontrol"""
        info = self.zones.get(zone_id, {})
        if not isinstance(info, dict):
            return False
        ztype = info.get("type", info.get("ui_type", ""))
        text = info.get("text", "").lower()

        # Tip kontrolu
        if ztype in CLICKABLE_TYPES:
            return True

        # Keyword kontrolu
        for kw in CLICKABLE_KEYWORDS:
            if kw in text:
                return True

        return False


class Agent:
    """A-Eye tabanli akilli agent — tikla, yaz, scroll"""

    def __init__(self, monitor=1, session_dir=None):
        """
        monitor: 1 = sol ekran, 2 = sag ekran
        session_dir: belirli bir session dizini (None = en son)
        """
        offset = (0, 0) if monitor == 1 else (1920, 0)
        self.state = ScreenState(monitor_offset=offset)
        self.monitor = monitor

        if session_dir:
            self.state.load_from_session(session_dir)
        else:
            loaded = self.state.load_latest()
            if loaded:
                print(f"[+] State loaded: {loaded}")

    def refresh(self, session_dir=None):
        """State map'i yenile"""
        if session_dir:
            self.state.load_from_session(session_dir)
        else:
            self.state.load_latest()

    # ─── PENCERE YONETIMI ───

    def find_window(self, name=None, class_name=None):
        """Pencereyi UIA ile bul — isim veya class ile"""
        if not UIA_AVAILABLE:
            return None
        try:
            if class_name:
                win = auto.WindowControl(searchDepth=1, ClassName=class_name)
            elif name:
                win = auto.WindowControl(searchDepth=1, SubName=name)
            else:
                return None
            if win.Exists(maxSearchSeconds=2):
                return win
        except Exception:
            pass
        return None

    def focus_window(self, name=None, class_name=None):
        """Pencereyi bul, one getir, focus ver"""
        win = self.find_window(name, class_name)
        if win:
            try:
                win.SetFocus()
                time.sleep(0.3)
                print(f"[focus] {win.Name[:40]}")
                return win
            except Exception:
                pass
        # Bulamazsa alt+tab dene
        print(f"[focus] Pencere bulunamadi, alt+tab deneniyor...")
        pyautogui.hotkey('alt', 'tab')
        time.sleep(0.5)
        return self.find_window(name, class_name)

    def maximize_window(self, name=None, class_name=None):
        """Pencereyi bul ve tam ekran yap"""
        win = self.focus_window(name, class_name)
        if win:
            rect = win.BoundingRectangle
            if rect.width() < 1900 or rect.height() < 1000:
                pyautogui.hotkey('win', 'up')
                time.sleep(0.5)
                print(f"[maximize] {win.Name[:40]}")
            return win
        return None

    def recover_window(self, name=None, class_name=None):
        """
        Pencere kayboldu — bul, ac, one getir, maximize et.
        Gorev cubugundan, alt+tab'dan, veya yeniden acarak kurtar.
        """
        # 1. UIA ile ara
        win = self.find_window(name, class_name)
        if win:
            win.SetFocus()
            time.sleep(0.3)
            self.maximize_window(name, class_name)
            print(f"[recover] Pencere bulundu: {win.Name[:40]}")
            return win

        # 2. Alt+tab ile dene
        print(f"[recover] UIA'da yok, alt+tab deneniyor...")
        pyautogui.hotkey('alt', 'tab')
        time.sleep(1)
        win = self.find_window(name, class_name)
        if win:
            self.maximize_window(name, class_name)
            return win

        # 3. Gorev cubugu tikla
        print(f"[recover] Alt+tab'da yok, gorev cubugu deneniyor...")
        pyautogui.click(960, 1060)  # taskbar ortasi
        time.sleep(1)

        return self.find_window(name, class_name)

    def safe_click(self, x, y, verify_window=None, verify_class=None):
        """
        Guvenli tikla — tikla, sonra pencerenin hala acik olup olmadigini kontrol et.
        Kapandiysa otomatik kurtar.
        """
        pyautogui.click(x, y)
        time.sleep(0.3)

        if verify_window or verify_class:
            win = self.find_window(verify_window, verify_class)
            if not win:
                print(f"[safe_click] UYARI: Pencere kayboldu! Kurtariliyor...")
                self.recover_window(verify_window, verify_class)
                return False
        return True

    # ─── HASSAS OCR TIKLAMA ───

    def _ocr_find_exact(self, text, region=None):
        """
        Ekranda text'in tam piksel koordinatini bul.
        Zone merkezine degil, text'in bbox merkezine tiklar.
        region: (x1,y1,x2,y2) — sadece bu bolgeyi tara (hizli)
        """
        try:
            import mss
            import cv2
            import numpy as np
            from PIL import Image
            from rapidocr_onnxruntime import RapidOCR

            ocr = RapidOCR()
            sct = mss.mss()

            if region:
                mon = {"left": region[0], "top": region[1],
                       "width": region[2] - region[0],
                       "height": region[3] - region[1]}
                offset_x, offset_y = region[0], region[1]
            else:
                mon = sct.monitors[self.monitor]
                offset_x = mon["left"]
                offset_y = mon["top"]

            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            frame = np.array(img)

            result, _ = ocr(frame)
            if not result:
                return None

            text_lower = text.lower()
            best = None
            best_conf = 0

            for bbox, ocr_text, conf in result:
                if conf < 0.4:
                    continue
                if text_lower in ocr_text.lower():
                    if conf > best_conf:
                        cx = int((bbox[0][0] + bbox[2][0]) / 2) + offset_x
                        cy = int((bbox[0][1] + bbox[2][1]) / 2) + offset_y
                        w = int(bbox[2][0] - bbox[0][0])
                        h = int(bbox[2][1] - bbox[0][1])
                        best = {"x": cx, "y": cy, "w": w, "h": h,
                                "text": ocr_text.strip(), "conf": conf}
                        best_conf = conf

            return best
        except Exception:
            return None

    # ─── KATMAN 1: Direkt koordinat tikla ───

    def click(self, zone_id, button="left"):
        """Zone'un merkezine tikla"""
        cx, cy = self.state.get_zone_center(zone_id)
        print(f"[click] {zone_id} -> ({cx}, {cy})")
        pyautogui.click(cx, cy, button=button)
        return cx, cy

    def click_at(self, x, y, button="left"):
        """Belirli koordinata tikla"""
        print(f"[click] ({x}, {y})")
        pyautogui.click(x, y, button=button)

    def double_click(self, zone_id):
        """Zone'a cift tikla"""
        cx, cy = self.state.get_zone_center(zone_id)
        print(f"[dblclick] {zone_id} -> ({cx}, {cy})")
        pyautogui.doubleClick(cx, cy)

    def right_click(self, zone_id):
        """Zone'a sag tikla"""
        return self.click(zone_id, button="right")

    # ─── HASSAS TEXT TIKLAMA ───

    def click_text(self, text, region=None, button="left"):
        """
        HASSAS tiklama — OCR ile text'in tam piksel koordinatini bul, oraya tikla.
        Zone merkezine degil, text'in uzerine tiklar.
        region: (x1,y1,x2,y2) — daraltilmis arama alani (daha hizli)
        """
        target = self._ocr_find_exact(text, region)
        if target:
            print(f"[click_text] '{text}' -> ({target['x']},{target['y']}) "
                  f"[{target['w']}x{target['h']}px] conf:{target['conf']:.2f}")
            pyautogui.click(target["x"], target["y"], button=button)
            return target["x"], target["y"]

        # Fallback — state map'ten zone merkezi
        matches = self.state.find_zone_by_text(text)
        if matches:
            zid, info = matches[0]
            print(f"[click_text] '{text}' -> {zid} (fallback zone merkezi)")
            return self.click(zid, button=button)

        print(f"[!] '{text}' bulunamadi")
        return None

    def right_click_text(self, text, region=None):
        """Text'e sag tikla — hassas"""
        return self.click_text(text, region, button="right")

    # ─── TUS BASMA ───

    def type_text(self, text, interval=0.02):
        """Aktif alana text yaz"""
        print(f"[type] '{text[:30]}...'")
        pyautogui.typewrite(text, interval=interval)

    def type_in(self, zone_id, text, interval=0.02):
        """Zone'a tikla sonra text yaz"""
        self.click(zone_id)
        time.sleep(0.2)
        pyautogui.typewrite(text, interval=interval)

    def hotkey(self, *keys):
        """Klavye kisayolu (ctrl+c, alt+tab vs)"""
        print(f"[hotkey] {'+'.join(keys)}")
        pyautogui.hotkey(*keys)

    def press(self, key, presses=1):
        """Tek tus bas"""
        print(f"[press] {key} x{presses}")
        pyautogui.press(key, presses=presses)

    # ─── SCROLL ───

    def scroll(self, zone_id=None, direction="down", amount=3):
        """Scroll — zone belirtilirse oraya git, yoksa yerinde scroll"""
        if zone_id:
            cx, cy = self.state.get_zone_center(zone_id)
            pyautogui.moveTo(cx, cy)
            time.sleep(0.1)

        clicks = amount if direction == "up" else -amount
        print(f"[scroll] {direction} x{amount}")
        pyautogui.scroll(clicks)

    # ─── KATMAN 2: UI Automation dogrulama ───

    def verify_clickable(self, zone_id):
        """UI Automation ile zone'un tiklanabilir olup olmadigini dogrula"""
        if not UIA_AVAILABLE:
            # Fallback — heuristik
            return self.state.is_likely_clickable(zone_id)

        cx, cy = self.state.get_zone_center(zone_id)
        try:
            ctrl = auto.ControlFromPoint(cx, cy)
            if ctrl:
                ctype = ctrl.ControlTypeName
                clickable_types = {"ButtonControl", "HyperlinkControl",
                                   "MenuItemControl", "TabItemControl",
                                   "EditControl", "CheckBoxControl",
                                   "RadioButtonControl", "ComboBoxControl"}
                is_clickable = ctype in clickable_types
                print(f"[verify] {zone_id} ({cx},{cy}): "
                      f"{ctype} = {'CLICKABLE' if is_clickable else 'not clickable'}")
                return is_clickable
        except Exception:
            pass

        return self.state.is_likely_clickable(zone_id)

    # ─── KATMAN 3: Akilli tikla ───

    def smart_click(self, target):
        """
        Akilli tiklama — duruma gore en iyi stratejiyi sec.
        target: zone_id ("r7c10") veya text ("Send a message")
        """
        # Zone ID mi text mi?
        if target.startswith("r") and "c" in target and target[1:].replace("c", "").isdigit():
            zone_id = target
        else:
            # Text aramasiyla zone bul
            matches = self.state.find_zone_by_text(target)
            if not matches:
                print(f"[smart_click] '{target}' bulunamadi")
                return None
            zone_id = matches[0][0]
            print(f"[smart_click] '{target}' -> {zone_id}")

        # Katman 1: Heuristik kontrol
        likely = self.state.is_likely_clickable(zone_id)

        # Katman 2: UI Automation dogrulama (varsa)
        if UIA_AVAILABLE:
            verified = self.verify_clickable(zone_id)
            if verified:
                return self.click(zone_id)
            elif likely:
                print(f"[smart_click] UIA diyor tiklanmaz ama heuristik diyor tiklanabilir — tikliyor")
                return self.click(zone_id)
            else:
                print(f"[smart_click] {zone_id} tiklanabilir gorunmuyor")
                return None
        else:
            # UIA yok — heuristik ile devam
            if likely:
                return self.click(zone_id)
            else:
                print(f"[smart_click] {zone_id} tiklanabilir gorunmuyor (heuristik)")
                return self.click(zone_id)  # yine de tikla, user istedi

    # ─── SCAN — Anlik ekran okuma ───

    def scan(self, duration=3, region=None):
        """
        Anlik A-Eye scan — ekrani oku, state map'i guncelle.
        Aksiyondan sonra ne degisti gormek icin kullan.
        """
        import subprocess, sys
        python = r"C:\Users\fb_os\AppData\Local\Programs\Python\Python312\python.exe"

        if region is None:
            if self.monitor == 1:
                region = "0,0,1920,1080"
            else:
                region = "1920,0,3840,1080"

        cmd = [python, "a_eye_vision.py",
               "--fps", "2", "--duration", str(duration),
               "--region", region, "--no-video"]
        subprocess.run(cmd, cwd=str(Path(__file__).parent),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        # En son session'i yukle
        loaded = self.state.load_latest()
        return loaded

    def do_and_see(self, action_func, *args, wait_before=0.5,
                   wait_after=1.0, scan_duration=3, **kwargs):
        """
        Aksiyon yap + scan at + sonucu gor. Tek akis.

        Ornek:
          result = agent.do_and_see(agent.hotkey, 'win', 'r')
          print(result)  # scan sonrasi ekran durumu

        Akis:
          1. wait_before saniye bekle
          2. Aksiyonu calistir
          3. wait_after saniye bekle (UI tepki versin)
          4. A-Eye scan (scan_duration saniye)
          5. Yeni state map'i yukle ve dondur
        """
        if wait_before > 0:
            time.sleep(wait_before)

        # Aksiyonu calistir
        action_func(*args, **kwargs)

        # UI'in tepki vermesini bekle
        time.sleep(wait_after)

        # Scan
        print(f"[scan] Ekran okunuyor ({scan_duration}s)...")
        self.scan(duration=scan_duration)
        print(f"[scan] Tamam. State guncellendi.")

        return self.state.zones

    def look(self, duration=3):
        """Sadece bak — aksiyon yok, scan at, ne goruyorsun dondur"""
        print(f"[look] Ekrana bakiliyor ({duration}s)...")
        self.scan(duration=duration)
        summary = self.screen_summary()
        print(summary)
        return summary

    # ─── SORGULAMA ───

    def where_is(self, text):
        """Ekranda 'text' nerede? Koordinat + zone dondur"""
        matches = self.state.find_zone_by_text(text)
        results = []
        for zid, info in matches:
            cx, cy = self.state.get_zone_center(zid)
            results.append({
                "zone": zid,
                "center": (cx, cy),
                "rect": self.state.get_zone_rect(zid),
                "text": info.get("text", "")[:80],
                "type": info.get("type", ""),
            })
        return results

    def what_is_at(self, zone_id):
        """Zone'da ne var?"""
        info = self.state.zones.get(zone_id, {})
        if not info:
            return None
        cx, cy = self.state.get_zone_center(zone_id)
        return {
            "zone": zone_id,
            "center": (cx, cy),
            "text": info.get("text", ""),
            "type": info.get("type", info.get("ui_type", "")),
        }

    def screen_summary(self):
        """Ekranin kisa ozeti — ne nerede"""
        lines = []
        for zid in sorted(self.state.zones.keys()):
            info = self.state.zones[zid]
            txt = info.get("text", "") if isinstance(info, dict) else ""
            if txt:
                lines.append(f"  {zid}: {txt[:60]}")
        return "\n".join(lines)


# ─── CLI test ───
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="A-Eye Action Layer")
    parser.add_argument("action", choices=["click", "click_text", "type",
                                           "where", "what", "summary",
                                           "smart_click", "scroll"],
                        help="Aksiyon tipi")
    parser.add_argument("target", nargs="?", default=None,
                        help="Zone ID veya text")
    parser.add_argument("--text", type=str, default=None,
                        help="Yazilacak text")
    parser.add_argument("--monitor", type=int, default=1,
                        help="Monitor (1=sol, 2=sag)")
    parser.add_argument("--session", type=str, default=None,
                        help="Session dizini")
    args = parser.parse_args()

    agent = Agent(monitor=args.monitor, session_dir=args.session)

    if args.action == "click":
        agent.click(args.target)
    elif args.action == "click_text":
        agent.click_text(args.target)
    elif args.action == "type":
        agent.type_in(args.target, args.text or "test")
    elif args.action == "where":
        results = agent.where_is(args.target)
        for r in results:
            print(f"  {r['zone']} ({r['center'][0]},{r['center'][1]}): "
                  f"[{r['type']}] \"{r['text']}\"")
    elif args.action == "what":
        info = agent.what_is_at(args.target)
        if info:
            print(f"  {info['zone']} ({info['center'][0]},{info['center'][1]}): "
                  f"[{info['type']}] \"{info['text']}\"")
    elif args.action == "summary":
        print(agent.screen_summary())
    elif args.action == "smart_click":
        agent.smart_click(args.target)
    elif args.action == "scroll":
        agent.scroll(args.target, direction="down")
