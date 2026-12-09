"""Backward-compatible import path for the real local speech synthesizer."""
from tts.speaker import TTS, TTSError

__all__ = ["TTS", "TTSError"]
