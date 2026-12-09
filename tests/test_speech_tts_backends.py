import unittest
from unittest.mock import patch, Mock
from speech.recognizer import SpeechRecognizer, SpeechRecognitionError
from tts.speaker import TTS, TTSError


class SpeechBackendTests(unittest.TestCase):
    def test_empty_audio_returns_empty_without_model(self):
        self.assertEqual(SpeechRecognizer().transcribe(b""), "")

    @patch("speech.recognizer.shutil.which", return_value=None)
    def test_missing_whisper_cli_is_explained(self, _which):
        with self.assertRaisesRegex(SpeechRecognitionError, "not found"):
            SpeechRecognizer().transcribe(b"\\x00\\x00" * 100)

    @patch("speech.recognizer.shutil.which", return_value="/usr/bin/whisper-cli")
    def test_missing_model_is_explained(self, _which):
        with self.assertRaisesRegex(SpeechRecognitionError, "model not found"):
            SpeechRecognizer().transcribe(b"\\x00\\x00" * 100)

    def test_tts_empty_text_is_noop(self):
        TTS().speak("  ")

    @patch("tts.speaker.shutil.which", return_value=None)
    def test_missing_tts_is_explained(self, _which):
        with self.assertRaises(TTSError):
            TTS().speak("hello")


if __name__ == "__main__":
    unittest.main()
