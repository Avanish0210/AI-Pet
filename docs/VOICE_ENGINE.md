# FocusPaw Voice Engine

The Voice Engine is a hands-free local voice layer around the existing AI Brain. When explicitly enabled, the backend starts a continuous local voice activity detector (VAD). Speech is captured and buffered in RAM, finalized after a silence pause, transcribed locally, sent to the existing Brain WebSocket as text, and spoken automatically. The microphone remains open while this mode is enabled; audio is not persisted.

```text
Microphone (continuous local VAD)
  -> in-memory PCM WAV utterance
  -> Faster-Whisper STT
  -> BrainWebSocketClient -> ws://127.0.0.1:8000/brain/ws
  -> Brain text stream and memory-grounded result
  -> streamed Brain text, sentence by sentence
  -> local Piper TTS for each completed sentence
  -> serialized laptop speaker playback
```

## Modules

- `app/voice_engine/audio.py`: `MicrophoneCapture` buffers audio with `sounddevice.RawInputStream`; `SoundDevicePlayback` handles PCM WAV output; `AudioPlaybackQueue` serializes playback and clears it when interrupted.
- `app/voice_engine/brain_connector.py`: sends a transcript to the existing Brain WebSocket and forwards its streaming events. Conversation IDs are reused for voice follow-ups.
- `app/voice_engine/session.py`: state machine validates transitions among idle, listening, audio processing, transcription, Brain wait/response, speaking, interruption, and error states.
- `app/voice_engine/engine.py`: coordinates recording, local STT, Brain streaming, optional TTS, playback, and cancellation.
- `app/voice_engine/api.py`: loopback-only WebSocket controller at `/voice/ws` for desktop clients.

The Brain WebSocket protocol is reused without modification. With hands-free mode running, connect to `ws://127.0.0.1:8000/voice/ws` to receive `ready`, `voice_state`, `transcript`, streamed Brain `delta` events, completed `turn`, `cancelled`, and `error` events. The desktop can send `{"type":"interrupt"}` as an explicit stop; normal barge-in is detected automatically from the microphone. Server-side playback uses the selected laptop audio device. The configured shortcut is informational for a future UI; it is not required to speak or hear replies.

The voice route is disabled by default. Set up local models and explicitly enable it:

```dotenv
FOCUSPAW_VOICE_ENGINE_ENABLED=true
FOCUSPAW_STT_PROVIDER=faster-whisper
FOCUSPAW_STT_MODEL_PATH=C:\models\faster-whisper-small.en
FOCUSPAW_STT_LANGUAGE=en
FOCUSPAW_TTS_PROVIDER=piper
FOCUSPAW_TTS_MODEL_PATH=C:\models\en_US-lessac-medium.onnx
FOCUSPAW_PIPER_EXECUTABLE=piper-tts
FOCUSPAW_VOICE_SHORTCUT=Ctrl+Shift+Space
FOCUSPAW_TTS_SPEED=1.0
FOCUSPAW_TTS_SPEAKER=
FOCUSPAW_VOICE_VAD_THRESHOLD=500
FOCUSPAW_VOICE_SILENCE_SECONDS=0.7
FOCUSPAW_VOICE_BARGE_IN_THRESHOLD=900
FOCUSPAW_VOICE_BARGE_IN_CHUNKS=3
```

Install the Python/runtime dependencies in the project virtual environment:

```powershell
python -m pip install -r requirements.txt
```

The two model downloads are separate from `requirements.txt`. For English-only recognition, download the Faster-Whisper small English model (about 486 MB) into the path configured below. `huggingface_hub` is installed as a Faster-Whisper dependency:

```powershell
python -c "from huggingface_hub import snapshot_download; snapshot_download(repo_id='Systran/faster-whisper-small.en', local_dir=r'C:\models\faster-whisper-small.en')"
```

Download the Piper English voice and its matching `.onnx.json` configuration using the package downloader:

```powershell
python -m piper_tts.download_voices en_US-lessac-medium --download-dir "C:\models"
```

This produces `C:\models\en_US-lessac-medium.onnx` and `C:\models\en_US-lessac-medium.onnx.json`. Keep the JSON sidecar beside the ONNX file. The Faster-Whisper directory should contain `config.json`, `model.bin`, `tokenizer.json`, and `vocabulary.txt`.

After both downloads, copy the voice settings from `.env.example` into `.env`, set `FOCUSPAW_VOICE_ENGINE_ENABLED=true`, and confirm the model paths match the downloaded files. `piper-tts` is the executable provided by current Piper releases. If Windows cannot resolve it, set `FOCUSPAW_PIPER_EXECUTABLE` to the full `piper-tts.exe` path inside the active virtual environment's `Scripts` folder. The app does not download model weights at startup. Piper supports speaker selection for multi-speaker models and speed adjustment; `1.0` is normal speed. See the [Faster-Whisper model](https://huggingface.co/Systran/faster-whisper-small.en), [Piper voice files](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/lessac/medium), [Piper CLI instructions](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/CLI.md), and [sounddevice stream documentation](https://python-sounddevice.readthedocs.io/en/latest/api/raw-streams.html).

`FOCUSPAW_VOICE_INPUT_DEVICE` and `FOCUSPAW_VOICE_OUTPUT_DEVICE` accept a PortAudio device index or name. Run `python -m sounddevice` to list devices. Recording is capped by `FOCUSPAW_VOICE_MAX_SECONDS` (60 seconds by default), uses 16 kHz mono by default, and fails cleanly if no frames are captured. The audio and transcript are not persisted by the Voice Engine.

## Current boundaries

- Push-to-talk start/stop remains as a fallback over the WebSocket if the startup hands-free task is unavailable. This repository does not yet contain the desktop conversation UI.
- Faster-Whisper returns a finalized transcript; partial hypotheses are not currently streamed.
- The Brain streams response text. Piper synthesizes each completed sentence as it arrives, so playback can begin before the Brain finishes its full response. Piper still returns a WAV per sentence rather than a live audio stream.
- Voice is disabled until explicitly enabled. With `FOCUSPAW_VOICE_ENGINE_ENABLED=true`, the microphone opens automatically during application startup and remains in local VAD listening mode until shutdown.
- Barge-in uses energy thresholds rather than acoustic echo cancellation. Headphones or a higher `FOCUSPAW_VOICE_BARGE_IN_THRESHOLD` can reduce false interruptions from speaker echo.
- STT and TTS run locally. Brain text still follows the configured Brain provider policy (currently local Ollama).
