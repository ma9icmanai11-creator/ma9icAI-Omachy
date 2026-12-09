import unittest
from unittest.mock import patch, Mock

from ai.assistant import Assistant, AssistantError


class AssistantBackendTests(unittest.TestCase):
    @patch("ai.assistant.shutil.which", return_value="/usr/bin/opencode")
    @patch("ai.assistant.subprocess.run")
    def test_primary_model_success(self, run, _which):
        run.return_value = Mock(returncode=0, stdout="Hello there", stderr="")
        assistant = Assistant({"ai": {"primary_model": "opencode/deepseek-v4.1-flash-free"}})
        self.assertEqual(assistant.handle("hello"), "Hello there")
        self.assertIn("opencode/deepseek-v4.1-flash-free", run.call_args.args[0])
        self.assertIn("plan", run.call_args.args[0])

    @patch("ai.assistant.shutil.which", return_value="/usr/bin/opencode")
    @patch("ai.assistant.subprocess.run")
    def test_falls_back_to_secondary_model(self, run, _which):
        run.side_effect = [Mock(returncode=1, stdout="", stderr="rate limit"),
                           Mock(returncode=0, stdout="Backup reply", stderr="")]
        assistant = Assistant({"ai": {"secondary_model": "opencode/nemotron-3.5-super-vl-free"}})
        self.assertEqual(assistant.handle("hello"), "Backup reply")
        self.assertEqual(run.call_count, 2)

    @patch("ai.assistant.shutil.which", return_value=None)
    def test_missing_opencode_raises_clear_error(self, _which):
        assistant = Assistant()
        with self.assertRaises(AssistantError):
            assistant.handle("hello")

    @patch("ai.assistant.shutil.which", return_value="/usr/bin/opencode")
    @patch("ai.assistant.subprocess.run", side_effect=__import__("subprocess").TimeoutExpired("opencode", 1))
    def test_timeout_is_handled_as_backend_failure(self, _run, _which):
        assistant = Assistant({"ai": {"timeout_seconds": 1}})
        with self.assertRaises(AssistantError):
            assistant.handle("hello")


if __name__ == "__main__":
    unittest.main()
