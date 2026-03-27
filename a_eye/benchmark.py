"""
A-Eye Benchmark Monitor
========================
Vision daemon'u izler: CPU, RAM, disk I/O, FPS, OCR performance
Her 10 saniyede snapshot alir, sonunda detayli rapor uretir.
"""

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import psutil
import numpy as np


def find_vision_pid():
    """Calisan a_eye_vision.py process'ini bul"""
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmdline = proc.info.get("cmdline") or []
            if any("a_eye_vision" in str(c) for c in cmdline):
                return proc.info["pid"]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return None


def monitor_loop(duration, interval=10, session_dir=None):
    print(f"\n{'='*60}")
    print(f"  A-Eye Benchmark Monitor")
    print(f"  Duration  : {duration}s")
    print(f"  Interval  : {interval}s")
    print(f"  Started   : {datetime.now().strftime('%H:%M:%S')}")
    print(f"{'='*60}\n")

    # Vision PID'yi bul
    pid = find_vision_pid()
    retries = 0
    while pid is None and retries < 10:
        print(f"  [*] Vision process bekleniyor... ({retries+1}/10)")
        time.sleep(2)
        pid = find_vision_pid()
        retries += 1

    if pid is None:
        print("  [!] Vision process bulunamadi!")
        return

    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        print(f"  [!] PID {pid} bulunamadi!")
        return

    print(f"  [+] Vision PID: {pid}")
    print(f"  [+] Process: {proc.name()}")
    print()

    # System bilgileri
    sys_mem = psutil.virtual_memory()
    cpu_count = psutil.cpu_count()
    print(f"  System: {cpu_count} CPU cores, {sys_mem.total/1024/1024/1024:.1f} GB RAM")
    print(f"  System RAM kullanimi: {sys_mem.percent}%")
    print()

    # Baslik
    print(f"  {'Zaman':>8} {'Elapsed':>8} {'CPU%':>6} {'RAM_MB':>8} {'RAM_VMS':>8} "
          f"{'Threads':>8} {'DiskR_MB':>9} {'DiskW_MB':>9} {'SysRAM%':>8}")
    print(f"  {'-'*8} {'-'*8} {'-'*6} {'-'*8} {'-'*8} {'-'*8} {'-'*9} {'-'*9} {'-'*8}")

    snapshots = []
    start = time.time()

    # Ilk CPU okumasi (baseline)
    proc.cpu_percent(interval=None)
    time.sleep(0.5)

    # Disk I/O baseline
    try:
        disk_base = proc.io_counters()
        disk_read_base = disk_base.read_bytes
        disk_write_base = disk_base.write_bytes
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        disk_read_base = 0
        disk_write_base = 0

    try:
        while (time.time() - start) < duration:
            try:
                if not proc.is_running():
                    print("\n  [!] Vision process sonlandi.")
                    break

                mem = proc.memory_info()
                cpu = proc.cpu_percent(interval=None)
                threads = proc.num_threads()
                sys_ram = psutil.virtual_memory().percent

                try:
                    io = proc.io_counters()
                    disk_read = (io.read_bytes - disk_read_base) / (1024 * 1024)
                    disk_write = (io.write_bytes - disk_write_base) / (1024 * 1024)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    disk_read = 0
                    disk_write = 0

                elapsed = time.time() - start
                now = datetime.now().strftime("%H:%M:%S")
                ram_mb = mem.rss / (1024 * 1024)
                vms_mb = mem.vms / (1024 * 1024)

                snap = {
                    "ts": round(time.time(), 1),
                    "elapsed_s": round(elapsed, 1),
                    "time": now,
                    "cpu_pct": round(cpu, 1),
                    "ram_mb": round(ram_mb, 1),
                    "ram_vms_mb": round(vms_mb, 1),
                    "threads": threads,
                    "disk_read_mb": round(disk_read, 2),
                    "disk_write_mb": round(disk_write, 2),
                    "sys_ram_pct": round(sys_ram, 1),
                }
                snapshots.append(snap)

                print(f"  {now:>8} {elapsed:>7.0f}s {cpu:>5.1f}% {ram_mb:>7.1f} "
                      f"{vms_mb:>7.1f} {threads:>8} {disk_read:>8.2f} "
                      f"{disk_write:>8.2f} {sys_ram:>7.1f}%")

            except psutil.NoSuchProcess:
                print("\n  [!] Vision process sonlandi.")
                break

            time.sleep(interval)

    except KeyboardInterrupt:
        print("\n\n  [!] Monitor durduruldu.")

    total_time = time.time() - start

    if not snapshots:
        print("  [!] Snapshot alinamadi!")
        return

    # ─── RAPOR ───
    cpus = [s["cpu_pct"] for s in snapshots]
    rams = [s["ram_mb"] for s in snapshots]
    vms = [s["ram_vms_mb"] for s in snapshots]
    threads = [s["threads"] for s in snapshots]
    sys_rams = [s["sys_ram_pct"] for s in snapshots]

    # Disk — son snapshot
    last = snapshots[-1]
    disk_r = last["disk_read_mb"]
    disk_w = last["disk_write_mb"]

    # Session dizinindeki dosya boyutlari
    log_size = 0
    video_size = 0
    thumb_size = 0
    if session_dir:
        sd = Path(session_dir)
        for f in sd.rglob("*"):
            if f.is_file():
                size = f.stat().st_size
                if f.suffix == ".jsonl":
                    log_size += size
                elif f.suffix == ".avi":
                    video_size += size
                elif f.suffix in (".jpg", ".png"):
                    thumb_size += size

    print(f"""

{'='*60}
  A-Eye Vision v0.2 — BENCHMARK RAPORU (10 Dakika)
{'='*60}

  SURE VE ORNEKLEM
  Toplam sure      : {total_time:.0f}s ({total_time/60:.1f} dakika)
  Snapshot sayisi  : {len(snapshots)}
  Snapshot araligi : {interval}s

  ─── CPU KULLANIMI ───
  Ortalama         : {sum(cpus)/len(cpus):.1f}%
  Minimum          : {min(cpus):.1f}%
  Maksimum         : {max(cpus):.1f}%
  Medyan           : {sorted(cpus)[len(cpus)//2]:.1f}%
  Std sapma        : {np.std(cpus):.1f}%

  ─── RAM (Physical) ───
  Ortalama         : {sum(rams)/len(rams):.1f} MB
  Minimum          : {min(rams):.1f} MB
  Maksimum         : {max(rams):.1f} MB
  Artis (ilk→son)  : {rams[-1] - rams[0]:+.1f} MB
  Sizinti riski    : {'EVET — RAM artiyor!' if rams[-1] - rams[0] > 20 else 'Hayir — stabil'}

  ─── RAM (Virtual) ───
  Ortalama         : {sum(vms)/len(vms):.1f} MB
  Maksimum         : {max(vms):.1f} MB

  ─── THREAD SAYISI ───
  Ortalama         : {sum(threads)/len(threads):.0f}
  Maksimum         : {max(threads)}

  ─── DISK I/O (Toplam) ───
  Okunan           : {disk_r:.2f} MB
  Yazilan          : {disk_w:.2f} MB
  Yazma hizi       : {disk_w/total_time*60:.2f} MB/dakika
  Tahmini 1 saat   : {disk_w/total_time*3600:.1f} MB

  ─── DEPOLAMA ───
  JSON log         : {log_size/1024:.1f} KB ({log_size/1024/1024:.2f} MB)
  Video kayit      : {video_size/1024/1024:.1f} MB
  Toplam           : {(log_size+video_size+thumb_size)/1024/1024:.1f} MB
  Tahmini 1 saat   : {(log_size+video_size+thumb_size)/total_time*3600/1024/1024:.1f} MB

  ─── SISTEM ETKISI ───
  Sistem RAM avg   : {sum(sys_rams)/len(sys_rams):.1f}%
  Sistem RAM max   : {max(sys_rams):.1f}%

  ─── ZAMAN DAMGALI CPU GRAFIGI ───""")

    # ASCII CPU grafigi
    max_bar = 40
    for snap in snapshots:
        bar_len = int(snap["cpu_pct"] / 100 * max_bar)
        bar = "█" * bar_len + "░" * (max_bar - bar_len)
        print(f"  {snap['time']} [{bar}] {snap['cpu_pct']:5.1f}%  RAM:{snap['ram_mb']:.0f}MB")

    print(f"""
  ─── ZAMAN DAMGALI RAM GRAFIGI ───""")

    ram_min = min(rams) - 5
    ram_max_val = max(rams) + 5
    ram_range = ram_max_val - ram_min if ram_max_val > ram_min else 1
    for snap in snapshots:
        bar_len = int((snap["ram_mb"] - ram_min) / ram_range * max_bar)
        bar_len = max(0, min(max_bar, bar_len))
        bar = "█" * bar_len + "░" * (max_bar - bar_len)
        print(f"  {snap['time']} [{bar}] {snap['ram_mb']:.1f}MB")

    print(f"""
{'='*60}
  1 SAATLIK PROJEKSIYON (Bu tempoda calisirsa)
{'='*60}
  CPU ortalama     : {sum(cpus)/len(cpus):.1f}%
  RAM kullanimi    : {rams[-1]:.0f} MB (stabil) {'→ ARTABILIR!' if rams[-1]-rams[0]>20 else ''}
  Disk yazimi      : {disk_w/total_time*3600:.0f} MB
  JSON log         : {log_size/total_time*3600/1024/1024:.1f} MB
  Video            : {video_size/total_time*3600/1024/1024:.0f} MB
  TOPLAM depolama  : {(log_size+video_size)/total_time*3600/1024/1024:.0f} MB
{'='*60}
""")

    # Raporu dosyaya kaydet
    if session_dir:
        report_path = Path(session_dir) / "benchmark_report.json"
        report = {
            "session_dir": str(session_dir),
            "duration_s": round(total_time, 1),
            "snapshots": snapshots,
            "summary": {
                "cpu_avg": round(sum(cpus)/len(cpus), 1),
                "cpu_max": round(max(cpus), 1),
                "cpu_min": round(min(cpus), 1),
                "ram_avg_mb": round(sum(rams)/len(rams), 1),
                "ram_max_mb": round(max(rams), 1),
                "ram_min_mb": round(min(rams), 1),
                "ram_growth_mb": round(rams[-1] - rams[0], 1),
                "disk_read_mb": round(disk_r, 2),
                "disk_write_mb": round(disk_w, 2),
                "log_size_mb": round(log_size/1024/1024, 2),
                "video_size_mb": round(video_size/1024/1024, 1),
                "est_1hr_total_mb": round((log_size+video_size)/total_time*3600/1024/1024, 0),
            }
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
        print(f"  [+] Rapor: {report_path}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="A-Eye Benchmark Monitor")
    parser.add_argument("--duration", type=int, default=600,
                        help="Monitoring suresi (default: 600s)")
    parser.add_argument("--interval", type=int, default=10,
                        help="Snapshot araligi (default: 10s)")
    parser.add_argument("--session-dir", type=str, default=None,
                        help="Vision session dizini")
    args = parser.parse_args()

    monitor_loop(args.duration, args.interval, args.session_dir)
