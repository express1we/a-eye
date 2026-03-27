# A-Eye

**Screen Awareness & Computer Use Framework for AI Agents**

A-Eye lets AI agents understand what's on screen without taking screenshots. Instead of sending expensive images to LLMs (1500-4000 tokens per screenshot), A-Eye produces lightweight JSON logs (~50-200 tokens) with the same information.

## The Problem

AI agents that interact with computers need to "see" the screen. Current approaches send screenshots to vision models, which is:
- **Expensive**: each screenshot costs 1500-4000 tokens
- **Slow**: image processing adds latency
- **Wasteful**: most of the screen doesn't change between frames

## The Solution

A-Eye captures the screen, splits it into a grid (8x12 = 96 zones), and tracks what's in each zone using:

1. **Pixel diff** - detect which zones changed (skip unchanged ones)
2. **OCR** - read text in changed zones only (smart delta OCR)
3. **Windows UI Automation** - get native UI elements (buttons, inputs, labels) directly from the OS
4. **Edge/color analysis** - classify zones as button, panel, text, image, etc.

The result is a JSON state map that tells the AI agent exactly what's where on screen, updated in real-time.

## Architecture

```
                    Screen
                      |
              +-------+-------+
              |               |
          Capture          UI Automation
          (mss)            (Windows API)
              |               |
          Pixel Diff      Native Elements
              |               |
         Changed Zones    Buttons/Inputs
              |               |
           OCR (only       Zone Mapping
          changed zones)      |
              |               |
              +-------+-------+
                      |
                 State Map (JSON)
                      |
              +-------+-------+
              |               |
          AI Agent         Video Log
         (reads JSON)     (optional)
```

## Components

| Module | Description |
|--------|-------------|
| `a_eye/capture.py` | Screen capture + grid diff engine (v0.1) |
| `a_eye/vision.py` | OCR + UI Automation + state map + video recording (v0.2) |
| `a_eye/action.py` | Mouse/keyboard control with smart targeting (v0.3) |
| `a_eye/benchmark.py` | Resource monitoring for long-running sessions |

## Quick Start

```bash
pip install -r requirements.txt

# Basic screen capture benchmark (2 FPS, 60s)
python -m a_eye.capture

# Vision mode with OCR (2 FPS, 5 minutes)
python -m a_eye.vision --fps 2 --duration 300

# Vision without OCR (lighter)
python -m a_eye.vision --no-ocr --duration 60
```

## Usage in Code

```python
from a_eye.action import Agent

agent = Agent()

# Click by zone ID
agent.click("r7c10")

# Find and click text (OCR-precise, not zone center)
agent.click_text("Send a message")

# Type text
agent.type_text("hello world")

# Keyboard shortcuts
agent.hotkey("ctrl", "r")

# Smart click with UI Automation verification
agent.smart_click("Submit")

# Window management
agent.focus_window(name="Notepad")
agent.maximize_window(name="Notepad")
```

## Token Savings

| Method | Tokens per "look" | Accuracy |
|--------|-------------------|----------|
| Screenshot (1920x1080) | ~2800-4000 | 100% |
| A-Eye JSON state map | ~120-200 | ~85-90% |
| **Savings** | **~23x less** | Sufficient for navigation |

## Performance

Tested on Windows 11, i7, 16GB RAM:

| Mode | FPS | CPU | RAM | Log/hour |
|------|-----|-----|-----|----------|
| Capture only | 10.0 | 2-4% | 55 MB | 8 MB |
| Vision + OCR | 0.5-2.0 | 8-15% | 180 MB | 45 MB |
| Vision no-OCR | 5.0 | 3-5% | 80 MB | 12 MB |

## How It Works

### Capture Layer (v0.1)
- Grabs screen via `mss` (fastest Python screen capture)
- Splits into 8x12 grid (96 zones, each ~160x135px)
- Computes pixel diff between frames
- Skips unchanged zones entirely
- Logs changed zones with coordinates and change percentage

### Vision Layer (v0.2)
- Full-frame OCR on first capture (initial state map)
- Delta OCR on subsequent frames (only changed zones)
- Windows UI Automation for native elements (dialogs, menus)
- Hybrid approach: UIA for native windows, OCR for web content
- Optional video recording with grid overlay

### Action Layer (v0.3)
- 3-tier click targeting: zone center -> OCR bbox -> UI Automation
- Window management: find, focus, maximize, recover
- Safe clicking with window loss detection
- Precise text targeting via real-time OCR

## Requirements

- Python 3.10+
- Windows 10/11 (for UI Automation)
- Dependencies: see `requirements.txt`

## License

MIT
