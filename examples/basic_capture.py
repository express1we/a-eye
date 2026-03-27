"""
Basic screen capture example.
Captures screen for 30 seconds at 2 FPS, outputs JSON diff log.
"""
import sys
sys.path.insert(0, "..")
from a_eye.capture import run_benchmark

if __name__ == "__main__":
    run_benchmark(fps=2, duration=30)
