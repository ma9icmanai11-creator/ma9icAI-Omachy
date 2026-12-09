"""Backward-compatible import path for the real local speech recognizer."""
from speech.recognizer import SpeechRecognizer, SpeechRecognitionError

__all__ = ["SpeechRecognizer", "SpeechRecognitionError"]
