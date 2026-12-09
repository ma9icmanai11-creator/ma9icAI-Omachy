"""Wake-phrase detection with cooldown and mute state.

The :class:`WakeDetector` owns a :class:`wakeword.engine.WakeWordEngine` and
feeds it PCM chunks from the microphone. It handles:

* muting (detection suppressed while muted),
* a cooldown period after a detection so the same phrase isn't re-reported,
* sensitivity tuning,
* callbacks fired on detection and on state changes.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from .engine import WakeWordEngine, load_engine

logger = logging.getLogger("ma9ic.wakeword.detector")


class WakeDetector:
    """Wake-phrase detector.

    Parameters
    ----------
    phrase:
        Wake phrase to listen for.
    sensitivity:
        Detection sensitivity, 0.0 to 1.0.
    sample_rate:
        Audio sample rate in Hz.
    engine_spec:
        Engine selector (``"energy"`` or dotted module path). See
        :func:`wakeword.engine.load_engine`.
    cooldown_seconds:
        Seconds to ignore further detections after one is reported.
    on_detected:
        Callback invoked (with the phrase) when the wake phrase is detected.
    on_error:
        Callback invoked with an exception if the engine cannot be created.
    """

    def __init__(
        self,
        phrase: str,
        sensitivity: float = 0.5,
        sample_rate: int = 16000,
        engine_spec: str = "energy",
        cooldown_seconds: float = 3.0,
        model_path: str = "",
        threshold: float = 0.5,
        on_detected: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
    ) -> None:
        self.phrase = phrase
        self.sample_rate = sample_rate
        self.cooldown_seconds = cooldown_seconds
        self.on_detected = on_detected
        self.on_error = on_error

        self._muted = False
        self._engine: Optional[WakeWordEngine] = None
        self._cooldown_until = 0.0

        try:
            self._engine = load_engine(
                engine_spec,
                phrase,
                sensitivity,
                sample_rate,
                model_path=model_path,
                threshold=threshold,
            )
            logger.info(
                "Wake detector initialised: phrase=%s engine=%s sensitivity=%.2f model=%s",
                phrase,
                type(self._engine).__name__,
                sensitivity,
                model_path or "<none>",
            )
        except Exception as exc:  # engine creation must not crash the service
            logger.error("failed to create wake-word engine: %s", exc)
            self._report_error(exc)

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #
    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def engine_name(self) -> str:
        return self._engine.__class__.__name__ if self._engine else "none"

    @property
    def is_ready(self) -> bool:
        return self._engine is not None

    def set_muted(self, muted: bool) -> None:
        """Mute or unmute detection. When muted, detections are suppressed."""
        if self._muted == muted:
            return
        self._muted = bool(muted)
        self._engine_reset()
        logger.info("Wake detection %s", "muted" if self._muted else "unmuted")

    def set_sensitivity(self, sensitivity: float) -> None:
        """Adjust sensitivity at runtime (engine permitting)."""
        if self._engine is not None:
            self._engine.sensitivity = max(0.0, min(1.0, float(sensitivity)))
            logger.info("Wake sensitivity set to %.2f", self._engine.sensitivity)

    # ------------------------------------------------------------------ #
    # Processing
    # ------------------------------------------------------------------ #
    def process(self, pcm: bytes) -> bool:
        """Feed one PCM chunk. Returns ``True`` if a wake was just detected."""
        if not self.is_ready or self._muted:
            self._engine_reset()
            return False

        now = time.monotonic()
        if now < self._cooldown_until:
            # In cooldown: still feed the engine so its internal state stays
            # fresh, but never report a detection.
            self._engine.process(pcm)
            return False

        detected = self._engine.process(pcm)
        if detected:
            self._cooldown_until = now + self.cooldown_seconds
            logger.info("Wake phrase detected: %s", self.phrase)
            if self.on_detected is not None:
                try:
                    self.on_detected(self.phrase)
                except Exception as exc:  # pragma: no cover - defensive
                    logger.error("on_detected callback raised: %s", exc)
            # NOTE: do NOT reset the engine here. The engine stays disarmed
            # (hysteresis) until the audio level returns to silence, which
            # prevents re-triggering on the same audio event. The 3-second
            # cooldown above also blocks re-reports in the meantime.
            return True

        return False

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    def _engine_reset(self) -> None:
        if self._engine is not None:
            self._engine.reset()

    def _report_error(self, exc: Exception) -> None:
        if self.on_error is not None:
            try:
                self.on_error(exc)
            except Exception as cb_exc:  # pragma: no cover - defensive
                logger.error("on_error callback raised: %s", cb_exc)
