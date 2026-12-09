"""Energy-based wake-word *placeholder* engine.

WARNING: this engine does NOT recognise the phrase "Hey Ma9ic". It simply
detects when audio energy rises above a sensitivity-dependent threshold,
which lets Stage 1 run end-to-end without downloading any model.

It is intentionally a placeholder so the service can be developed and tested
today. To make "Hey Ma9ic" actually work, replace this with a real engine:

* openWakeWord (https://github.com/sciencesoftware/openwakeword) — lightweight,
  runs on CPU, no API key. Requires a `.onnx` model file and the
  ``openwakeword`` + ``numpy`` packages (not installed here).
* Porcupine by Picovoice (https://picovoice.ai/platform/porcupine/) — keyword
  spotting with a free tier; needs an access key and a keyword file.
* Precise (Mycroft) — keyword spotting, needs a trained model file.
* Vosk + a keyword/grammar — speech recognition that can be constrained to a
  phrase.

Each of these can be plugged in by subclassing :class:`wakeword.engine.WakeWordEngine`
and wiring it up via the ``[wake] engine = "module.path:ClassName"`` setting.
"""

from __future__ import annotations

import array
import logging
import math
import sys

from .engine import WakeWordEngine

logger = logging.getLogger("ma9ic.wakeword.energy_engine")

# Number of consecutive above-threshold frames required to report a detection.
CONSECUTIVE_FRAMES_REQUIRED = 3


class EnergyEngine(WakeWordEngine):
    """Placeholder detector: reports a 'detection' when speech energy exceeds
    a threshold derived from sensitivity.

    Sensitivity mapping (higher sensitivity = lower threshold):
      * 0.0 (strict)  -> ~15000 RMS
      * 0.5 (default) -> ~ 9000 RMS
      * 1.0 (lax)     -> ~ 3000 RMS

    Hysteresis: after a detection the engine is disarmed and only re-arms once
    the audio level falls back below the threshold. This prevents repeated
    triggers while the same loud audio event continues.
    """

    def __init__(self, phrase: str, sensitivity: float = 0.5, sample_rate: int = 16000) -> None:
        super().__init__(phrase=phrase, sensitivity=sensitivity, sample_rate=sample_rate)
        # Raised thresholds so silence and ordinary background noise never fire.
        self.threshold = int(12000 * (1.0 - sensitivity) + 3000)
        self.threshold = max(2500, min(self.threshold, 22000))
        self._frames_above = 0
        self._consecutive_required = CONSECUTIVE_FRAMES_REQUIRED
        # Armed state: False right after a detection until silence returns.
        self._armed = True
        self._last_rms = 0

    @staticmethod
    def _rms(pcm: bytes) -> int:
        """Root-mean-square of 16-bit little-endian PCM (no audioop/numpy)."""
        if len(pcm) < 2:
            return 0
        # Truncate to a whole number of samples.
        n_samples = len(pcm) // 2
        # array('h') = signed 16-bit, native endianness. This machine is
        # little-endian, matching arecord's S16_LE output.
        samples = array.array("h")
        samples.frombytes(pcm[: n_samples * 2])
        if sys.byteorder == "big":
            samples.byteswap()
        mean_square = sum(s * s for s in samples) / n_samples
        return int(math.sqrt(mean_square))

    def process(self, pcm: bytes) -> bool:
        if not pcm:
            self.detected = False
            self._frames_above = 0
            self._last_rms = 0
            return False

        try:
            rms = self._rms(pcm)
        except ValueError as exc:
            logger.warning("could not compute RMS: %s", exc)
            self.detected = False
            self._frames_above = 0
            self._last_rms = 0
            return False

        self._last_rms = rms
        above = rms > self.threshold

        logger.debug(
            "EnergyEngine rms=%d threshold=%d armed=%s frames_above=%d",
            rms,
            self.threshold,
            self._armed,
            self._frames_above,
        )

        # Disarmed: waiting for the current loud event to end (silence) before
        # re-arming. This prevents re-triggering on the same audio event.
        if not self._armed:
            if not above:
                # Silence returned: re-arm and clear the frame counter.
                self._armed = True
                self._frames_above = 0
            self.detected = False
            return False

        # Armed: count consecutive above-threshold frames.
        if above:
            self._frames_above += 1
        else:
            self._frames_above = 0

        self.detected = self._frames_above >= self._consecutive_required
        if self.detected:
            # Disarm until silence so the same event cannot re-trigger.
            self._armed = False
            logger.info(
                "EnergyEngine detection (rms=%d, threshold=%d, consecutive_frames=%d)",
                rms,
                self.threshold,
                self._frames_above,
            )
        return self.detected

    def reset(self) -> None:
        """Full reset: clear counters and re-arm (used on mute / start)."""
        self.detected = False
        self._frames_above = 0
        self._armed = True
        self._last_rms = 0
        logger.debug("EnergyEngine reset (re-armed)")

    @property
    def last_rms(self) -> int:
        """Most recent RMS value, useful for tuning the threshold."""
        return self._last_rms
