"""Always-on local voice: wake word "claude" and offline speech-to-text (Vosk)."""

from .listener import Listener
from .model import ensure_model

__all__ = ["Listener", "ensure_model"]
