"""Tests for desktop/control.py — native desktop control gated by policy.

subprocess is mocked so no real Hyprland window is moved, closed or launched.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from desktop.control import DesktopController
from desktop.policy import BlockedError, ConfirmationRequired, SafetyPolicy


def _completed(returncode=0, stdout="", stderr=""):
    proc = MagicMock()
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = stderr
    return proc


class DesktopControllerTestCase(unittest.TestCase):
    def setUp(self):
        self.policy = SafetyPolicy()

    # ------------------------------------------------------------------ #
    # Read-only inspection
    # ------------------------------------------------------------------ #
    @patch("desktop.control.subprocess.run")
    def test_list_windows_parses_hyprctl_json(self, mock_run):
        mock_run.return_value = _completed(
            0, '[{"class":"foot","title":"shell","address":"0x1"},{"class":"chrome","title":"web","address":"0x2"}]'
        )
        c = DesktopController(policy=self.policy)
        windows = c.list_windows()
        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[0]["class"], "foot")
        mock_run.assert_called_once_with(
            ["hyprctl", "-j", "clients"],
            capture_output=True,
            text=True,
            timeout=15.0,
        )

    @patch("desktop.control.subprocess.run")
    def test_list_windows_returns_empty_on_failure(self, mock_run):
        mock_run.return_value = _completed(1, "", "hyprctl error")
        c = DesktopController(policy=self.policy)
        self.assertEqual(c.list_windows(), [])

    @patch("desktop.control.subprocess.run")
    def test_focused_window(self, mock_run):
        mock_run.return_value = _completed(
            0, '{"class":"foot","title":"shell","address":"0x1"}'
        )
        c = DesktopController(policy=self.policy)
        win = c.focused_window()
        self.assertEqual(win["class"], "foot")

    @patch("desktop.control.subprocess.run")
    def test_inspect_screen_returns_summary(self, mock_run):
        # inspect_screen queries: workspaces, then monitors, then activewindow.
        mock_run.side_effect = [
            _completed(0, '[{"name":"1","windows":1}]', ""),
            _completed(0, '[{"name":"eDP-1","width":1920,"height":1080}]', ""),
            _completed(0, '{"class":"foot","address":"0x1"}', ""),
        ]
        c = DesktopController(policy=self.policy)
        info = c.inspect_screen()
        self.assertEqual(len(info["monitors"]), 1)
        self.assertEqual(info["monitors"][0]["name"], "eDP-1")
        self.assertEqual(info["focused_window"]["class"], "foot")

    # ------------------------------------------------------------------ #
    # Mutating actions require confirmation
    # ------------------------------------------------------------------ #
    @patch("desktop.control.subprocess.run")
    def test_launch_application_requires_confirmation(self, mock_run):
        c = DesktopController(policy=self.policy)
        with self.assertRaises(ConfirmationRequired):
            c.launch_application("terminal")
        mock_run.assert_not_called()

    @patch("desktop.control.subprocess.run")
    def test_launch_application_runs_launcher_when_confirmed(self, mock_run):
        mock_run.return_value = _completed(0, "", "")
        c = DesktopController(policy=self.policy)
        with patch.object(c, "_have", return_value=True):
            ok, msg = c.launch_application("terminal", confirmed=True)
        self.assertTrue(ok)
        self.assertIn("terminal", msg)
        mock_run.assert_called_once_with(
            ["omarchy", "launch", "terminal"],
            capture_output=True,
            text=True,
            timeout=15.0,
        )

    @patch("desktop.control.subprocess.run")
    def test_launch_application_dry_run_does_not_execute(self, mock_run):
        c = DesktopController(policy=self.policy, dry_run=True)
        with patch.object(c, "_have", return_value=True):
            ok, msg = c.launch_application("terminal", confirmed=True)
        self.assertTrue(ok)
        mock_run.assert_not_called()

    @patch("desktop.control.subprocess.run")
    def test_focus_window_requires_confirmation(self, mock_run):
        c = DesktopController(policy=self.policy)
        with self.assertRaises(ConfirmationRequired):
            c.focus_window("0x1")
        mock_run.assert_not_called()

    @patch("desktop.control.subprocess.run")
    def test_focus_window_runs_dispatch_when_confirmed(self, mock_run):
        mock_run.return_value = _completed(0, "", "")
        c = DesktopController(policy=self.policy)
        ok, _ = c.focus_window("0xabc", confirmed=True)
        self.assertTrue(ok)
        mock_run.assert_called_once_with(
            ["hyprctl", "dispatch", "focuswindow", "address:0xabc"],
            capture_output=True,
            text=True,
            timeout=15.0,
        )

    @patch("desktop.control.subprocess.run")
    def test_close_window_requires_confirmation(self, mock_run):
        c = DesktopController(policy=self.policy)
        with self.assertRaises(ConfirmationRequired):
            c.close_window("0x1")
        mock_run.assert_not_called()

    @patch("desktop.control.subprocess.run")
    def test_switch_workspace_requires_confirmation(self, mock_run):
        mock_run.return_value = _completed(0, "", "")
        c = DesktopController(policy=self.policy)
        ok, _ = c.switch_workspace("2", confirmed=True)
        self.assertTrue(ok)
        mock_run.assert_called_once_with(
            ["hyprctl", "dispatch", "workspace", "2"],
            capture_output=True,
            text=True,
            timeout=15.0,
        )

    @patch("desktop.control.subprocess.run")
    def test_move_to_workspace_requires_confirmation(self, mock_run):
        mock_run.return_value = _completed(0, "", "")
        c = DesktopController(policy=self.policy)
        ok, _ = c.move_to_workspace("0xabc", "3", confirmed=True)
        self.assertTrue(ok)
        mock_run.assert_called_once_with(
            ["hyprctl", "dispatch", "movetoworkspace", "3,address:0xabc"],
            capture_output=True,
            text=True,
            timeout=15.0,
        )

    @patch("desktop.control.subprocess.run")
    def test_type_text_requires_confirmation_and_wtype(self, mock_run):
        c = DesktopController(policy=self.policy)
        with self.assertRaises(ConfirmationRequired):
            c.type_text("hello")
        mock_run.assert_not_called()

    @patch("desktop.control.subprocess.run")
    def test_type_text_types_via_wtype_when_confirmed(self, mock_run):
        mock_run.return_value = _completed(0, "", "")
        c = DesktopController(policy=self.policy)
        with patch.object(c, "_have", return_value=True):
            ok, msg = c.type_text("hello terminal", confirmed=True)
        self.assertTrue(ok)
        self.assertIn("typed 14 characters", msg)
        mock_run.assert_called_once_with(
            ["wtype", "hello terminal"],
            capture_output=True,
            text=True,
            timeout=15.0,
        )

    @patch("desktop.control.subprocess.run")
    def test_type_text_reports_missing_wtype(self, mock_run):
        c = DesktopController(policy=self.policy)
        with patch.object(c, "_have", return_value=False):
            ok, msg = c.type_text("hello", confirmed=True)
        self.assertFalse(ok)
        self.assertIn("wtype", msg)
        mock_run.assert_not_called()

    # ------------------------------------------------------------------ #
    # Safety policy blocks dangerous / unconfirmed action paths
    # ------------------------------------------------------------------ #
    def test_controller_enforces_policy_for_mutating_actions(self):
        c = DesktopController(policy=self.policy)
        with self.assertRaises(ConfirmationRequired):
            c.close_window("0x1")
        # confirmation allows the policy check to proceed (subprocess then runs)
        with self.assertRaises(ConfirmationRequired):
            c.switch_workspace("9")

    def test_controller_rejects_unsafe_policy(self):
        # A policy that blocks everything should make mutating actions raise BlockedError.
        strict = SafetyPolicy()
        # Monkeypatch classify to block launch.
        strict.classify_action = lambda action: "block"  # type: ignore[method-assign]
        c = DesktopController(policy=strict)
        with self.assertRaises(BlockedError):
            c.launch_application("terminal", confirmed=True)


if __name__ == "__main__":
    unittest.main()
