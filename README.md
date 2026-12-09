# Ma9ic Voice - Stage 1

Local, low-resource voice assistant that transcribes speech on demand.
Voice input is triggered manually with the **Ctrl+M** hotkey: press it once to
start recording and again to stop and submit the captured audio through the
speech recognition -> AI backend -> text-to-speech pipeline. Designed for a
4 GB laptop: no large AI models, no pip installs, no system-wide changes.

## Project structure

```
voice/      - microphone capture (via `arecord`, ALSA/PipeWire), opened only
              while recording
wakeword/   - wake-phrase detection (preserved, not started by default)
speech/     - speech recognition (Stage 1 stub)
ai/         - AI assistant (Stage 1 stub)
tts/        - text-to-speech (Stage 1 stub)
desktop/    - desktop notifications (notify-send)
service/    - service orchestration, Ctrl+M activation, mute/unmute, shutdown
ui/         - microphone status indicator + Ctrl+M hotkey listener
config/     - configuration (config.toml)
logs/       - log files and status file
```

## What works in Stage 1

- **Manual voice activation via Ctrl+M** — press once to start recording,
  press again to stop and submit the captured audio. A status indicator and
  desktop notification show when recording is active.
- **Microphone initialised only on request** — the microphone is opened when
  recording starts and released as soon as recording stops. No continuous
  stream and no duplicate streams.
- **Speech -> AI -> TTS pipeline** — captured audio is sent through the
  existing speech-recognition, AI-backend, and text-to-speech stubs.
- **Microphone errors handled gracefully** — a disconnected or failing
  microphone stops recording cleanly and reports the error without crashing.
- **Mute/unmute** — `VoiceService.mute()` / `unmute()` / `toggle_mute()`.
- **Microphone status indicator** — `ui/status_indicator.py` writes
  `logs/mic_status.txt` and shows desktop notifications via `notify-send`.
- **Proper logging and error handling** — rotating log file in `logs/`,
  structured error callbacks, no silent failures.
- **Graceful shutdown** — SIGTERM/SIGINT handlers close the microphone and
  exit cleanly.

## Wake-word system (postponed, preserved)

The wake-word system is postponed. Ma9ic Voice does **not** automatically
listen for "Hey Ma9ic", and the wake-word detector is **not** run in the
background. The existing wake-word code in `wakeword/` is preserved for
possible future use; no wake-word code was deleted.

No wake-word engine is installed on this machine, and Stage 1 must not install
large AI models or use pip. The built-in engine is **`energy`** — a placeholder
that responds to speech energy, **not** the specific phrase "Hey Ma9ic".

## Quick start

```bash
cd ~/Ma9icVoice

# 1. Verify microphone access
python3 main.py test-mic

# 2. Verify the wake-word engine initialises (preserved, not used at runtime)
python3 main.py test-engine

# 3. Run the service (Ctrl+M to record, Ctrl+C to stop)
python3 main.py run
```

While running, press **Ctrl+M** to start recording, then press **Ctrl+M**
again to stop and submit. Check `logs/mic_status.txt` for the current
microphone status, and `logs/ma9ic_voice.log` for detailed logs.

## Configuration

Edit `config/config.toml`. Key settings:

```toml
[audio]
device = "default"       # ALSA device for arecord; empty = default
sample_rate = 16000

[wake]
phrase = "Hey Ma9ic"
sensitivity = 0.5        # 0.0 (strict) .. 1.0 (lax) for the energy engine
engine = "energy"
cooldown_seconds = 3.0

[mute]
start_muted = false

[ui]
notify = true            # desktop notification on state changes
urgency = "normal"

[logging]
level = "INFO"
dir = "logs"
```

## Requirements

- Python 3.11+ (uses `tomllib`)
- `arecord` (alsa-utils) — already present
- `notify-send` — already present (optional, for desktop notifications)
- X11 display (`$DISPLAY`) for the Ctrl+M hotkey listener (XWayland on a
  Wayland desktop works). On a pure Wayland session without XWayland, bind
  Ctrl+M through your window manager instead.

No `pip`, no `numpy`, no AI models.
