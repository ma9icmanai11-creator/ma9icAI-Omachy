"""openWakeWord wake-word engine for Ma9ic Voice.

Provides genuine offline keyword detection using the openWakeWord library
(https://github.com/dscripka/openWakeWord) instead of the RMS/volume-based
EnergyEngine placeholder.

This module performs *lazy* imports of ``openwakeword``/``numpy`` so that
Ma9icVoice can still be imported and run with the built-in EnergyEngine when
the openWakeWord dependencies are not installed.

A custom ``"Hey Ma9ic"`` model (``.onnx``) is required for genuine detection
of the configured wake phrase. openWakeWord ships only generic built-in
models (alexa, hey_mycroft, hey_jarvis, timer, weather) — none of which are
``"Hey Ma9ic"``. If no model path is configured, or the configured model file
does not exist, this engine falls back to :class:`wakeword.energy_engine.EnergyEngine`
and logs a clear warning rather than pretending detection works.
"""

from __future__ import annotations

import logging
from typing import Optional

from .engine import WakeWordEngine

logger = logging.getLogger("ma9ic.wakeword.openwakeword_engine")


class OpenWakeWordEngine(WakeWordEngine):
    """Genuine keyword-spotting engine backed by openWakeWord.

    Parameters
    ----------
    phrase:
        Wake phrase to listen for (kept for interface compatibility; detection
        labels come from the loaded model).
    sensitivity:
        Detection sensitivity, 0.0 (strict) to 1.0 (lax). Mapped to the
        openWakeWord confidence threshold.
    sample_rate:
        Audio sample rate in Hz (must match the model, typically 16000).
    model_path:
        Path to a trained ``.onnx`` wake-word model. Empty string disables
        openWakeWord and falls back to the EnergyEngine.
    threshold:
        Confidence threshold above which a detection is reported (0.0–1.0).
        Default 0.5.
    """

    def __init__(
        self,
        phrase: str,
        sensitivity: float = 0.5,
        sample_rate: int = 16000,
        model_path: str = "",
        threshold: float = 0.5,
    ) -> None:
        super().__init__(phrase=phrase, sensitivity=sensitivity, sample_rate=sample_rate)
        self.model_path = model_path
        # Sensitivity (0 strict .. 1 lax) -> confidence threshold (high = strict).
        self.threshold = max(0.0, min(1.0, 1.0 - float(threshold)))
        self._model: Optional[object] = None
        self._fallback: Optional[WakeWordEngine] = None
        self._using_openwakeword = False

        self._initialise()

    # ------------------------------------------------------------------ #
    # Initialisation
    # ------------------------------------------------------------------ #
    def _initialise(self) -> None:
        """Attempt to load openWakeWord; fall back to EnergyEngine on any failure."""
        model = self._load_openwakeword_model()
        if model is not None:
            self._model = model
            self._using_openwakeword = True
            logger.info(
                "OpenWakeWord engine initialised: phrase=%s model=%s threshold=%.2f",
                self.phrase,
                self.model_path or "<built-in>",
                self.threshold,
            )
        else:
            self._using_openwakeword = False
            self._fallback = self._build_fallback()
            logger.warning(
                "OpenWakeWord unavailable (no usable model); falling back to EnergyEngine. "
                "Train a 'Hey Ma9ic' .onnx model and set [wake] model_path to use real detection."
            )

    def _load_openwakeword_model(self) -> Optional[object]:
        """Load an openWakeWord model. Returns the model object or None."""
        if not self.model_path:
            logger.debug("No openWakeWord model_path configured; not loading openWakeWord.")
            return None

        try:
            from pathlib import Path

            model_file = Path(self.model_path)
            if not model_file.is_file():
                logger.warning(
                    "openWakeWord model not found: %s (expected a trained 'Hey Ma9ic' .onnx)",
                    self.model_path,
                )
                return None

            import numpy as np  # noqa: F401  (numpy required by openWakeWord)
            from openwakeword.model import Model

            model = Model(wakeword_model_paths=[str(model_file)])
            logger.debug("openWakeWord model loaded: %s", self.model_path)
            return model
        except ImportError as exc:
            logger.warning(
                "openWakeWord/numpy not installed: %s. Install them in the venv to use real detection.",
                exc,
            )
            return None
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("failed to load openWakeWord model %s: %s", self.model_path, exc)
            return None

    def _build_fallback(self) -> WakeWordEngine:
        """Build the EnergyEngine fallback."""
        from .energy_engine import EnergyEngine

        return EnergyEngine(
            phrase=self.phrase,
            sensitivity=self.sensitivity,
            sample_rate=self.sample_rate,
        )

    # ------------------------------------------------------------------ #
    # WakeWordEngine interface
    # ------------------------------------------------------------------ #
    @property
    def engine_name(self) -> str:
        return "openwakeword" if self._using_openwakeword else "energy-fallback"

    @property
    def is_ready(self) -> bool:
        return self._model is not None or self._fallback is not None

    def process(self, pcm: bytes) -> bool:
        """Feed one S16_LE mono PCM chunk. Return ``True`` on detection."""
        if not pcm:
            self.detected = False
            return False

        if self._using_openwakeword and self._model is not None:
            return self._process_openwakeword(pcm)
        if self._fallback is not None:
            return self._fallback.process(pcm)
        self.detected = False
        return False

    def _process_openwakeword(self, pcm: bytes) -> bool:
        """Run openWakeWord inference on one PCM chunk."""
        import numpy as np

        # openWakeWord expects float32 mono samples in [-1.0, 1.0].
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0

        # Chunk must match the model's expected input length (typically 1280
        # samples = 80 ms at 16 kHz). Pad/truncate defensively.
        expected = self._model_input_length()
        if expected and len(samples) != expected:
            if len(samples) > expected:
                samples = samples[:expected]
            else:
                samples = np.pad(samples, (0, expected - len(samples)))

        try:
            scores = self._model.predict(samples)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("openWakeWord predict failed: %s", exc)
            self.detected = False
            return False

        # scores is {label: confidence}. Report detection if any label exceeds threshold.
        detected = False
        best_label = ""
        best_score = 0.0
        for label, score in scores.items():
            s = float(score)
            if s > best_score:
                best_score = s
                best_label = label
            if s >= self.threshold:
                detected = True

        self.detected = detected
        if detected:
            logger.info(
                "OpenWakeWord detection: label=%s confidence=%.3f threshold=%.2f",
                best_label,
                best_score,
                self.threshold,
            )
        return detected

    def _model_input_length(self) -> Optional[int]:
        """Return the sample count the model expects per predict() call, or None."""
        try:
            names = getattr(self._model, "model_inputs", None) or {}
            for _name, info in names.items():
                shape = getattr(info, "shape", None)
                if shape and len(shape) >= 1:
                    return int(shape[-1])
        except Exception:  # pragma: no cover - defensive
            pass
        return None

    def reset(self) -> None:
        """Clear internal engine state."""
        self.detected = False
        if self._using_openwakeword and self._model is not None:
            try:
                self._model.reset()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("openWakeWord reset failed: %s", exc)
        if self._fallback is not None:
            self._fallback.reset()

    def close(self) -> None:
        """Release resources (openWakeWord holds no native handles)."""
        self.reset()
        self._model = None
        self._fallback = None
