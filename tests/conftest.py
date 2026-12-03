"""Makes every block under src/ importable by name (import boxes, import planner, ...) and the repo root importable, as the server does."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
for d in sorted(os.listdir(SRC)):
    if os.path.isdir(os.path.join(SRC, d)):
        sys.path.insert(0, os.path.join(SRC, d))
sys.path.insert(0, os.path.join(ROOT, "tests"))
