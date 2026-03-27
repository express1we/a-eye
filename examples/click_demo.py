"""
Action layer demo - find and click elements on screen.
Requires a vision session to be captured first.
"""
import sys
sys.path.insert(0, "..")
from a_eye.action import Agent

agent = Agent()

# Find text on screen and click it
result = agent.click_text("Start")
if result:
    print(f"Clicked at {result}")
else:
    print("Text not found on screen")
