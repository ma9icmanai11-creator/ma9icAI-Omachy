"""Speech recognition (Stage 1 stub).

Stage 1 focuses on wake-word detection, not full transcription. This module
defines the interface the service will use once a speech-recognition engine is
added in a later stage. It does nothing by default and never downloads models.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("ma9ic.speech")


class SpeechRecognizer:
    """Placeholder recogniser.

    In a later stage this would stream audio to a local recogniser (e.g. Vosk,
    Whisper.cpp) and return transcribed text. For Stage 1 it simply logs that
    recognition is not yet implemented.
    """

    def __init__(self) -> None:
        logger.info("SpeechRecognizer initialised (Stage 1 stub - no recognition yet)")

    def transcribe(self, pcm: bytes) -> str:
        """Return an empty transcript; recognition is not implemented in Stage 1."""
        logger.debug("transcribe() called but speech recognition is a Stage 1 stub")
        return ""

    def close(self) -> None:
        pass
