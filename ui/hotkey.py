"""Global Ctrl+M hotkey listener for Ma9ic Voice.

Listens for the ``Ctrl+M`` key combination by polling the X11 keymap through
:mod:`ctypes`. No third-party package is required and, crucially, no X11
*grab* is used, so the listener works even when the window manager already
owns the key (for example XWayland on a Wayland desktop, where
``XGrabKey`` on the root window fails).

The listener runs in a background daemon thread and fires :attr:`callback`
once per key *press*: edge detection means holding the key down does not
repeat the action.

If X11 is unavailable the listener stays silent and logs a warning. On a
pure Wayland session without XWayland, bind Ctrl+M through the window
manager instead.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import threading
import time

logger = logging.getLogger("ma9ic.ui.hotkey")

# An X11 keymap is 32 bytes = 256 key bits.
_KEYMAP_BYTES = 32

# 'm' keycode and the left/right control keycodes are resolved at runtime
# via XStringToKeysym/XKeysymToKeycode; these are typical values on PC
# keyboards but are never hard-coded assumptions.


def _key_bit(keycode: int) -> tuple[int, int]:
    """Return ``(byte_index, bit_mask)`` for a keycode inside the keymap."""
    return keycode // 8, 1 << (keycode % 8)


def _is_key_pressed(keymap: bytes, keycode: int) -> bool:
    byte, mask = _key_bit(keycode)
    return byte < len(keymap) and bool(keymap[byte] & mask)


def _load_x11():
    """Bind libX11 through ctypes, or return ``None`` when X11 is unavailable."""
    try:
        name = ctypes.util.find_library("X11")
        if name is None:
            return None
        lib = ctypes.CDLL(name)
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        lib.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.XQueryKeymap.restype = None
        lib.XStringToKeysym.restype = ctypes.c_ulong
        lib.XStringToKeysym.argtypes = [ctypes.c_char_p]
        lib.XKeysymToKeycode.restype = ctypes.c_ubyte
        lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        return lib
    except Exception as exc:  # pragma: no cover - defensive: X11 must never crash the service
        logger.debug("X11 hotkey support unavailable: %s", exc)
        return None


class HotkeyListener:
    """Poll the X11 keymap for a key combination and invoke a callback.

    Parameters
    ----------
    key:
        Keysym name (e.g. ``"m"``) that triggers the hotkey together with
        ``modifier``.
    modifier:
        Modifier name; currently only ``"control"`` is supported.
    callback:
        Callable invoked with no arguments on each press edge.
    poll_interval:
        Seconds between keymap polls.
    """

    def __init__(
        self,
        key: str = "m",
        modifier: str = "control",
        callback=None,
        poll_interval: float = 0.1,
    ) -> None:
        self.key = key
        self.modifier = modifier
        self.callback = callback
        self.poll_interval = poll_interval

        self._x11 = _load_x11()
        self._display = None
        self._keycode: int | None = None
        self._modifier_keycodes: tuple[int, ...] = ()
        self._combo_down = False

        self._running = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        """Start the polling thread. Safe to call repeatedly (no-op if running)."""
        if self._thread is not None:
            logger.warning("HotkeyListener already running")
            return
        self._running.set()
        self._thread = threading.Thread(target=self._run, name="ma9ic-hotkey", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the polling thread and close the X display."""
        self._running.clear()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
            if thread.is_alive():
                logger.warning("hotkey listener thread did not exit after shutdown")

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    def _resolve_keycodes(self) -> bool:
        assert self._x11 is not None and self._display is not None
        keysym = self._x11.XStringToKeysym(self.key.encode("ascii"))
        if not keysym:
            logger.error("unknown hotkey keysym: %s", self.key)
            return False
        self._keycode = int(self._x11.XKeysymToKeycode(self._display, keysym))
        if self.modifier == "control":
            self._modifier_keycodes = tuple(
                int(self._x11.XKeysymToKeycode(self._display, self._x11.XStringToKeysym(name.encode("ascii"))))
                for name in ("Control_L", "Control_R")
                if self._x11.XStringToKeysym(name.encode("ascii"))
            )
        else:
            self._modifier_keycodes = ()
        return self._keycode != 0

    def _run(self) -> None:
        if self._x11 is None:
            logger.warning("X11 library unavailable; Ctrl+M hotkey disabled")
            return
        self._display = self._x11.XOpenDisplay(None)
        if not self._display:
            logger.warning(
                "cannot open X display (is $DISPLAY set?); Ctrl+M hotkey disabled. "
                "Bind Ctrl+M through your window manager instead."
            )
            return
        try:
            if not self._resolve_keycodes():
                return
            logger.info("Ctrl+%s hotkey armed (polling X11 keymap)", self.key)
            while self._running.is_set():
                keymap = ctypes.create_string_buffer(_KEYMAP_BYTES)
                self._x11.XQueryKeymap(self._display, keymap)
                keys = keymap.raw
                key_down = self._keycode is not None and _is_key_pressed(keys, self._keycode)
                mod_down = any(_is_key_pressed(keys, kc) for kc in self._modifier_keycodes)
                combo_down = bool(key_down and mod_down)
                if combo_down and not self._combo_down:
                    self._fire()
                self._combo_down = combo_down
                time.sleep(self.poll_interval)
        finally:
            if self._display is not None:
                self._x11.XCloseDisplay(self._display)
                self._display = None

    def _fire(self) -> None:
        if self.callback is None:
            return
        try:
            self.callback()
        except Exception as exc:  # pragma: no cover - defensive: never kill the listener thread
            logger.exception("hotkey callback raised: %s", exc)

    def __enter__(self) -> "HotkeyListener":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


# ``Optional`` is used in annotations; imported lazily to keep the module
# importable even if typing constructs are unavailable (always available in
# practice, kept explicit for clarity).
from typing import Optional  # noqa: E402
