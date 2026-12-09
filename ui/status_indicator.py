"""Microphone status indicator.

Provides a lightweight, dependency-free status indicator for the microphone /
wake-detection state. Two backends are supported:

* ``desktop`` — desktop notifications via :mod:`desktop.notifications`.
* ``file`` — writes a small status file (handy for shell bars / polybar / waybar).

This keeps Stage 1 runnable without a GUI toolkit while still giving the user
visible feedback about mute/unmute and listening state.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from desktop.notifications import Notifier

logger = logging.getLogger("ma9ic.ui.status_indicator")

Status = Literal["listening", "processing", "speaking", "muted", "wake", "error", "idle"]


class StatusIndicator:
    """Reflect microphone and voice-pipeline state to the user.

    Status values
    -------------
    ``listening``
        Microphone is open and recording (CTRL + M, first press).
    ``processing``
        Captured audio is being run through speech -> AI -> TTS.
    ``speaking``
        The assistant's response is being spoken.
    ``muted`` / ``wake`` / ``error`` / ``idle``
        As before.

    Parameters
    ----------
    backends:
        Sequence of backend names to use ("desktop", "file").
    status_file:
        Path to the status file when the "file" backend is enabled.
    notifier:
        Optional pre-built :class:`Notifier`.
    """

    def __init__(
        self,
        backends: tuple[str, ...] = ("desktop", "file"),
        status_file: str = "logs/mic_status.txt",
        notifier: Notifier | None = None,
    ) -> None:
        self.backends = backends
        self.status_file = Path(status_file)
        self.notifier = notifier
        self._current: Status = "idle"

    def set(self, status: Status, message: str = "") -> None:
        """Update the displayed status."""
        if status == self._current and not message:
            return
        self._current = status
        logger.info("Status: %s %s", status, message)
        self._write_file(status, message)
        self._notify(status, message)

    # ------------------------------------------------------------------ #
    # Backends
    # ------------------------------------------------------------------ #
    def _write_file(self, status: Status, message: str) -> None:
        if "file" not in self.backends:
            return
        try:
            self.status_file.parent.mkdir(parents=True, exist_ok=True)
            self.status_file.write_text(f"{status}\n{message}\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("could not write status file: %s", exc)

    def _notify(self, status: Status, message: str) -> None:
        if "desktop" not in self.backends or self.notifier is None:
            return
        if status == "muted":
            self.notifier.mic_muted()
        elif status == "listening":
            self.notifier.status("Ma9ic Voice — listening", "Microphone on — speak now")
        elif status == "processing":
            self.notifier.status("Ma9ic Voice — processing", message or "Transcribing and thinking…")
        elif status == "speaking":
            self.notifier.status("Ma9ic Voice — speaking", message or "Speaking response…")
        elif status == "wake":
            self.notifier.wake_detected(message or "wake phrase")
        elif status == "error":
            self.notifier.error(message or "an error occurred")
