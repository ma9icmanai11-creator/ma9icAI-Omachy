"""Tests for manual CTRL + M voice activation and recording state.

Covers:
* service.start() arms the command socket without opening the microphone.
* CTRL + M toggle starts / stops recording exactly once (no duplicate streams).
* The microphone is opened only while recording and released afterwards.
* Empty recordings are not submitted to the AI pipeline.
* Microphone errors (including mid-recording disconnect) are handled without
  crashing.
* The captured audio flows through the speech -> AI -> TTS pipeline.
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from service.voice_service import VoiceService  # noqa: E402
from voice.mic_monitor import MicrophoneError  # noqa: E402


def _wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def _send_command(command: str, sock_path: str, timeout: float = 5.0) -> str:
    """Send one command to the service's UNIX socket and return the reply."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(sock_path)
        s.sendall(command.encode())
        return s.recv(4096).decode(errors="replace").strip()


class ManualActivationTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.mkdtemp(prefix="ma9ic-voice-test-")
        self._old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = self._tmp_dir + os.pathsep + self._old_path
        self._services = []

    def tearDown(self):
        for service in self._services:
            try:
                service.stop()
            except Exception:  # pragma: no cover - best effort cleanup
                pass
        os.environ["PATH"] = self._old_path
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def _make_service(self):
        service = VoiceService(config_path="config/config.toml")
        self._services.append(service)
        return service

    # ------------------------------------------------------------------ #
    # Service start
    # ------------------------------------------------------------------ #
    def test_start_arms_command_socket_without_opening_microphone(self):
        service = self._make_service()
        with patch("service.voice_service.MicrophoneMonitor") as mock_mic:
            service.start()
            # MicrophoneMonitor must not be constructed at service start.
            mock_mic.assert_not_called()
            self.assertTrue(service._running.is_set())
            self.assertFalse(service.is_recording)
            # The CTRL + M command socket is live.
            self.assertTrue(service._command_socket_path.exists())
            self.assertIsNotNone(service._command_server)
        service.stop()
        self.assertFalse(service._command_socket_path.exists())

    def test_command_socket_toggle_starts_and_stops_recording(self):
        service = self._make_service()
        mock_mic = MagicMock()
        mock_mic.read_chunk.return_value = None
        with patch("service.voice_service.MicrophoneMonitor", return_value=mock_mic):
            service.start()
            try:
                sock_path = str(service._command_socket_path)
                # First CTRL + M: start recording.
                self.assertEqual(_send_command("toggle", sock_path), "ok toggled")
                self.assertTrue(_wait_for(lambda: mock_mic.start.called, timeout=5.0))
                self.assertTrue(service.is_recording)
                mock_mic.start.assert_called_once()
                # Second CTRL + M: stop recording and submit.
                self.assertEqual(_send_command("toggle", sock_path), "ok toggled")
                self.assertTrue(_wait_for(lambda: not service.is_recording, timeout=5.0))
                self.assertFalse(service.is_recording)
                mock_mic.stop.assert_called_once()
            finally:
                service.stop()

    # ------------------------------------------------------------------ #
    # Recording start / stop
    # ------------------------------------------------------------------ #
    def test_toggle_recording_starts_and_stops_once(self):
        service = self._make_service()
        mock_mic = MagicMock()
        mock_mic.read_chunk.return_value = None
        with patch("service.voice_service.MicrophoneMonitor", return_value=mock_mic):
            # First Ctrl+M: start recording.
            service.toggle_recording()
            self.assertTrue(_wait_for(lambda: service._mic is not None, timeout=5.0))
            self.assertTrue(service.is_recording)
            mock_mic.start.assert_called_once()

            # Second Ctrl+M: stop recording and submit.
            service.toggle_recording()
            self.assertFalse(service.is_recording)
            mock_mic.stop.assert_called_once()

    def test_no_duplicate_microphone_streams(self):
        service = self._make_service()
        with patch("service.voice_service.MicrophoneMonitor") as mock_mic_cls:
            mock_mic = MagicMock()
            mock_mic.read_chunk.return_value = None
            mock_mic_cls.return_value = mock_mic

            service.toggle_recording()  # start
            service.toggle_recording()  # stop + submit

            # Exactly one microphone constructed and started/stopped once.
            mock_mic_cls.assert_called_once()
            mock_mic.start.assert_called_once()
            mock_mic.stop.assert_called_once()

    # ------------------------------------------------------------------ #
    # Empty recordings
    # ------------------------------------------------------------------ #
    def test_empty_recording_submits_nothing(self):
        service = self._make_service()
        mock_mic = MagicMock()
        mock_mic.read_chunk.return_value = None
        with patch("service.voice_service.MicrophoneMonitor", return_value=mock_mic), \
                patch("speech.stub.SpeechRecognizer") as mock_sr:
            service.toggle_recording()
            service.toggle_recording()
        # No speech recognition for an empty recording.
        mock_sr.assert_not_called()

    # ------------------------------------------------------------------ #
    # Microphone errors (including disconnect) never crash
    # ------------------------------------------------------------------ #
    def test_mic_unavailable_at_record_start_handled_gracefully(self):
        service = self._make_service()
        mock_mic = MagicMock()
        mock_mic.start.side_effect = MicrophoneError("no soundcard available")
        # Keep the patch active for the whole capture (the capture thread
        # constructs MicrophoneMonitor asynchronously).
        patcher = patch("service.voice_service.MicrophoneMonitor", return_value=mock_mic)
        patcher.start()
        try:
            # Must not raise.
            service.toggle_recording()
            self.assertTrue(_wait_for(lambda: not service.is_recording, timeout=5.0))
        finally:
            patcher.stop()
        self.assertFalse(service.is_recording)

    def test_mic_error_during_recording_stops_cleanly(self):
        service = self._make_service()
        mock_mic = MagicMock()
        mock_mic.read_chunk.return_value = None
        # Keep the patch active for the whole capture (the capture thread
        # constructs MicrophoneMonitor asynchronously).
        patcher = patch("service.voice_service.MicrophoneMonitor", return_value=mock_mic)
        patcher.start()
        try:
            service.toggle_recording()
            self.assertTrue(service.is_recording)
            # Simulate a microphone error reported via the callback while recording.
            service._on_mic_error(MicrophoneError("stream ended unexpectedly"))
            self.assertTrue(_wait_for(lambda: mock_mic.stop.called, timeout=5.0))
        finally:
            patcher.stop()
        mock_mic.stop.assert_called()
        self.assertTrue(_wait_for(lambda: not service.is_recording, timeout=5.0))

    # ------------------------------------------------------------------ #
    # Pipeline wiring (speech -> AI -> TTS)
    # ------------------------------------------------------------------ #
    def test_captured_audio_flows_through_speech_ai_tts(self):
        service = self._make_service()
        mock_mic = MagicMock()
        mock_mic.read_chunk.return_value = b"\x00\x00"  # some captured audio
        with patch("service.voice_service.MicrophoneMonitor", return_value=mock_mic), \
                patch("speech.stub.SpeechRecognizer") as mock_sr, \
                patch("ai.stub.Assistant") as mock_assistant, \
                patch("tts.stub.TTS") as mock_tts:
            mock_sr.return_value.transcribe.return_value = "hello ma9ic"
            mock_assistant.return_value.handle.return_value = "Hello back!"

            service.toggle_recording()  # start capturing one chunk's worth
            # Let the capture loop grab a chunk, then stop.
            time.sleep(0.2)
            service.toggle_recording()  # stop + submit

        mock_sr.return_value.transcribe.assert_called_once()
        mock_assistant.return_value.handle.assert_called_once_with("hello ma9ic")
        mock_tts.return_value.speak.assert_called_once_with("Hello back!")


if __name__ == "__main__":
    unittest.main()
