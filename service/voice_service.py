"""Ma9ic Voice service.

Orchestrates manual (CTRL + M) voice activation, mute/unmute, status
indication, and graceful shutdown. All configuration is read from
``config/config.toml``; no hardware is touched until recording is requested,
and ``stop()`` (or a signal) closes everything cleanly.

The command socket (``logs/ma9ic_voice.sock``) replaces the previous X11
keymap-polling hotkey: the native Omarchy/Hyprland CTRL + M keybinding runs
``ma9ic-voice toggle``, which sends a ``toggle`` command here. This activation
design is adapted from wombatoperator/omarchy-voice (MIT License), whose
``omarchy-voice listen toggle`` drives a daemon the same way.

The wake-word system (``wakeword/``) is preserved for possible future use but
is *not* started by default: Ma9ic Voice no longer listens for "Hey Ma9ic"
automatically, and the wake-word detector does not run in the background.
Voice input is triggered explicitly with the CTRL + M keybinding.
"""

from __future__ import annotations

import fcntl
import logging
import os
import signal
import socket
import threading
import time
import tomllib
from pathlib import Path
from typing import Callable, Optional

from voice.mic_monitor import MicrophoneMonitor, MicrophoneError
from ui.status_indicator import StatusIndicator
from desktop.notifications import Notifier

logger = logging.getLogger("ma9ic.service")


class VoiceService:
    """The Ma9ic Voice service.

    Responsibilities
    ----------------
    * Arm the Ctrl+M hotkey for manual voice activation.
    * Open the microphone *only* when recording is requested, and release it
      as soon as recording stops.
    * Run captured audio through the speech -> AI -> TTS pipeline.
    * Support mute/unmute at runtime (wake detection is disabled by default).
    * Reflect state through a status indicator.
    * Shut down cleanly on SIGTERM/SIGINT or :meth:`stop`.
    """

    def __init__(self, config_path: str = "config/config.toml") -> None:
        self.config_path = Path(config_path)
        self.config = self._load_config()

        # ---- subsystems (created lazily) ----
        self._mic: Optional[MicrophoneMonitor] = None
        self._detector: Optional["WakeDetector"] = None  # wake-word: disabled by default
        self._notifier: Optional[Notifier] = None
        self._indicator: Optional[StatusIndicator] = None

        # UNIX command socket (armed on start). The native Omarchy/Hyprland
        # CTRL + M keybinding runs ``ma9ic-voice toggle``, which connects here
        # and asks the running service to start or stop recording. This replaces
        # the previous X11 keymap-polling hotkey listener.
        self._command_socket_path = Path("logs") / "ma9ic_voice.sock"
        self._command_server: Optional[socket.socket] = None
        self._command_thread: Optional[threading.Thread] = None
        self._command_running = threading.Event()

        # ---- runtime state ----
        self._running = threading.Event()
        self._stopping = threading.Event()
        self._lock = threading.Lock()

        # ---- manual (Ctrl+M) recording state ----
        self._recording_lock = threading.Lock()
        self._recording = False
        self._stop_record = threading.Event()
        self._captured_audio = b""
        self._record_thread: Optional[threading.Thread] = None

        # ---- config values (with sensible defaults) ----
        audio_cfg = self.config.get("audio", {})
        wake_cfg = self.config.get("wake", {})
        mute_cfg = self.config.get("mute", {})
        ui_cfg = self.config.get("ui", {})

        self._device = audio_cfg.get("device", "default")
        self._sample_rate = int(audio_cfg.get("sample_rate", 16000))
        self._channels = int(audio_cfg.get("channels", 1))
        self._sample_width = int(audio_cfg.get("sample_width", 2))
        self._chunk_frames = int(audio_cfg.get("chunk_frames", 1024))

        # Wake-word config is preserved but the detector is not started by default.
        self._phrase = wake_cfg.get("phrase", "Hey Ma9ic")
        self._sensitivity = float(wake_cfg.get("sensitivity", 0.5))
        self._engine_spec = wake_cfg.get("engine", "energy")
        self._wake_model_path = str(wake_cfg.get("model_path", ""))
        self._wake_threshold = float(wake_cfg.get("threshold", 0.5))
        self._cooldown = float(wake_cfg.get("cooldown_seconds", 3.0))

        self._start_muted = bool(mute_cfg.get("start_muted", False))

        self._notify = bool(ui_cfg.get("notify", True))
        self._urgency = ui_cfg.get("urgency", "normal")

        # Single-instance microphone lock (only one Ma9icVoice owns the mic).
        self._lock_file: Optional[str] = None
        self._lock_fd: Optional[int] = None

        # Callbacks exposed so UI/service layers can react.
        self.on_wake: Optional[Callable[[str], None]] = None
        self.on_mute_change: Optional[Callable[[bool], None]] = None
        self.on_error: Optional[Callable[[Exception], None]] = None

    # ------------------------------------------------------------------ #
    # Config / logging
    # ------------------------------------------------------------------ #
    @staticmethod
    def _load_config(path: str = "config/config.toml") -> dict:
        path = Path(path)
        if not path.exists():
            logging.getLogger("ma9ic.service").warning(
                "config file %s not found; using defaults", path
            )
            return {}
        with path.open("rb") as fh:
            return tomllib.load(fh)

    @classmethod
    def setup_logging(cls, config_path: str = "config/config.toml") -> None:
        """Configure logging from the config file (call once before start)."""
        instance = cls(config_path)
        log_cfg = instance.config.get("logging", {})
        level_name = str(log_cfg.get("level", "INFO")).upper()
        level = getattr(logging, level_name, logging.INFO)

        handlers = []
        if log_cfg.get("stdout", True):
            handlers.append(logging.StreamHandler())

        log_dir = Path(log_cfg.get("dir", "logs"))
        if log_dir:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "ma9ic_voice.log"
            from logging.handlers import RotatingFileHandler

            handlers.append(
                RotatingFileHandler(
                    log_file,
                    maxBytes=int(log_cfg.get("max_bytes", 1048576)),
                    backupCount=int(log_cfg.get("backup_count", 3)),
                )
            )

        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            handlers=handlers,
            force=True,
        )
        logging.getLogger("ma9ic").info("Logging initialised (level=%s)", level_name)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        """Start the service and arm the Ctrl+M hotkey.

        No microphone is opened and no wake-word detector is started here.
        The microphone is initialised only when recording is requested.
        """
        with self._lock:
            if self._running.is_set():
                logger.warning("VoiceService already running")
                return
            self._stopping.clear()
            self._running.set()

        # Status indicator (shows the service is ready but not recording).
        self._notifier = Notifier(enabled=self._notify, urgency=self._urgency)
        self._indicator = StatusIndicator(
            backends=("desktop", "file"),
            status_file="logs/mic_status.txt",
            notifier=self._notifier,
        )
        self._indicator.set("idle", "Ready — press Ctrl+M to record")

        # Command socket for the native Omarchy/Hyprland CTRL + M keybinding.
        # No microphone is opened and no wake-word detector is started here.
        self._start_command_socket()

        logger.info("VoiceService started (ready for CTRL + M activation)")

    def stop(self) -> None:
        """Stop everything and release the microphone. Idempotent."""
        self._stop_command_socket()

        # Finish any in-progress recording and release the microphone.
        with self._recording_lock:
            if self._recording:
                self._recording = False
                self._stop_record.set()
                record_thread = self._record_thread
                self._record_thread = None
            else:
                record_thread = None
        if record_thread is not None:
            record_thread.join(timeout=6.0)
        self._release_mic()

        with self._lock:
            self._running.clear()
            self._stopping.set()

        if self._indicator is not None:
            self._indicator.set("idle", "Service stopped")
            self._indicator = None
        self._notifier = None
        self._release_mic_lock()
        logger.info("VoiceService stopped")

    # ------------------------------------------------------------------ #
    # Command socket (native Omarchy/Hyprland CTRL + M activation)
    # ------------------------------------------------------------------ #
    def _start_command_socket(self) -> None:
        """Listen on a UNIX socket for ``toggle``/``status`` commands.

        The Hyprland CTRL + M keybinding runs ``ma9ic-voice toggle``, which
        connects here. The socket lives only while the service runs and is
        unlinked on shutdown, so there are no stale sockets after a crash.
        """
        if self._command_server is not None:
            logger.warning("command socket already armed")
            return
        log_dir = Path("logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        sock_path = self._command_socket_path
        if sock_path.exists():
            try:
                sock_path.unlink()
            except OSError as exc:
                logger.warning("could not remove stale command socket: %s", exc)

        try:
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(sock_path))
            server.listen(4)
            server.settimeout(0.5)
        except OSError as exc:
            logger.error("could not bind command socket: %s", exc)
            return

        self._command_server = server
        self._command_running.set()
        self._command_thread = threading.Thread(
            target=self._command_loop, name="ma9ic-command", daemon=True
        )
        self._command_thread.start()
        logger.info("Command socket armed: %s", sock_path)

    def _stop_command_socket(self) -> None:
        """Stop the command socket listener (idempotent)."""
        self._command_running.clear()
        server = self._command_server
        self._command_server = None
        if server is not None:
            try:
                server.close()
            except OSError as exc:  # pragma: no cover - defensive
                logger.warning("error closing command socket: %s", exc)
        thread = self._command_thread
        self._command_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
            if thread.is_alive():  # pragma: no cover - defensive
                logger.warning("command socket thread did not exit after shutdown")
        try:
            self._command_socket_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - defensive
            pass

    def _command_loop(self) -> None:
        """Accept connections and run the requested command."""
        server = self._command_server
        if server is None:
            return
        while self._command_running.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    data = conn.recv(4096).decode(errors="replace").strip()
                except OSError:
                    continue
                response = self._handle_command(data)
                try:
                    conn.sendall(response.encode())
                except OSError:  # pragma: no cover - defensive
                    pass

    def _handle_command(self, command: str) -> str:
        """Run a single command received over the command socket."""
        if command == "toggle":
            try:
                self.toggle_recording()
                return "ok toggled"
            except Exception as exc:  # pragma: no cover - never crash the listener
                logger.exception("toggle command failed")
                return f"error {exc}"
        if command == "status":
            return "ok recording" if self.is_recording else "ok idle"
        return "error unknown command"

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #
    def is_muted(self) -> bool:
        # Wake detection is disabled by default, so there is nothing to mute.
        return False

    def mute(self) -> None:
        """Mute (no-op while wake detection is disabled by default)."""
        self._set_muted(True)

    def unmute(self) -> None:
        """Unmute (no-op while wake detection is disabled by default)."""
        self._set_muted(False)

    def toggle_mute(self) -> bool:
        """Toggle mute state. Returns the new muted state."""
        if self.is_muted():
            self.unmute()
            return False
        self.mute()
        return True

    @property
    def is_recording(self) -> bool:
        """Whether a manual (Ctrl+M) recording is in progress."""
        with self._recording_lock:
            return self._recording

    def _set_muted(self, muted: bool) -> None:
        if self._indicator is not None:
            self._indicator.set("muted" if muted else "idle", "")
        if self.on_mute_change is not None:
            try:
                self.on_mute_change(muted)
            except Exception as exc:  # pragma: no cover - defensive
                logger.error("on_mute_change callback raised: %s", exc)
        if self._notifier is not None:
            if muted:
                self._notifier.mic_muted()
            else:
                self._notifier.mic_unmuted()

    # ------------------------------------------------------------------ #
    # Single-instance microphone lock
    # ------------------------------------------------------------------ #
    def _acquire_mic_lock(self) -> None:
        """Ensure only one Ma9icVoice instance owns the microphone.

        Uses a flock() on a PID lock file under ``logs/``. Kernel releases the
        lock automatically when this process exits, so there are no stale
        locks after a crash.
        """
        log_dir = Path("logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        lock_path = log_dir / "ma9ic_voice.lock"

        try:
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            logger.error("could not create microphone lock file: %s", exc)
            raise

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # Another instance holds the lock.
            try:
                holder_pid = os.read(fd, 64).decode().strip()
            except OSError:
                holder_pid = "unknown"
            os.close(fd)
            logger.error(
                "microphone is already owned by another Ma9icVoice instance (PID %s). "
                "Refusing to start a second instance.",
                holder_pid,
            )
            raise RuntimeError(
                f"another Ma9icVoice instance holds the microphone lock (PID {holder_pid})"
            )

        # Record our PID in the lock file for diagnostics.
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode())
        except OSError as exc:
            logger.warning("could not write PID to microphone lock: %s", exc)

        self._lock_fd = fd
        self._lock_file = str(lock_path)
        logger.debug("microphone lock acquired: %s (PID %d)", lock_path, os.getpid())

    def _release_mic_lock(self) -> None:
        """Release the microphone lock (idempotent)."""
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                os.close(self._lock_fd)
            except OSError as exc:  # pragma: no cover - defensive
                logger.warning("error releasing microphone lock: %s", exc)
            self._lock_fd = None
        if self._lock_file is not None:
            try:
                os.unlink(self._lock_file)
            except OSError:  # pragma: no cover - defensive
                pass
            self._lock_file = None

    # ------------------------------------------------------------------ #
    # Manual (Ctrl+M) voice activation
    # ------------------------------------------------------------------ #
    def toggle_recording(self) -> None:
        """Start or stop manual voice recording (Ctrl+M toggle).

        Safe to call from any thread (including the hotkey listener thread).
        Pressing Ctrl+M once starts recording; pressing it again stops
        recording and submits the captured audio through the speech -> AI ->
        TTS pipeline. Multiple simultaneous recording sessions are prevented.
        """
        with self._recording_lock:
            if self._recording:
                # Stop recording: signal the capture loop to finish.
                self._recording = False
                self._stop_record.set()
                record_thread = self._record_thread
                self._record_thread = None
            else:
                # Start recording.
                if self._recording:
                    return
                self._recording = True
                self._stop_record.clear()
                self._captured_audio = b""
                record_thread = None
                thread = threading.Thread(
                    target=self._capture_loop, name="ma9ic-record", daemon=True
                )
                self._record_thread = thread
                thread.start()

        # Outside the lock: if we just stopped, wait for capture to finish
        # and then submit the captured audio through the AI pipeline.
        if record_thread is not None:
            record_thread.join(timeout=30.0)
            self._submit_captured()

    def _capture_loop(self) -> None:
        """Capture microphone audio until recording is stopped."""
        try:
            self._start_recording_mic()
        except Exception as exc:  # mic unavailable: report, release, and bail out
            logger.error("failed to start microphone for recording: %s", exc)
            self._notify_error("microphone unavailable")
            self._stop_recording_mic()  # release mic + lock even on start failure
            with self._recording_lock:
                self._recording = False
            return

        try:
            while True:
                with self._recording_lock:
                    recording = self._recording
                    stop = self._stop_record.is_set()
                if not recording or stop:
                    break
                chunk = self._mic.read_chunk(block=True, timeout=0.5)
                if chunk is None:
                    continue
                with self._recording_lock:
                    self._captured_audio += chunk
        except MicrophoneError as exc:
            logger.error("microphone error during recording: %s", exc)
            self._notify_error(f"microphone: {exc}")
        except OSError as exc:
            # Microphone disconnected mid-recording: never crash.
            logger.error("microphone disconnected during recording: %s", exc)
            self._notify_error("microphone disconnected")
        finally:
            self._stop_recording_mic()
            with self._recording_lock:
                self._recording = False

    def _start_recording_mic(self) -> None:
        """Open the microphone for a manual recording (initialised on request)."""
        self._acquire_mic_lock()
        self._mic = MicrophoneMonitor(
            device=self._device,
            sample_rate=self._sample_rate,
            channels=self._channels,
            sample_width=self._sample_width,
            chunk_frames=self._chunk_frames,
            on_error=self._on_mic_error,
        )
        self._mic.start()
        if self._indicator is not None:
            self._indicator.set("listening", "Microphone on — speak now")
        if self._notifier is not None:
            self._notifier.status("Recording — speak now")
        logger.info("Manual recording started")

    def _stop_recording_mic(self) -> None:
        """Close the microphone after a recording and release its resources."""
        self._release_mic()
        self._release_mic_lock()
        if self._indicator is not None:
            self._indicator.set("idle", "Microphone active")
        logger.info("Manual recording stopped; microphone released")

    def _release_mic(self) -> None:
        """Stop and drop the microphone handle (idempotent)."""
        if self._mic is not None:
            self._mic.stop()
            self._mic = None

    def _notify_error(self, message: str) -> None:
        if self._indicator is not None:
            self._indicator.set("error", message)
        if self._notifier is not None:
            self._notifier.error(message)

    def _submit_captured(self) -> None:
        """Transcribe the captured audio and run it through AI + TTS."""
        with self._recording_lock:
            audio = bytes(self._captured_audio)
            self._captured_audio = b""

        if not audio:
            logger.info("Manual recording was empty; nothing to submit")
            if self._indicator is not None:
                self._indicator.set("idle", "Recording was empty")
            return

        try:
            from speech.stub import SpeechRecognizer
            from ai.stub import Assistant
            from tts.stub import TTS

            recognizer = SpeechRecognizer()
            try:
                if self._indicator is not None:
                    self._indicator.set("processing", "Transcribing…")
                text = recognizer.transcribe(audio)
            finally:
                recognizer.close()

            if not text:
                logger.info("Speech recognition returned empty text; nothing to submit")
                if self._indicator is not None:
                    self._indicator.set("idle", "No speech recognised")
                return

            assistant = Assistant()
            try:
                if self._indicator is not None:
                    self._indicator.set("processing", "Thinking…")
                response = assistant.handle(text)
            finally:
                assistant.close()

            if self._indicator is not None:
                self._indicator.set("speaking", "Speaking response…")
            tts = TTS()
            try:
                tts.speak(response)
            finally:
                tts.close()

            logger.info("Manual voice input handled: %r -> %r", text, response)
        except Exception as exc:  # pragma: no cover - defensive: never crash on input
            logger.exception("failed to process manual voice input: %s", exc)
            if self._indicator is not None:
                self._indicator.set("error", str(exc))
            if self._notifier is not None:
                self._notifier.error(f"voice input: {exc}")

    # ------------------------------------------------------------------ #
    # Callbacks
    # ------------------------------------------------------------------ #
    def _on_wake_detected(self, phrase: str) -> None:
        # Wake-word detection is disabled by default; this callback is kept
        # for possible future use and is not wired to the runtime.
        logger.info("Wake phrase detected: %s", phrase)

    def _on_mic_error(self, exc: Exception) -> None:
        logger.error("microphone error: %s", exc)
        if self.is_recording:
            # Microphone died while recording: stop the capture cleanly so it
            # exits its read loop instead of blocking forever.
            self._stop_record.set()
        if self._indicator is not None:
            self._indicator.set("error", str(exc))
        if self._notifier is not None:
            self._notifier.error(f"microphone: {exc}")
        if self.on_error is not None:
            try:
                self.on_error(exc)
            except Exception as cb_exc:  # pragma: no cover - defensive
                logger.error("on_error callback raised: %s", cb_exc)

    # ------------------------------------------------------------------ #
    # Signal-driven graceful shutdown
    # ------------------------------------------------------------------ #
    def install_signal_handlers(self) -> None:
        """Install SIGTERM/SIGINT handlers that shut the service down cleanly."""

        def _handler(signum, frame):
            logger.info("Received signal %s; shutting down gracefully", signum)
            self.stop()

        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)
