"""Offline speech recognition through an installed whisper.cpp CLI."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

log = logging.getLogger("ma9ic.speech")


class SpeechRecognitionError(RuntimeError):
    pass


class SpeechRecognizer:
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
        cfg = (config or {}).get("speech", {})
        self.sample_rate = int(cfg.get("sample_rate", 16000))
        self.model = os.path.expanduser(str(cfg.get("model", "")))
        self.binary = str(cfg.get("binary", "auto"))
        self.language = str(cfg.get("language", "auto"))
        self.timeout = int(cfg.get("timeout_seconds", 90))

    def transcribe(self, pcm: bytes) -> str:
        if not pcm:
            return ""
        binaries = [self.binary] if self.binary != "auto" else ["whisper-cli", "main"]
        executable = next((shutil.which(name) for name in binaries if shutil.which(name)), None)
        if not executable:
            raise SpeechRecognitionError(
                "whisper.cpp CLI not found (looked for whisper-cli and main). Set [speech].binary."
            )
        model_candidates = [self.model] if self.model else [
            "~/.cache/whisper/ggml-base.en.bin",
            "~/.cache/whisper/ggml-base.bin",
            "~/models/ggml-base.en.bin",
            "~/whisper.cpp/models/ggml-base.en.bin",
        ]
        model_path = next((Path(os.path.expanduser(item)) for item in model_candidates
                           if item and Path(os.path.expanduser(item)).is_file()), None)
        if model_path is None:
            raise SpeechRecognitionError(
                "Whisper model not found. Set [speech].model to an existing local GGML .bin file."
            )
        with tempfile.TemporaryDirectory(prefix="ma9ic-voice-") as tmp:
            wav_path = Path(tmp) / "input.wav"
            with wave.open(str(wav_path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(self.sample_rate)
                wav.writeframes(pcm)
            cmd = [executable, "-m", str(model_path), "-f", str(wav_path), "--no-prints"]
            if self.language and self.language != "auto":
                cmd += ["-l", self.language]
            try:
                result = subprocess.run(cmd, capture_output=True, text=True,
                                        timeout=self.timeout, check=False)
            except subprocess.TimeoutExpired as exc:
                raise SpeechRecognitionError("Speech recognition timed out") from exc
            if result.returncode:
                detail = (result.stderr or result.stdout or "unknown whisper.cpp error").strip()
                raise SpeechRecognitionError(detail[-600:])
            return (result.stdout or "").strip()

    def close(self) -> None:
        pass
