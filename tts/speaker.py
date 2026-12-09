"""Local text-to-speech using an already-installed speech command."""
from __future__ import annotations

import logging
import shutil
import subprocess

log = logging.getLogger("ma9ic.tts")


class TTSError(RuntimeError):
    pass


class TTS:
    def __init__(self, config: dict | None = None) -> None:
        if config is None:
            import tomllib
            from pathlib import Path
            config_path = Path("config/config.toml")
            if config_path.is_file():
                with config_path.open("rb") as handle:
                    config = tomllib.load(handle)
            else:
                config = {}
        cfg = (config or {}).get("tts", {})
        self.binary = str(cfg.get("binary", "auto"))
        self.timeout = int(cfg.get("timeout_seconds", 60))
        self.voice = str(cfg.get("voice", ""))

    def speak(self, text: str) -> None:
        text = str(text).strip()
        if not text:
            return
        candidates = [self.binary] if self.binary != "auto" else ["espeak-ng", "espeak", "spd-say"]
        executable = next((shutil.which(name) for name in candidates if shutil.which(name)), None)
        if not executable:
            raise TTSError("No local TTS engine found (install espeak-ng or speech-dispatcher)")
        name = executable.rsplit("/", 1)[-1]
        cmd = [executable]
        if name in ("espeak", "espeak-ng"):
            if self.voice:
                cmd += ["-v", self.voice]
            cmd += [text]
        else:
            cmd += [text]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True,
                                    timeout=self.timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise TTSError("Text-to-speech timed out") from exc
        if result.returncode:
            raise TTSError((result.stderr or "TTS command failed").strip()[-500:])
        log.info("Spoke response using %s", name)

    def close(self) -> None:
        pass
