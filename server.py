"""Backward-compatible ASGI import; the application lives in main.py."""
from main import app

__all__ = ["app"]
