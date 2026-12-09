"""Desktop control foundation for Ma9ic Voice.

Local, dependency-free control of the Omarchy/Hyprland desktop using tools
already on the system: ``hyprctl`` (windows, workspaces, monitors), ``grim``
(screen capture) and ``omarchy`` (application launching). No OpenAI, no paid
API, no second voice assistant.

The capability surface (launch apps, inspect/manage windows and workspaces,
inspect the screen) and the Hyprland-native dispatch style are adapted from
wombatoperator/omarchy-voice (MIT License), scoped here to what runs locally
without a model or paid API.

Every mutating action passes through :class:`desktop.policy.SafetyPolicy`
before it runs:

* Read-only inspection (windows, workspaces, focused window, screen) is
  ``allow`` and never needs confirmation.
* Mutating actions (launch an app, focus/close a window, switch workspaces,
  run a background command, type text) are ``confirm`` and require
  ``confirmed=True``.
* Dangerous commands are ``block`` and never run.

Model output only ever *requests* an action; it never executes anything
directly, so model output can never bypass these restrictions.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from typing import Optional

from .policy import (
    BlockedError,
    ConfirmationRequired,
    SafetyPolicy,
)

logger = logging.getLogger("ma9ic.desktop.control")

_TIMEOUT = 15.0


class DesktopController:
    """Native desktop control gated by the safety policy.

    Parameters
    ----------
    policy:
        SafetyPolicy instance. Defaults to a fresh built-in policy.
    dry_run:
        If True, actions are validated by the policy but the underlying
        desktop command is not executed (useful in tests and previews).
    """

    def __init__(self, policy: SafetyPolicy | None = None, dry_run: bool = False) -> None:
        self.policy = policy or SafetyPolicy()
        self.dry_run = dry_run

    # ------------------------------------------------------------------ #
    # Command execution
    # ------------------------------------------------------------------ #
    def _run(self, cmd: list[str]) -> tuple[int, str, str]:
        """Run a native desktop command, unless dry_run is set."""
        if self.dry_run:
            logger.info("dry-run: would run %s", " ".join(cmd))
            return 0, "", ""
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT)
            return proc.returncode, proc.stdout, proc.stderr
        except (OSError, subprocess.SubprocessError) as exc:
            logger.error("desktop command failed: %s", exc)
            return -1, "", str(exc)

    def _have(self, command: str) -> bool:
        return shutil.which(command) is not None

    # ------------------------------------------------------------------ #
    # Read-only inspection (always allowed, no confirmation)
    # ------------------------------------------------------------------ #
    def list_windows(self) -> list[dict]:
        """Inspect all open windows (read-only)."""
        self.policy.enforce("list_windows")
        rc, out, err = self._run(["hyprctl", "-j", "clients"])
        if rc != 0:
            logger.error("hyprctl clients failed: %s", err.strip())
            return []
        try:
            return json.loads(out) if out.strip() else []
        except json.JSONDecodeError:
            logger.error("could not parse hyprctl clients output")
            return []

    def list_workspaces(self) -> list[dict]:
        """Inspect all workspaces (read-only)."""
        self.policy.enforce("list_workspaces")
        rc, out, err = self._run(["hyprctl", "-j", "workspaces"])
        if rc != 0:
            logger.error("hyprctl workspaces failed: %s", err.strip())
            return []
        try:
            return json.loads(out) if out.strip() else []
        except json.JSONDecodeError:
            logger.error("could not parse hyprctl workspaces output")
            return []

    def focused_window(self) -> Optional[dict]:
        """Inspect the currently focused window (read-only)."""
        self.policy.enforce("focused_window")
        rc, out, err = self._run(["hyprctl", "-j", "activewindow"])
        if rc != 0 or not out.strip():
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return None

    def inspect_screen(self) -> dict:
        """Inspect the screen/monitors (read-only)."""
        self.policy.enforce("inspect_screen")
        info = {"monitors": [], "workspaces": self.list_workspaces()}
        rc, out, err = self._run(["hyprctl", "-j", "monitors"])
        if rc == 0 and out.strip():
            try:
                info["monitors"] = json.loads(out)
            except json.JSONDecodeError:
                pass
        focused = self.focused_window()
        if focused:
            info["focused_window"] = focused
        return info

    def take_screenshot(self, path: str) -> bool:
        """Capture the screen to ``path`` (read-only capture)."""
        self.policy.enforce("take_screenshot")
        if not self._have("grim"):
            logger.error("grim is not installed; cannot take a screenshot")
            return False
        out_path = str(path)
        rc, out, err = self._run(["grim", out_path])
        if rc != 0:
            logger.error("grim failed: %s", err.strip())
            return False
        return True

    # ------------------------------------------------------------------ #
    # Mutating actions (require explicit confirmation)
    # ------------------------------------------------------------------ #
    def launch_application(self, app: str, confirmed: bool = False) -> tuple[bool, str]:
        """Launch an application. Requires confirmation."""
        self.policy.enforce("launch_application", confirmed)
        if self._have("omarchy"):
            cmd = ["omarchy", "launch", app]
        elif self._have("hyprctl"):
            cmd = ["hyprctl", "dispatch", "exec", app]
        else:
            return False, "no application launcher available"
        rc, out, err = self._run(cmd)
        if rc == 0:
            logger.info("launched application: %s", app)
            return True, f"launched {app}"
        return False, err.strip() or f"launcher exited {rc}"

    def focus_window(self, address: str, confirmed: bool = False) -> tuple[bool, str]:
        """Focus the window at ``address``. Requires confirmation."""
        self.policy.enforce("focus_window", confirmed)
        cmd = ["hyprctl", "dispatch", "focuswindow", f"address:{address}"]
        rc, out, err = self._run(cmd)
        if rc == 0:
            return True, f"focused {address}"
        return False, err.strip() or f"exit {rc}"

    def close_window(self, address: str, confirmed: bool = False) -> tuple[bool, str]:
        """Close the window at ``address``. Requires confirmation."""
        self.policy.enforce("close_window", confirmed)
        cmd = ["hyprctl", "dispatch", "killwindow", f"address:{address}"]
        rc, out, err = self._run(cmd)
        if rc == 0:
            return True, f"closed {address}"
        return False, err.strip() or f"exit {rc}"

    def switch_workspace(self, name: str, confirmed: bool = False) -> tuple[bool, str]:
        """Switch to workspace ``name``. Requires confirmation."""
        self.policy.enforce("switch_workspace", confirmed)
        cmd = ["hyprctl", "dispatch", "workspace", name]
        rc, out, err = self._run(cmd)
        if rc == 0:
            return True, f"switched to workspace {name}"
        return False, err.strip() or f"exit {rc}"

    def move_to_workspace(self, address: str, workspace: str, confirmed: bool = False) -> tuple[bool, str]:
        """Move window ``address`` to ``workspace``. Requires confirmation."""
        self.policy.enforce("move_to_workspace", confirmed)
        cmd = ["hyprctl", "dispatch", "movetoworkspace", f"{workspace},address:{address}"]
        rc, out, err = self._run(cmd)
        if rc == 0:
            return True, f"moved {address} to workspace {workspace}"
        return False, err.strip() or f"exit {rc}"

    def type_text(self, text: str, confirmed: bool = False) -> tuple[bool, str]:
        """Type ``text`` into the focused window via ``wtype`` (terminals, etc.).

        Requires confirmation. Only available when ``wtype`` is installed.
        """
        self.policy.enforce("type_text", confirmed)
        if not self._have("wtype"):
            return False, "wtype is not installed; cannot type text"
        cmd = ["wtype", text]
        rc, out, err = self._run(cmd)
        if rc == 0:
            logger.info("typed %d characters into focused window", len(text))
            return True, f"typed {len(text)} characters"
        return False, err.strip() or f"exit {rc}"
