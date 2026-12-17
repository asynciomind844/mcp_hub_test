"""ASGI entry point for uvicorn hub:app."""

from app.main import app

__all__ = ["app"]
