"""Tests for voice/mic_monitor.py.

A fake ``arecord`` is placed first on ``PATH`` so no real microphone, sound
card, or third-party audio library is needed.
"""

from __future__ import annotations

import io
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from service.voice_service import VoiceService  # noqa: E402
from voice.mic_monitor import MicrophoneError, MicrophoneMonitor  # noqa: E402

# Fake arecord: honours ARECORD_CHUNKS / ARECORD_BLOCK / ARECORD_EXIT_CODE /
# ARECORD_STDERR from the environment, writes S16_LE silence frames to stdout.
DUMMY_ARECORD = r"""#!/usr/bin/env python3
import os
import signal
import sys
import time

chunks = int(os.environ.get("ARECORD_CHUNKS", "0"))
block = os.environ.get("ARECORD_BLOCK") == "1"
stderr = os.environ.get("ARECORD_STDERR", "")
exit_code = int(os.environ.get("ARECORD_EXIT_CODE", "0"))

if stderr:
    sys.stderr.write(stderr)
    sys.stderr.flush()

if block:
    # Never produce audio and never exit on our own; the parent is expected
    # to terminate us (SIGTERM) to shut down cleanly.
    signal.pause()
    sys.exit(exit_code)

frame = b"\x00\x00" * 64  # 64 frames of S16_LE silence
for _ in range(chunks):
    sys.stdout.buffer.write(frame)
    sys.stdout.buffer.flush()
    time.sleep(0.01)
sys.exit(exit_code)
"""


class MicrophoneMonitorTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.mkdtemp(prefix="ma9ic-voice-test-")
        dummy_path = os.path.join(self._tmp_dir, "arecord")
        with open(dummy_path, "w", encoding="utf-8") as fh:
            fh.write(DUMMY_ARECORD)
        os.chmod(dummy_path, 0o755)
        self._old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = self._tmp_dir + os.pathsep + self._old_path
        self._env_keys = []
        self._mics = []

    def tearDown(self):
        for mic in self._mics:
            try:
                mic.stop()
            except Exception:  # pragma: no cover - best effort cleanup
                pass
        os.environ["PATH"] = self._old_path
        for key in self._env_keys:
            os.environ.pop(key, None)
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def _set_env(self, key, value):
        os.environ[key] = str(value)
        self._env_keys.append(key)

    def _make_mic(self, chunk_frames=64, on_error=None, **kwargs):
        mic = MicrophoneMonitor(chunk_frames=chunk_frames, on_error=on_error, **kwargs)
        self._mics.append(mic)
        return mic

    def _wait_for(self, condition, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return condition()

    # ------------------------------------------------------------------ #
    # Startup / format
    # ------------------------------------------------------------------ #
    def test_start_stop_and_read_chunks(self):
        errors = []
        mic = self._make_mic(chunk_frames=64, on_error=errors.append)
        self._set_env("ARECORD_CHUNKS", 10)
        mic.start()
        self.assertTrue(mic.is_running())

        chunks = []
        while True:
            chunk = mic.read_chunk(block=True, timeout=5.0)
            if chunk is None:
                break
            self.assertEqual(len(chunk), 64 * 2)  # S16_LE mono: 2 bytes/frame
            chunks.append(chunk)

        self.assertEqual(len(chunks), 10)
        self.assertTrue(self._wait_for(lambda: not mic.is_running(), timeout=5.0))
        self.assertEqual(mic.exit_code, 0)
        self.assertEqual(mic.stderr, "")
        self.assertFalse(errors, f"unexpected errors: {errors}")

        # Stopping an already-stopped monitor must be safe.
        mic.stop()
        self.assertFalse(mic.is_running())

    def test_spawn_command_preserves_16khz_mono_pcm_format(self):
        captured = {}

        class FakeProc:
            stdout = io.BytesIO(b"")
            stderr = io.BytesIO(b"")

            def terminate(self):
                pass

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 0

        def flag(cmd, name):
            return cmd[cmd.index(name) + 1]

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = list(cmd)
            return FakeProc()

        with patch("voice.mic_monitor.subprocess.Popen", side_effect=fake_popen):
            mic = self._make_mic(
                device="default",
                sample_rate=16000,
                channels=1,
                sample_width=2,
                chunk_frames=1024,
            )
            mic.start()
            mic.stop()

        cmd = captured["cmd"]
        self.assertEqual(cmd[0], "arecord")
        self.assertEqual(flag(cmd, "-t"), "raw")
        self.assertEqual(flag(cmd, "-f"), "S16_LE")
        self.assertEqual(flag(cmd, "-r"), "16000")
        self.assertEqual(flag(cmd, "-c"), "1")
        self.assertEqual(flag(cmd, "-D"), "default")

    # ------------------------------------------------------------------ #
    # Failure reporting (exit code + ALSA stderr, exactly once)
    # ------------------------------------------------------------------ #
    def test_unexpected_exit_reports_exit_code_and_stderr_once(self):
        errors = []
        mic = self._make_mic(chunk_frames=64, on_error=errors.append)
        self._set_env("ARECORD_CHUNKS", 0)
        self._set_env("ARECORD_EXIT_CODE", 1)
        self._set_env(
            "ARECORD_STDERR", "arecord: main:830: audio open error: Device or resource busy\n"
        )
        mic.start()

        self.assertTrue(self._wait_for(lambda: len(errors) >= 1, timeout=5.0))
        self.assertTrue(self._wait_for(lambda: not mic.is_running(), timeout=5.0))

        # Reported exactly once: no silent restart, no repeated callbacks.
        self.assertEqual(len(errors), 1)
        exc = errors[0]
        self.assertIsInstance(exc, MicrophoneError)
        self.assertIn("exit code 1", str(exc))

        self.assertEqual(mic.exit_code, 1)
        self.assertIn("Device or resource busy", mic.stderr)

        # No further chunks after failure.
        self.assertIsNone(mic.read_chunk(block=True, timeout=1.0))
        time.sleep(0.3)
        self.assertEqual(len(errors), 1)

    # ------------------------------------------------------------------ #
    # Shutdown
    # ------------------------------------------------------------------ #
    def test_stop_unblocks_reader_terminating_arecord_first(self):
        errors = []
        mic = self._make_mic(chunk_frames=64, on_error=errors.append)
        self._set_env("ARECORD_BLOCK", 1)
        mic.start()

        # The reader is blocked on stdout.read() with no data arriving.
        self.assertIsNone(mic.read_chunk(block=True, timeout=1.0))

        start = time.monotonic()
        mic.stop()
        elapsed = time.monotonic() - start

        self.assertLess(elapsed, 3.0, "stop() must not wait out the join timeout")
        self.assertFalse(mic.is_running())
        self.assertFalse(mic._stream_thread.is_alive())
        self.assertFalse(errors)

    def test_sigint_handler_is_never_overridden(self):
        original = signal.getsignal(signal.SIGINT)
        try:
            mic = self._make_mic(chunk_frames=64)
            self._set_env("ARECORD_CHUNKS", 3)
            mic.start()
            for _ in range(3):
                self.assertIsNotNone(mic.read_chunk(block=True, timeout=5.0))
            mic.stop()
        finally:
            signal.signal(signal.SIGINT, original)

        self.assertIs(signal.getsignal(signal.SIGINT), original)
        self.assertIsNot(signal.getsignal(signal.SIGINT), signal.SIG_IGN)

    # ------------------------------------------------------------------ #
    # Service layer: mic errors must not crash the application
    # ------------------------------------------------------------------ #
    def test_mic_error_is_handled_without_crashing(self):
        service = VoiceService(config_path="config/config.toml")
        try:
            service._on_mic_error(MicrophoneError("microphone failed"))
        finally:
            # VoiceService.__init__ touches no subsystems, nothing to close.
            pass

    def test_mic_error_updates_status_notifier_and_callback(self):
        service = VoiceService(config_path="config/config.toml")
        events = []
        captured = []
        service._indicator = SimpleNamespace(
            set=lambda status, message: events.append(("indicator", status, message))
        )
        service._notifier = SimpleNamespace(
            error=lambda message: events.append(("notifier", message))
        )
        service.on_error = captured.append

        exc = MicrophoneError("boom")
        service._on_mic_error(exc)

        self.assertIn(("indicator", "error", "boom"), events)
        self.assertIn(("notifier", "microphone: boom"), events)
        self.assertEqual(len(captured), 1)
        self.assertIs(captured[0], exc)

    def test_install_signal_handlers_owns_sigint(self):
        service = VoiceService(config_path="config/config.toml")
        original = signal.getsignal(signal.SIGINT)
        try:
            service.install_signal_handlers()
            handler = signal.getsignal(signal.SIGINT)
            self.assertIsNot(handler, signal.SIG_IGN)
            self.assertIsNot(handler, signal.default_int_handler)
            # Invoking the handler must shut the service down, not crash.
            handler(signal.SIGINT, None)
        finally:
            signal.signal(signal.SIGINT, original)
        self.assertFalse(service._running.is_set())

    def test_start_does_not_open_microphone(self):
        """The service starts without opening the microphone.

        The microphone is opened only when recording is requested, so
        service.start() must not construct or start a MicrophoneMonitor.
        """
        service = VoiceService(config_path="config/config.toml")
        with patch("service.voice_service.MicrophoneMonitor") as mock_mic:
            service.start()
            # MicrophoneMonitor must not be constructed at service start.
            mock_mic.assert_not_called()
            self.assertTrue(service._running.is_set())
            self.assertIsNone(service._mic)
        service.stop()
        self.assertFalse(service._running.is_set())

    # ------------------------------------------------------------------ #
    # openWakeWord engine tests
    # ------------------------------------------------------------------ #
    def test_openwakeword_engine_falls_back_when_no_model(self):
        """With no model_path, OpenWakeWordEngine falls back to EnergyEngine."""
        from wakeword.openwakeword_engine import OpenWakeWordEngine

        engine = OpenWakeWordEngine(
            phrase="Hey Ma9ic",
            sensitivity=0.5,
            sample_rate=16000,
            model_path="",
        )
        self.assertEqual(engine.engine_name, "energy-fallback")
        self.assertTrue(engine.is_ready)
        # Silence must not trigger a detection.
        silence = b"\x00\x00" * 1024
        self.assertFalse(engine.process(silence))
        self.assertFalse(engine.detected)
        engine.close()

    def test_openwakeword_engine_loads_builtin_model(self):
        """With a real .onnx model, OpenWakeWordEngine uses openWakeWord."""
        from wakeword.openwakeword_engine import OpenWakeWordEngine

        import glob

        models = glob.glob(
            "/home/ma9ic/Ma9icVoice/.venv/lib/python3.14/site-packages/openwakeword"
            "/resources/models/hey_mycroft_v0.1.onnx"
        )
        if not models:
            self.skipTest("optional OpenWakeWord model is not installed")
        engine = OpenWakeWordEngine(
            phrase="Hey Ma9ic",
            sensitivity=0.5,
            sample_rate=16000,
            model_path=models[0],
        )
        self.assertEqual(engine.engine_name, "openwakeword")
        self.assertTrue(engine.is_ready)
        # A loud tone should raise confidence but may not cross threshold;
        # the key assertion is that inference runs without error.
        import numpy as np

        tone = (
            np.sin(2 * np.pi * 440 * np.arange(16000) / 16000) * 10000
        ).astype("<i2").tobytes()
        engine.process(tone)  # must not raise
        engine.close()

    def test_openwakeword_engine_missing_model_falls_back(self):
        """A nonexistent model path falls back to EnergyEngine with a warning."""
        from wakeword.openwakeword_engine import OpenWakeWordEngine

        engine = OpenWakeWordEngine(
            phrase="Hey Ma9ic",
            sensitivity=0.5,
            sample_rate=16000,
            model_path="/nonexistent/hey_ma9ic.onnx",
        )
        self.assertEqual(engine.engine_name, "energy-fallback")
        self.assertTrue(engine.is_ready)
        engine.close()

    def test_wake_detector_passes_model_path_to_engine(self):
        """WakeDetector forwards model_path/threshold to load_engine."""
        from wakeword.detector import WakeDetector

        import glob

        models = glob.glob(
            "/home/ma9ic/Ma9icVoice/.venv/lib/python3.14/site-packages/openwakeword"
            "/resources/models/hey_mycroft_v0.1.onnx"
        )
        if not models:
            self.skipTest("optional OpenWakeWord model is not installed")
        detector = WakeDetector(
            phrase="Hey Ma9ic",
            sensitivity=0.5,
            sample_rate=16000,
            engine_spec="wakeword.openwakeword_engine:OpenWakeWordEngine",
            cooldown_seconds=3.0,
            model_path=models[0],
            threshold=0.5,
        )
        self.assertEqual(detector.engine_name, "OpenWakeWordEngine")
        self.assertTrue(detector.is_ready)
        # Silence must not false-trigger.
        silence = b"\x00\x00" * 1024
        self.assertFalse(detector.process(silence))

    def test_wake_detector_defaults_to_energy_engine(self):
        """Without openWakeWord config, WakeDetector uses EnergyEngine."""
        from wakeword.detector import WakeDetector

        detector = WakeDetector(
            phrase="Hey Ma9ic",
            sensitivity=0.5,
            sample_rate=16000,
            engine_spec="energy",
            cooldown_seconds=3.0,
        )
        self.assertEqual(detector.engine_name, "EnergyEngine")
        self.assertTrue(detector.is_ready)


if __name__ == "__main__":
    unittest.main()
