"""Continuous microphone monitoring.

Captures raw PCM audio from the system microphone using ``arecord`` (ALSA),
which is already present and working on this machine. The stream is read in
small chunks so the rest of Ma9ic Voice can process audio in real time without
blocking.

No third-party audio libraries (PyAudio, sounddevice, numpy, ...) are used,
keeping RAM usage low and avoiding any new installation.
"""

from __future__ import annotations

import logging
import subprocess
import threading
from typing import Callable, Optional

logger = logging.getLogger("ma9ic.voice.mic_monitor")


class MicrophoneError(RuntimeError):
    """Raised when the microphone cannot be opened or read."""


class MicrophoneMonitor:
    """Continuously capture microphone audio and feed chunks to a callback.

    Parameters
    ----------
    device:
        ALSA device string passed to ``arecord -D``. Empty string = default.
    sample_rate, channels, sample_width:
        PCM format. ``arecord`` is told to produce S16_LE (sample_width=2).
    chunk_frames:
        Number of frames per chunk returned by :meth:`read_chunk`.
    on_error:
        Optional callback invoked with an exception when a read error occurs.

    Attributes
    ----------
    exit_code:
        ``arecord``'s exit code once the process has finished, or ``None``
        until it has been captured.
    stderr:
        Text captured from ``arecord``'s stderr (e.g. ALSA errors) once the
        process has finished.
    """

    def __init__(
        self,
        device: str = "default",
        sample_rate: int = 16000,
        channels: int = 1,
        sample_width: int = 2,
        chunk_frames: int = 1024,
        on_error: Optional[Callable[[Exception], None]] = None,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.channels = channels
        self.sample_width = sample_width
        self.chunk_frames = chunk_frames
        self.on_error = on_error

        self._proc: Optional[subprocess.Popen] = None
        self._stream_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._running = False
        self._lock = threading.Lock()
        self._latest_chunk: Optional[bytes] = None
        self._chunk_ready = threading.Event()
        self._exit_code: Optional[int] = None
        self._stderr: str = ""

        # Bytes per frame (sample_width * channels).
        self._bytes_per_frame = self.sample_width * self.channels
        self._chunk_bytes = self.chunk_frames * self._bytes_per_frame

    @property
    def exit_code(self) -> Optional[int]:
        with self._lock:
            return self._exit_code

    @property
    def stderr(self) -> str:
        with self._lock:
            return self._stderr

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        """Open the microphone and begin capturing in a background thread."""
        with self._lock:
            if self._running:
                logger.warning("MicrophoneMonitor already running")
                return

            self._stop.clear()
            self._exit_code = None
            self._stderr = ""
            self._proc = self._spawn_arecord()
            self._stream_thread = threading.Thread(
                target=self._read_loop, name="ma9ic-mic-reader", daemon=True
            )
            self._stream_thread.start()
            self._running = True
            logger.info(
                "Microphone started: device=%s rate=%d ch=%d width=%d chunk=%d frames",
                self.device or "default",
                self.sample_rate,
                self.channels,
                self.sample_width,
                self.chunk_frames,
            )

    def stop(self) -> None:
        """Stop capturing and close the microphone.

        ``arecord`` is terminated *before* the reader thread is joined, so a
        reader blocked on ``stdout.read()`` is unblocked by the closed pipe
        instead of waiting out the join timeout.
        """
        with self._lock:
            if not self._running:
                return
            self._running = False
            self._stop.set()
            proc = self._proc
            self._proc = None

        exit_code, stderr = self._close_proc(proc)
        if exit_code is not None:
            with self._lock:
                if self._exit_code is None:
                    self._exit_code = exit_code
                if stderr and not self._stderr:
                    self._stderr = stderr

        if self._stream_thread is not None and self._stream_thread is not threading.current_thread():
            self._stream_thread.join(timeout=5.0)
            if self._stream_thread.is_alive():
                logger.warning("microphone reader thread did not exit after shutdown")

        logger.info("Microphone stopped")

    # ------------------------------------------------------------------ #
    # Reading
    # ------------------------------------------------------------------ #
    def read_chunk(self, block: bool = True, timeout: Optional[float] = None) -> Optional[bytes]:
        """Return the most recent PCM chunk, or ``None`` if none is available.

        Parameters
        ----------
        block:
            If True, wait until a chunk is available or the monitor stops.
        timeout:
            Maximum seconds to wait when ``block`` is True.
        """
        if block:
            got = self._chunk_ready.wait(timeout=timeout)
            if not got:
                return None
        else:
            if not self._chunk_ready.is_set():
                return None

        with self._lock:
            chunk = self._latest_chunk
            self._latest_chunk = None
            self._chunk_ready.clear()
            return chunk

    def is_running(self) -> bool:
        return self._running

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    def _spawn_arecord(self) -> subprocess.Popen:
        cmd = [
            "arecord",
            "-q",                      # quiet
            "-t", "raw",               # raw PCM, no WAV header
            "-f", f"S{self.sample_width * 8}_LE",
            "-r", str(self.sample_rate),
            "-c", str(self.channels),
        ]
        if self.device:
            cmd.extend(["-D", self.device])

        logger.debug("Launching arecord: %s", " ".join(cmd))
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except FileNotFoundError as exc:
            raise MicrophoneError("arecord is not installed on this system") from exc
        except OSError as exc:
            raise MicrophoneError(f"failed to launch arecord: {exc}") from exc

        if proc.stdout is None:
            proc.kill()
            raise MicrophoneError("arecord did not provide a stdout pipe")

        return proc

    def _close_proc(
        self, proc: Optional[subprocess.Popen]
    ) -> tuple[Optional[int], str]:
        """Terminate ``proc`` if needed, drain its stderr, return its exit code.

        Idempotent and safe to call from both :meth:`stop` and the reader
        thread's ``finally`` block. ALSA stderr and unexpected exit codes are
        logged only when the shutdown was *not* requested by :meth:`stop`, so
        an intentional shutdown is never mistaken for a microphone failure.
        """
        if proc is None:
            return None, ""

        # Wait for the process to exit first (we may have just signalled it),
        # then drain stderr now that the pipe is closed so the read cannot block.
        try:
            proc.terminate()
            try:
                exit_code = proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                logger.warning("arecord did not terminate on SIGTERM; killing")
                proc.kill()
                try:
                    exit_code = proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    logger.error("arecord could not be killed")
                    exit_code = None
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("error closing arecord: %s", exc)
            exit_code = None

        stderr = ""
        if proc.stderr is not None:
            try:
                stderr = proc.stderr.read().decode(errors="replace")
            except OSError as exc:
                logger.debug("could not read arecord stderr: %s", exc)

        return exit_code, stderr

    def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout

        leftover = bytearray()
        try:
            while not self._stop.is_set():
                chunk = stdout.read(self._chunk_bytes)
                if not chunk:
                    # arecord closed stdout: end of stream.
                    if self._stop.is_set():
                        break  # intentional shutdown
                    # Capture why arecord exited before shutdown state changes.
                    exit_code, stderr = self._close_proc(self._proc)
                    if self._stop.is_set():
                        break  # shutdown raced the error report
                    if exit_code == 0:
                        # arecord finished successfully: clean end of stream.
                        break
                    # Genuine microphone failure.
                    with self._lock:
                        self._exit_code = exit_code
                        self._stderr = stderr or ""
                    parts = ["microphone stream ended unexpectedly"]
                    if exit_code is not None:
                        parts.append(f"(exit code {exit_code})")
                    err = MicrophoneError(" ".join(parts))
                    self._report_error(err)
                    break

                # Short reads are accumulated so no audio is silently discarded
                # and the reader blocks on the pipe instead of tight-spinning.
                leftover.extend(chunk)
                while len(leftover) >= self._chunk_bytes:
                    full = bytes(leftover[: self._chunk_bytes])
                    del leftover[: self._chunk_bytes]
                    with self._lock:
                        self._latest_chunk = full
                    self._chunk_ready.set()
        except OSError as exc:
            if not self._stop.is_set():
                logger.error("microphone read error: %s", exc)
                self._report_error(exc)
        finally:
            self._chunk_ready.set()  # unblock any waiting reader
            exit_code, stderr = self._close_proc(self._proc)
            with self._lock:
                if self._exit_code is None:
                    self._exit_code = exit_code
                if stderr and not self._stderr:
                    self._stderr = stderr
                self._running = False
            if not self._stop.is_set():
                if exit_code not in (None, 0):
                    logger.error("arecord exited unexpectedly with code %s", exit_code)
                if stderr.strip():
                    logger.error("arecord stderr: %s", stderr.strip())

    def _report_error(self, exc: Exception) -> None:
        if self.on_error is not None:
            try:
                self.on_error(exc)
            except Exception as cb_exc:  # pragma: no cover - defensive
                logger.error("error callback raised: %s", cb_exc)

    # Context-manager sugar.
    def __enter__(self) -> "MicrophoneMonitor":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
