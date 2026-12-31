"""Vercel function: POST /api/whatif (see pob_web.py)."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("POB_ENGINE_TIMEOUT", "50")  # answer before the platform stops the function (vercel.json)

from pob_web import HostedHandler, Simulator


class handler(HostedHandler):
    sim = Simulator()

    def action(self) -> str:
        return "whatif"
