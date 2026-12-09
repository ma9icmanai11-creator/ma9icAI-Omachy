"""Safety policy for desktop actions.

The policy gate is the single execution boundary for anything the assistant
does on the desktop. Three verdicts exist:

* ``allow`` — ordinary read-only actions (inspect windows, workspaces, screen).
  These never change the desktop and need no confirmation.
* ``confirm`` — actions that change the desktop (launch an app, focus or close
  a window, switch workspaces, run a background command). These require an
  explicit ``confirmed=True`` before they run.
* ``block`` — dangerous commands (rm -rf, shutdown, ssh, sudo, curl | bash,
  ...). These never run, regardless of confirmation.

The policy is enforced *server side* inside :class:`DesktopController`. Model
output (the assistant's reply) only ever *requests* an action; it never
executes anything directly, so model output can never bypass these
restrictions. Confirmation is an explicit argument to ``enforce``, not
something the model can forge by asking nicely.
"""

from __future__ import annotations

import re

# Actions that only inspect the desktop and change nothing. Always allowed.
READ_ONLY_ACTIONS = frozenset({
    "list_windows",
    "list_workspaces",
    "focused_window",
    "inspect_screen",
    "take_screenshot",
    "list_applications",
    "search_commands",
})

# Actions that change the desktop. Require explicit confirmation before they run.
CONFIRM_ACTIONS = frozenset({
    "launch_application",
    "focus_window",
    "close_window",
    "move_to_workspace",
    "switch_workspace",
    "run_background_command",
    "type_text",
})

# Shell-command patterns that are always destructive or dangerous. Blocked
# unconditionally; no confirmation can override them.
BLOCKED_PATTERNS = [
    r"\brm\b.*-r[f]",          # rm -r / rm -rf
    r"\brm\b\s+/",             # rm against an absolute path
    r"\bmkfs\b",
    r"\bformat\b",
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bhalt\b",
    r"\bpoweroff\b",
    r"\bssh\b",
    r"\bsudo\b",
    r"\bdoas\b",
    r"\bsu\b",
    r"\brsync\b.*--delete",
    r"curl\s.*\|\s*(bash|sh)",
    r"wget\s.*\|\s*(bash|sh)",
    r"\bchmod\b",
    r"\bchown\b",
    r"\bdd\b",
    r"\bkillall\b",
    r"\bpkill\b",
    r">\s*/etc/",
    r">\s*/boot/",
    r"\bfdisk\b",
    r"\bparted\b",
]

_BLOCKED_RE = [re.compile(p, re.IGNORECASE) for p in BLOCKED_PATTERNS]

ALLOW = "allow"
CONFIRM = "confirm"
BLOCK = "block"


class PolicyError(Exception):
    """Base class for policy decisions."""


class BlockedError(PolicyError):
    """Raised when an action or command is blocked by the safety policy."""


class ConfirmationRequired(PolicyError):
    """Raised when an action needs explicit confirmation before it can run."""


class SafetyPolicy:
    """Classify and enforce desktop actions.

    Parameters
    ----------
    extra_blocked:
        Additional regex patterns (strings) to block, appended to the built-in
        list. Useful for site-specific rules without editing this module.
    """

    def __init__(self, extra_blocked: list[str] | None = None) -> None:
        self._extra_blocked = [
            re.compile(p, re.IGNORECASE) for p in (extra_blocked or [])
        ]

    # ------------------------------------------------------------------ #
    # Classification
    # ------------------------------------------------------------------ #
    def classify_action(self, action: str) -> str:
        """Return ``allow``, ``confirm`` or ``block`` for a named action."""
        if action in READ_ONLY_ACTIONS:
            return ALLOW
        if action in CONFIRM_ACTIONS:
            return CONFIRM
        # Unknown actions are treated as confirm-required: safe default.
        return CONFIRM

    def classify_command(self, command: str) -> str:
        """Return ``block`` if the command matches a dangerous pattern.

        Read-only inspection commands and anything else fall through to the
        action policy (confirm for execution).
        """
        if not isinstance(command, str) or not command.strip():
            return BLOCK
        for pattern in list(_BLOCKED_RE) + self._extra_blocked:
            if pattern.search(command):
                return BLOCK
        return CONFIRM  # executing any command changes the desktop

    # ------------------------------------------------------------------ #
    # Enforcement
    # ------------------------------------------------------------------ #
    def enforce(self, action: str, confirmed: bool = False) -> None:
        """Enforce the policy for a named action.

        Raises
        ------
        BlockedError:
            The action is blocked (or unknown-and-dangerous).
        ConfirmationRequired:
            The action needs confirmation and ``confirmed`` is false.
        """
        decision = self.classify_action(action)
        if decision == BLOCK:
            raise BlockedError(f"policy: action blocked: {action!r}")
        if decision == CONFIRM and not confirmed:
            raise ConfirmationRequired(
                f"policy: confirmation required for {action!r}"
            )

    def enforce_command(self, command: str, confirmed: bool = False) -> None:
        """Enforce the policy for a shell command string."""
        decision = self.classify_command(command)
        if decision == BLOCK:
            raise BlockedError(f"policy: command blocked: {command!r}")
        if decision == CONFIRM and not confirmed:
            raise ConfirmationRequired(
                f"policy: confirmation required for command: {command!r}"
            )

    def is_read_only(self, action: str) -> bool:
        """True if the action is a read-only inspection that never confirms."""
        return self.classify_action(action) == ALLOW
