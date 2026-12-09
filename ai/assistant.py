"""Free OpenCode CLI models with optional local Ollama fallback."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess

log = logging.getLogger("ma9ic.ai")


class AssistantError(RuntimeError):
    pass


class Assistant:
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
        cfg = (config or {}).get("ai", {})
        self.binary = str(cfg.get("opencode_binary", "opencode"))
        self.primary = str(cfg.get("primary_model", "opencode/deepseek-v4.1-flash-free"))
        self.secondary = str(cfg.get("secondary_model", "opencode/nemotron-3.5-super-vl-free"))
        self.timeout = int(cfg.get("timeout_seconds", 120))
        self.ollama_url = str(cfg.get("ollama_url", "http://127.0.0.1:11434"))
        self.ollama_model = str(cfg.get("ollama_model", ""))

    def _run_opencode(self, model: str, prompt: str) -> str:
        exe = shutil.which(self.binary)
        if not exe:
            raise AssistantError("OpenCode CLI is not installed or not on PATH")
        try:
            result = subprocess.run(
                [exe, "run", "--agent", "plan", "--model", model, prompt],
                capture_output=True, text=True, timeout=self.timeout, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AssistantError(f"OpenCode timed out using {model}") from exc
        except OSError as exc:
            raise AssistantError(f"Could not start OpenCode: {exc}") from exc
        if result.returncode:
            detail = (result.stderr or result.stdout or "OpenCode request failed").strip()
            raise AssistantError(detail[-800:])
        answer = (result.stdout or "").strip()
        if not answer:
            raise AssistantError(f"OpenCode returned an empty response from {model}")
        return answer

    def _run_ollama(self, prompt: str) -> str:
        if not self.ollama_model:
            raise AssistantError("No local Ollama model configured")
        import json
        import urllib.request
        url = self.ollama_url.rstrip("/") + "/api/generate"
        payload = json.dumps({"model": self.ollama_model, "prompt": prompt,
                              "stream": False}).encode()
        req = urllib.request.Request(url, data=payload,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise AssistantError(f"Local Ollama unavailable: {exc}") from exc
        answer = str(data.get("response", "")).strip()
        if not answer:
            raise AssistantError("Local Ollama returned an empty response")
        return answer

    def handle(self, text: str) -> str:
        prompt = ("You are Ma9ic, a concise desktop voice assistant. "
                  "Answer naturally and directly. Never claim an action was performed "
                  "unless a connected tool actually performed it.\n\nUser: " + text)
        failures = []
        for model in (self.primary, self.secondary):
            try:
                answer = self._run_opencode(model, prompt)
                log.info("AI response served by %s", model)
                return answer
            except AssistantError as exc:
                failures.append(f"{model}: {exc}")
                log.warning("OpenCode model unavailable (%s): %s", model, exc)
        try:
            answer = self._run_ollama(prompt)
            log.info("AI response served by local Ollama (%s)", self.ollama_model)
            return answer
        except AssistantError as exc:
            failures.append(str(exc))
        raise AssistantError("No AI backend available. " + " | ".join(failures))

    def close(self) -> None:
        pass
