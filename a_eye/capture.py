"""
A-Eye v0.1 - Screen Awareness Layer for AI Agents
===================================================
PoC - Resource & Performance Benchmarking

Requirements:
    pip install mss Pillow psutil numpy

Usage:
    python a_eye_poc.py                  # Default: 2 FPS, 60s
    python a_eye_poc.py --fps 5 --duration 120
    python a_eye_poc.py --fps 1 --duration 30 --region 0,0,800,600
"""

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import mss
    import numpy as np
    from PIL import Image
    import psutil
except ImportError as e:
    print(f"[!] Missing dependency: {e}")
    print("    pip install mss Pillow psutil numpy")
    sys.exit(1)

SESSION_DIR = Path("./a_eye_sessions")
GRID_ROWS = 8
GRID_COLS = 12
CHANGE_THRESHOLD = 5
CHANGE_MIN_RATIO = 0.02

class Session:
    def __init__(self):
        self.id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.dir = SESSION_DIR / f"session_{self.id}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "frames.jsonl"
        self.stats_path = self.dir / "benchmark.json"
        self.thumb_dir = self.dir / "thumbs"
        self.thumb_dir.mkdir(exist_ok=True)
        self.log_file = open(self.log_path, "a", encoding="utf-8")
        self.frame_count = 0
        self.start_time = time.time()

    def write_frame(self, frame_data: dict):
        self.log_file.write(json.dumps(frame_data, ensure_ascii=False) + "\n")
        self.log_file.flush()
        self.frame_count += 1

    def save_thumbnail(self, img, frame_id: int):
        thumb = img.resize((320, 180), Image.LANCZOS)
        thumb.save(self.thumb_dir / f"frame_{frame_id:06d}.jpg", quality=40)

    def close(self):
        self.log_file.close()

    def log_size_bytes(self):
        return self.log_path.stat().st_size if self.log_path.exists() else 0

    def thumb_size_bytes(self):
        total = 0
        for f in self.thumb_dir.iterdir():
            total += f.stat().st_size
        return total

class FrameDiffer:
    def __init__(self, rows=GRID_ROWS, cols=GRID_COLS):
        self.rows = rows
        self.cols = cols
        self.prev_frame = None

    def compute_diff(self, current_np):
        if self.prev_frame is None:
            self.prev_frame = current_np
            return {"is_first_frame": True, "changed_zones": [], "total_change_pct": 100.0}

        h, w = current_np.shape[:2]
        zone_h = h // self.rows
        zone_w = w // self.cols

        diff = np.abs(current_np.astype(np.int16) - self.prev_frame.astype(np.int16))
        diff_gray = diff.mean(axis=2) if diff.ndim == 3 else diff

        changed_zones = []
        total_changed_pixels = 0
        total_pixels = h * w

        for r in range(self.rows):
            for c in range(self.cols):
                y1, y2 = r * zone_h, (r + 1) * zone_h
                x1, x2 = c * zone_w, (c + 1) * zone_w
                zone_diff = diff_gray[y1:y2, x1:x2]

                changed_pixels = np.sum(zone_diff > CHANGE_THRESHOLD)
                zone_total = zone_diff.size
                change_ratio = changed_pixels / zone_total if zone_total > 0 else 0

                if change_ratio > CHANGE_MIN_RATIO:
                    changed_zones.append({
                        "zone": f"r{r}c{c}",
                        "region": {"x1": int(x1), "y1": int(y1), "x2": int(x2), "y2": int(y2)},
                        "change_pct": round(change_ratio * 100, 1),
                        "avg_intensity": round(float(zone_diff.mean()), 1)
                    })
                    total_changed_pixels += changed_pixels

        self.prev_frame = current_np
        total_change_pct = round((total_changed_pixels / total_pixels) * 100, 2)

        return {
            "is_first_frame": False,
            "changed_zones": changed_zones,
            "changed_zone_count": len(changed_zones),
            "total_zones": self.rows * self.cols,
            "total_change_pct": total_change_pct
        }

class ScreenCapturer:
    def __init__(self, region=None):
        self.sct = mss.mss()
        if region:
            self.monitor = {"left": region[0], "top": region[1],
                            "width": region[2] - region[0], "height": region[3] - region[1]}
        else:
            self.monitor = self.sct.monitors[1]

    def capture(self):
        sct_img = self.sct.grab(self.monitor)
        img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
        arr = np.array(img)
        return img, arr

    @property
    def resolution(self):
        return f"{self.monitor['width']}x{self.monitor['height']}"

class ResourceMonitor:
    def __init__(self):
        self.process = psutil.Process(os.getpid())
        self.snapshots = []

    def snapshot(self):
        mem = self.process.memory_info()
        cpu = self.process.cpu_percent(interval=None)
        snap = {
            "ts": time.time(),
            "cpu_pct": cpu,
            "ram_mb": round(mem.rss / (1024 * 1024), 1),
            "ram_vms_mb": round(mem.vms / (1024 * 1024), 1),
        }
        self.snapshots.append(snap)
        return snap

    def summary(self):
        if not self.snapshots:
            return {}
        cpus = [s["cpu_pct"] for s in self.snapshots]
        rams = [s["ram_mb"] for s in self.snapshots]
        return {
            "cpu_avg_pct": round(sum(cpus) / len(cpus), 1),
            "cpu_max_pct": round(max(cpus), 1),
            "ram_avg_mb": round(sum(rams) / len(rams), 1),
            "ram_max_mb": round(max(rams), 1),
            "samples": len(self.snapshots)
        }

def run_benchmark(fps, duration, region=None, save_thumbs=False):
    interval = 1.0 / fps
    session = Session()
    capturer = ScreenCapturer(region)
    differ = FrameDiffer()
    monitor = ResourceMonitor()

    print(f"\n{'='*50}")
    print(f"  A-Eye v0.1 - Benchmark")
    print(f"  Session   : {session.id}")
    print(f"  Resolution: {capturer.resolution}")
    print(f"  Target FPS: {fps}")
    print(f"  Duration  : {duration}s")
    print(f"  Grid      : {GRID_ROWS}x{GRID_COLS} ({GRID_ROWS*GRID_COLS} zones)")
    print(f"{'='*50}\n")
    print("[*] Starting capture... Press Ctrl+C to stop early.\n")

    frame_times = []
    skipped_frames = 0
    prev_status_time = time.time()
    monitor.process.cpu_percent(interval=None)
    time.sleep(0.1)

    try:
        start = time.time()
        frame_id = 0

        while (time.time() - start) < duration:
            loop_start = time.time()

            t0 = time.time()
            img, arr = capturer.capture()
            capture_ms = (time.time() - t0) * 1000

            t0 = time.time()
            diff_result = differ.compute_diff(arr)
            diff_ms = (time.time() - t0) * 1000

            if not diff_result["is_first_frame"] and diff_result["total_change_pct"] < 0.1:
                skipped_frames += 1
            else:
                frame_data = {
                    "ts": round(time.time(), 3),
                    "frame_id": frame_id,
                    "capture_ms": round(capture_ms, 1),
                    "diff_ms": round(diff_ms, 1),
                    "total_ms": round(capture_ms + diff_ms, 1),
                    "diff": {
                        "changed_zones": diff_result.get("changed_zone_count", 0),
                        "total_change_pct": diff_result["total_change_pct"],
                        "zones": diff_result["changed_zones"][:10]
                    }
                }
                session.write_frame(frame_data)
                if save_thumbs and diff_result["total_change_pct"] > 15:
                    session.save_thumbnail(img, frame_id)

            frame_id += 1
            frame_time = time.time() - loop_start
            frame_times.append(frame_time)

            if time.time() - prev_status_time >= 2:
                snap = monitor.snapshot()
                log_kb = session.log_size_bytes() / 1024
                actual_fps = len(frame_times) / (time.time() - start)
                elapsed = time.time() - start
                sys.stdout.write(
                    f"\r  [{elapsed:5.1f}s/{duration}s] "
                    f"FPS: {actual_fps:.1f}/{fps} | "
                    f"Frames: {frame_id} (skipped: {skipped_frames}) | "
                    f"CPU: {snap['cpu_pct']:.0f}% | "
                    f"RAM: {snap['ram_mb']:.0f}MB | "
                    f"Log: {log_kb:.0f}KB"
                )
                sys.stdout.flush()
                prev_status_time = time.time()

            elapsed_this_frame = time.time() - loop_start
            sleep_time = interval - elapsed_this_frame
            if sleep_time > 0:
                time.sleep(sleep_time)

    except KeyboardInterrupt:
        print("\n\n[!] Interrupted by user.")

    session.close()
    total_time = time.time() - start
    actual_fps = frame_id / total_time if total_time > 0 else 0
    log_size = session.log_size_bytes()
    thumb_size = session.thumb_size_bytes()

    ft = frame_times
    benchmark = {
        "session_id": session.id,
        "config": {"target_fps": fps, "duration_requested": duration, "resolution": capturer.resolution, "grid": f"{GRID_ROWS}x{GRID_COLS}", "region": region},
        "results": {
            "actual_duration_s": round(total_time, 1),
            "total_frames": frame_id,
            "skipped_no_change": skipped_frames,
            "logged_frames": session.frame_count,
            "actual_fps": round(actual_fps, 1),
            "frame_time_ms": {
                "avg": round(sum(ft) / len(ft) * 1000, 1) if ft else 0,
                "min": round(min(ft) * 1000, 1) if ft else 0,
                "max": round(max(ft) * 1000, 1) if ft else 0,
                "p95": round(sorted(ft)[int(len(ft) * 0.95)] * 1000, 1) if ft else 0,
            },
            "resources": monitor.summary(),
            "storage": {
                "log_bytes": log_size,
                "log_kb": round(log_size / 1024, 1),
                "log_mb": round(log_size / (1024 * 1024), 2),
                "thumb_bytes": thumb_size,
                "thumb_kb": round(thumb_size / 1024, 1),
                "bytes_per_frame": round(log_size / session.frame_count, 1) if session.frame_count else 0,
                "estimated_1min_mb": round((log_size / total_time * 60) / (1024 * 1024), 2) if total_time else 0,
                "estimated_1hr_mb": round((log_size / total_time * 3600) / (1024 * 1024), 1) if total_time else 0,
            }
        }
    }

    with open(session.stats_path, "w", encoding="utf-8") as f:
        json.dump(benchmark, f, indent=2, ensure_ascii=False)

    r = benchmark["results"]
    s = r["storage"]
    res = r["resources"]
    fts = r["frame_time_ms"]

    print(f"""

{'='*55}
  A-Eye Benchmark Report
{'='*55}

  PERFORMANCE
  Duration     : {r['actual_duration_s']}s
  Total Frames : {r['total_frames']}
  Logged       : {r['logged_frames']} (skipped {r['skipped_no_change']} unchanged)
  Actual FPS   : {r['actual_fps']}
  Frame Time   : avg {fts['avg']:.0f}ms | p95 {fts['p95']:.0f}ms | max {fts['max']:.0f}ms

  RESOURCES
  CPU avg      : {res.get('cpu_avg_pct', 0):.1f}%
  CPU max      : {res.get('cpu_max_pct', 0):.1f}%
  RAM avg      : {res.get('ram_avg_mb', 0):.0f} MB
  RAM max      : {res.get('ram_max_mb', 0):.0f} MB

  STORAGE
  Log size     : {s['log_kb']:.0f} KB ({s['log_mb']:.2f} MB)
  Per frame    : {s['bytes_per_frame']:.0f} bytes
  Est. 1 min   : {s['estimated_1min_mb']:.2f} MB
  Est. 1 hour  : {s['estimated_1hr_mb']:.1f} MB

  Files: {str(session.dir)}
{'='*55}
""")

    print(f"[+] Detailed stats: {session.stats_path}")
    print(f"[+] Frame log:      {session.log_path}")
    print(f"\n[*] Sample log entry:")
    with open(session.log_path, "r") as f:
        lines = f.readlines()
        if lines:
            last = json.loads(lines[-1])
            print(json.dumps(last, indent=2))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="A-Eye v0.1 - Screen Awareness Benchmark")
    parser.add_argument("--fps", type=int, default=2, help="Target FPS (default: 2)")
    parser.add_argument("--duration", type=int, default=60, help="Duration in seconds (default: 60)")
    parser.add_argument("--region", type=str, default=None, help="Screen region: x1,y1,x2,y2")
    parser.add_argument("--thumbs", action="store_true", help="Save thumbnails on major changes")
    args = parser.parse_args()

    region = None
    if args.region:
        try:
            region = list(map(int, args.region.split(",")))
            assert len(region) == 4
        except (ValueError, AssertionError):
            print("[!] Invalid region format. Use: x1,y1,x2,y2")
            sys.exit(1)

    run_benchmark(fps=args.fps, duration=args.duration, region=region, save_thumbs=args.thumbs)
