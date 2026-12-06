"""Vercel entry point (fallback). Vercel normally detects the FastAPI app itself
(app/main.py) and routes every path to it; this file exposes the same app."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app  # noqa: E402,F401
