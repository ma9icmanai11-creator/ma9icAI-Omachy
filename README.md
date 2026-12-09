# Ma9ic Voice - Stage 2

Local, low-resource voice assistant that transcribes speech on demand.
Voice input is triggered through the native Omarchy/Hyprland **CTRL + M**
keybinding: press it once to start recording and again to stop and submit the
captured audio through the speech recognition -> AI backend -> text-to-speech
pipeline. The keybinding runs ``ma9ic-voice toggle``, which sends a toggle
command to the service's UNIX command socket (``logs/ma9ic_voice.sock``). No
X11 keymap polling or grabbing is used, and no paid API or model is involved.

## Project structure

```
voice/      - microphone capture (via `arecord`, ALSA/PipeWire), opened only
              while recording
wakeword/   - wake-phrase detection (preserved, not started by default)
speech/     - speech recognition (Stage 1 stub)
ai/         - AI assistant (Stage 1 stub)
tts/        - text-to-speech (Stage 1 stub)
desktop/    - desktop control foundation: control.py (windows, workspaces,
              screen, launcher), policy.py (safety gate), tasks.py
              (background tasks)
service/    - service orchestration, command socket, Ctrl+M activation,
              mute/unmute, shutdown
ui/         - microphone status indicator (listening/processing/speaking/error)
bin/        - ma9ic-voice toggle command (bound to Hyprland CTRL + M)
config/     - configuration (config.toml)
logs/       - log files, status file, command socket
tests/      - test suite
```

## What works in Stage 2

- **Manual voice activation via CTRL + M** — bound natively in Hyprland/Lua
  (``o.bind("CTRL + M", "Toggle voice recording", "ma9ic-voice toggle")``).
  First press starts recording; second press stops and submits the captured
  audio through the speech -> AI -> TTS pipeline. Replaces the previous X11
  keymap-polling hotkey listener with a UNIX command socket.
- **Microphone initialised only on request** — the microphone is opened when
  recording starts and released as soon as recording stops. No continuous
  stream and no duplicate streams.
- **Speech -> AI -> TTS pipeline** — captured audio is sent through the
  existing speech-recognition, AI-backend, and text-to-speech stubs.
- **Clear status feedback** — the status indicator and notifications show
  ``idle``, ``listening`` (recording), ``processing`` (transcribing/thinking),
  ``speaking`` (TTS) and ``error`` states, written to ``logs/mic_status.txt``
  and shown via ``notify-send``.
- **Microphone errors handled gracefully** — a disconnected or failing
  microphone stops recording cleanly and reports the error without crashing.
- **Desktop control foundation** (local, no paid API, no second assistant):
  - launch applications (omarchy/hyprctl),
  - inspect and manage windows and workspaces (hyprctl),
  - inspect the screen and take screenshots (grim/hyprctl),
  - type text into the focused window (wtype, where available),
  - run background commands and report completion.
- **Safety policy** — read-only actions are allowed; mutating actions require
  explicit confirmation; dangerous commands (rm -rf, shutdown, ssh, sudo, ...)
  are always blocked. Enforced server side, so model output can never bypass it.
- **Mute/unmute** — `VoiceService.mute()` / `unmute()` / `toggle_mute()`.
- **Proper logging and error handling** — rotating log file in `logs/`,
  structured error callbacks, no silent failures.
- **Graceful shutdown** — SIGTERM/SIGINT handlers close the microphone and
  exit cleanly.

## Wake-word system (postponed, preserved)

The wake-word system is postponed. Ma9ic Voice does **not** automatically
listen for "Hey Ma9ic", and the wake-word detector is **not** run in the
background. The existing wake-word code in `wakeword/` is preserved for
possible future use; no wake-word code was deleted.

No wake-word engine is installed on this machine, and Stage 2 must not install
large AI models or use pip. The built-in engine is **`energy`** — a placeholder
that responds to speech energy, **not** the specific phrase "Hey Ma9ic".

## Quick start

```bash
cd ~/Ma9icVoice

# 0. (One-time) Bind CTRL + M in Hyprland. Add to ~/.config/hypr/bindings.lua:
#   if o.cmd_present("ma9ic-voice") then
#     o.bind("CTRL + M", "Toggle voice recording", "ma9ic-voice toggle")
#   end
# Then reload Hyprland. The binding is already present in this repo's
# ~/.config/hypr/bindings.lua.

# 1. Verify microphone access
python3 main.py test-mic

# 2. Verify the wake-word engine initialises (preserved, not used at runtime)
python3 main.py test-engine

# 3. Run the service (CTRL + M to record, Ctrl+C to stop)
python3 main.py run

# 4. From another terminal, toggle recording directly:
ma9ic-voice toggle
```

While running, press **CTRL + M** to start recording, then press **CTRL + M**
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
- `hyprctl`, `grim`, `omarchy`, `wtype` — already present (desktop control;
  used only where available)
- Hyprland session for the CTRL + M keybinding (bind via
  `~/.config/hypr/bindings.lua`)

No `pip`, no `numpy`, no AI models, no paid API, no OpenAI Realtime API.
