"""Desktop notifications for Ma9ic Voice state changes.

Uses ``notify-send`` (already available on this machine) to show unobtrusive
desktop notifications when the microphone is muted/unmuted, a wake phrase is
detected, or an error occurs. Falls back silently if ``notify-send`` is missing.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from typing import Optional

logger = logging.getLogger("ma9ic.desktop.notifications")

_URGENCY_MAP = {"low": "low", "normal": "normal", "critical": "critical"}


class Notifier:
    """Desktop notifier.

    Parameters
    ----------
    enabled:
        Whether to actually show notifications.
    urgency:
        Default urgency level (low/normal/critical).
    app_name:
        Application name shown in notifications.
    """

    def __init__(
        self,
        enabled: bool = True,
        urgency: str = "normal",
        app_name: str = "Ma9ic Voice",
    ) -> None:
        self.enabled = enabled
        self.urgency = _URGENCY_MAP.get(urgency, "normal")
        self.app_name = app_name
        self._have_notify_send = shutil.which("notify-send") is not None
        if self.enabled and not self._have_notify_send:
            logger.warning("notify-send not found; desktop notifications disabled")
            self.enabled = False

    def _send(self, summary: str, body: str = "", urgency: Optional[str] = None) -> None:
        if not self.enabled:
            return
        urg = _URGENCY_MAP.get(urgency or self.urgency, self.urgency)
        try:
            subprocess.run(
                [
                    "notify-send",
                    "-u", urg,
                    "-a", self.app_name,
                    "-t", "4000",
                    summary,
                    body,
                ],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.debug("desktop notification failed: %s", exc)

    # ------------------------------------------------------------------ #
    # Convenience events
    # ------------------------------------------------------------------ #
    def mic_muted(self) -> None:
        self._send("Ma9ic Voice — muted", "Microphone is muted. Wake detection is paused.")

    def mic_unmuted(self) -> None:
        self._send("Ma9ic Voice — unmuted", "Microphone is active. Listening for wake phrase.")

    def wake_detected(self, phrase: str) -> None:
        self._send("Ma9ic Voice — wake detected", f"Heard: {phrase}", urgency="normal")

    def error(self, message: str) -> None:
        self._send("Ma9ic Voice — error", message, urgency="critical")

    def status(self, message: str) -> None:
        self._send("Ma9ic Voice", message)
