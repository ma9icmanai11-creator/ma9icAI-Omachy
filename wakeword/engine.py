"""Abstract base class and registry for wake-word engines.

A wake-word engine listens to PCM audio chunks and reports whether the
configured wake phrase was detected. Engips are pluggable: the built-in
``EnergyEngine`` is a *placeholder* that responds to speech energy (it does
not recognise "Hey Ma9ic"), while real engines such as openWakeWord, Porcupine
or Precise can be dropped in by subclassing :class:`WakeWordEngine`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Optional

logger = logging.getLogger("ma9ic.wakeword.engine")


class WakeWordEngine(ABC):
    """Interface every wake-word engine must implement.

    Parameters
    ----------
    phrase:
        The wake phrase to listen for (e.g. ``"Hey Ma9ic"``).
    sensitivity:
        Detection sensitivity, 0.0 (very lax) to 1.0 (very strict). The exact
        meaning is engine-specific.
    sample_rate:
        Audio sample rate in Hz.
    """

    def __init__(
        self,
        phrase: str,
        sensitivity: float = 0.5,
        sample_rate: int = 16000,
    ) -> None:
        if not 0.0 <= sensitivity <= 1.0:
            raise ValueError("sensitivity must be between 0.0 and 1.0")
        self.phrase = phrase
        self.sensitivity = sensitivity
        self.sample_rate = sample_rate
        self._detected = False

    @abstractmethod
    def process(self, pcm: bytes) -> bool:
        """Feed one PCM chunk (S16_LE mono) and return ``True`` on detection.

        The engine keeps its own internal state (buffering, framing, etc.).
        Calling :meth:`reset` clears that state.
        """

    @abstractmethod
    def reset(self) -> None:
        """Clear internal engine state (call after a detection)."""

    @property
    def detected(self) -> bool:
        """Whether the last :meth:`process` call detected the phrase."""
        return self._detected

    @detected.setter
    def detected(self, value: bool) -> None:
        self._detected = bool(value)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"{self.__class__.__name__}(phrase={self.phrase!r}, sensitivity={self.sensitivity})"


def load_engine(
    engine_spec: str,
    phrase: str,
    sensitivity: float,
    sample_rate: int,
    **kwargs,
) -> WakeWordEngine:
    """Instantiate a wake-word engine from a config spec.

    ``engine_spec`` is either:

    * ``"energy"`` — the built-in energy-based placeholder engine.
    * A dotted module path like ``mypackage.myengine:MyEngine``. The module is
      imported and the class (after the colon) instantiated with
      ``(phrase, sensitivity, sample_rate)`` plus any extra ``kwargs``.
    """
    engine_spec = engine_spec.strip()
    if engine_spec == "energy":
        from .energy_engine import EnergyEngine

        return EnergyEngine(
            phrase=phrase,
            sensitivity=sensitivity,
            sample_rate=sample_rate,
        )

    if ":" in engine_spec:
        module_path, class_name = engine_spec.split(":", 1)
    else:
        module_path, class_name = engine_spec.rsplit(".", 1)

    import importlib

    module = importlib.import_module(module_path)
    cls = getattr(module, class_name)
    if not issubclass(cls, WakeWordEngine):
        raise TypeError(f"{cls} is not a subclass of WakeWordEngine")
    return cls(
        phrase=phrase,
        sensitivity=sensitivity,
        sample_rate=sample_rate,
        **kwargs,
    )
