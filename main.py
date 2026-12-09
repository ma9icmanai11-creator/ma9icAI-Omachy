#!/usr/bin/env python3
"""Ma9ic Voice - Stage 2.

A local, low-resource voice assistant that transcribes speech on demand.

Voice input is triggered through the native Omarchy/Hyprland ``CTRL + M``
keybinding: press it once to start recording and again to stop and submit the
captured audio through the speech recognition -> AI backend -> text-to-speech
pipeline. The keybinding runs ``ma9ic-voice toggle``, which sends a ``toggle``
command to this service's UNIX command socket (``logs/ma9ic_voice.sock``). No
X11 keymap polling or grabbing is used.

The ``toggle`` command/socket design is adapted from wombatoperator/omarchy-voice
(MIT License), whose ``omarchy-voice listen toggle`` drives its daemon the same
way.

The wake-word system (``wakeword/``) is preserved for possible future use but is
*not* started by default: Ma9ic Voice does not automatically listen for "Hey
Ma9ic", and the wake-word detector does not run in the background.

Usage:
    python3 main.py              # run the service
    python3 main.py test-mic     # verify microphone access
    python3 main.py test-engine  # verify the wake-word engine initialises
    python3 main.py toggle       # send one toggle to a running service
    python3 main.py mute         # send mute to a running instance (future)
    python3 main.py unmute       # send unmute to a running instance (future)

Stage 2 does NOT install any AI model, does not use pip, and only uses Python
stdlib plus the already-installed ``arecord``/``notify-send``.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

# Allow running both as `python3 main.py` and `python3 -m ma9ic_voice.main`.
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from service.voice_service import VoiceService  # noqa: E402

logger = logging.getLogger("ma9ic.main")


def cmd_run(config_path: str) -> int:
    VoiceService.setup_logging(config_path)
    service = VoiceService(config_path)
    service.install_signal_handlers()

    def on_mute_change(muted: bool) -> None:
        logger.info("Mute state changed -> %s", "muted" if muted else "unmuted")

    def on_error(exc: Exception) -> None:
        logger.error("Service error: %s", exc)

    service.on_mute_change = on_mute_change
    service.on_error = on_error

    try:
        service.start()
    except Exception as exc:  # noqa: BLE001 - report and exit cleanly instead of tracing out
        logger.error("Could not start voice service: %s", exc)
        service.stop()
        return 1
    logger.info(
        "Ma9ic Voice running. Press CTRL + M to start/stop recording, Ctrl+C to exit."
    )
    try:
        while service._running.is_set():  # noqa: SLF001
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
        logger.info("Ma9ic Voice stopped.")
    return 0


def cmd_test_mic(config_path: str) -> int:
    """Verify the microphone can be accessed by capturing one second of audio."""
    VoiceService.setup_logging(config_path)
    from voice.mic_monitor import MicrophoneMonitor  # noqa: E402

    print("Testing microphone access...")
    mic = MicrophoneMonitor(chunk_frames=1600)  # 100 ms chunks at 16kHz
    chunks = 0
    try:
        mic.start()
        while chunks < 10:  # capture ~1 second
            chunk = mic.read_chunk(block=True, timeout=2.0)
            if chunk is None:
                print("  timeout waiting for audio")
                return 1
            chunks += 1
        print(f"  OK: microphone accessible, captured {chunks} chunks (~1 second)")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {exc}")
        logger.exception("mic test failed")
        return 1
    finally:
        mic.stop()
    return 0


def cmd_test_engine(config_path: str) -> int:
    """Verify the wake-word engine initialises."""
    VoiceService.setup_logging(config_path)
    import tomllib

    with open(config_path, "rb") as fh:
        config = tomllib.load(fh)
    wake = config.get("wake", {})

    print("Testing wake-word engine initialisation...")
    try:
        from wakeword.detector import WakeDetector  # noqa: E402

        detector = WakeDetector(
            phrase=wake.get("phrase", "Hey Ma9ic"),
            sensitivity=float(wake.get("sensitivity", 0.5)),
            sample_rate=int(config.get("audio", {}).get("sample_rate", 16000)),
            engine_spec=wake.get("engine", "energy"),
            cooldown_seconds=float(wake.get("cooldown_seconds", 3.0)),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  FAILED: {exc}")
        logger.exception("engine test failed")
        return 1

    print(f"  OK: engine '{detector.engine_name}' initialised")
    print(f"  phrase='{detector.phrase}' muted={detector.muted} ready={detector.is_ready}")
    print(
        "NOTE: the built-in 'energy' engine is a placeholder that responds to "
        "speech energy, not the specific phrase 'Hey Ma9ic'. See wakeword/"
        "energy_engine.py and README.md for real-engine options."
    )
    return 0


def cmd_toggle(config_path: str) -> int:
    """Send a single ``toggle`` command to a running Ma9ic Voice service.

    Used by the ``ma9ic-voice toggle`` command bound to the Omarchy/Hyprland
    ``CTRL + M`` keybinding. The service's command socket must be active.
    """
    VoiceService.setup_logging(config_path)
    import socket

    sock_path = Path("logs") / "ma9ic_voice.sock"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(str(sock_path))
            s.sendall(b"toggle")
            response = s.recv(4096).decode(errors="replace").strip()
    except FileNotFoundError:
        print("toggle: no Ma9ic Voice service is running (start with `python3 main.py run`).")
        return 1
    except (ConnectionRefusedError, OSError) as exc:
        print(f"toggle: could not reach the voice service: {exc}")
        return 1
    print(f"toggle: {response}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ma9ic Voice - Stage 1")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="run the voice service (default)")

    p_test_mic = sub.add_parser("test-mic", help="verify microphone access")
    p_test_mic.add_argument("--config", default="config/config.toml")

    p_test_engine = sub.add_parser("test-engine", help="verify wake-word engine")
    p_test_engine.add_argument("--config", default="config/config.toml")

    p_toggle = sub.add_parser("toggle", help="send one toggle to a running service")
    p_toggle.add_argument("--config", default="config/config.toml")

    sub.add_parser("mute", help="mute (placeholder - service not yet daemonised)")
    sub.add_parser("unmute", help="unmute (placeholder - service not yet daemonised)")

    args = parser.parse_args(argv)

    config_path = getattr(args, "config", "config/config.toml")

    if args.command == "run":
        return cmd_run(config_path)
    if args.command == "test-mic":
        return cmd_test_mic(config_path)
    if args.command == "test-engine":
        return cmd_test_engine(config_path)
    if args.command == "toggle":
        return cmd_toggle(config_path)
    if args.command in ("mute", "unmute"):
        print(f"{args.command}: not implemented in Stage 1 (no daemon yet).")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
