"""Text-to-speech (Stage 1 stub).

Stage 1 does not include TTS. This placeholder defines where TTS will live once
added in a later stage.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("ma9ic.tts")


class TTS:
    """Placeholder text-to-speech."""

    def __init__(self) -> None:
        logger.info("TTS initialised (Stage 1 stub - no TTS backend yet)")

    def speak(self, text: str) -> None:
        """Log that speaking would happen here; no audio is produced."""
        logger.info("TTS.speak (stub): %s", text)

    def close(self) -> None:
        pass
