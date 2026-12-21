# Multilingual voice for XGO Duck on UNO Q

This experimental extension builds on [XGO Duck AI v0.3.10](https://github.com/LuwuDynamics/xgoduck_runtime_arduino/releases/tag/v0.3.10). The original XGO voice service remains the default. Opt in to use [GPT-Live-1.2](https://developers.openai.com/api/docs/models/gpt-live-1.2) for audio conversations without an XGO cloud binding. The camera stays outside Live. Voice movement is a separate, opt-in feature.

## Pick a language

| Mode | Behaviour |
| --- | --- |
| `pl` (default) | Speak Polish, including after an English wake phrase or product name. |
| `auto` | Follow the last clear sentence, switching as the speaker does. Use Polish when uncertain. |
| Other presets | `en` English, `de` German, `fr` French, `es` Spanish, `it` Italian, `pt` Portuguese, `nl` Dutch, `uk` Ukrainian, `zh` Mandarin, `ja` Japanese. |

These are conversation instructions. Accent and language switching depend on the model. The cockpit and prerecorded battery alerts keep XGO's own language settings. Wake detection runs locally and independently. Choose `hey-ducky` (default), `xiaoya` (小鸭小鸭) or `manual`. If the existing XGO wake-word switch is disabled, only manual activation works. You can also install your own wake phrase in any language.

### Local Wake Word Trainer export

With GPT-Live selected, copy a trusted ZIP from the laptop trainer to the board. From the app directory run `python3 tools/live-voice.py install-wake /path/to/export.zip` and restart the app. The command checks the profile, model checksum and frontend compatibility, then selects the private ONNX model. The cockpit shows its phrase. Test the phrase and similar phrases in your room. A false trigger can start a billed conversation.

To go back to the original detector, run `python3 tools/live-voice.py enable --language pl --wake hey-ducky` and restart. Use `--wake custom` to reselect the installed model. Substitute your preferred language for `pl`.

## Build and install

Use the source on this branch. The release links in the upstream README and the existing ZIP under `packages/` contain stock XGO software. From a computer with Git and Python 3.11 or newer, run

```sh
git clone --branch codex/multilingual-live --single-branch https://github.com/pablo-mano/XGO-Duck-Voice-Int.git
cd XGO-Duck-Voice-Int
python3 tools/package-ai-app.py --output dist/xgo-live-0.3.10.zip
```

1. Import the generated ZIP as a **separate** Arduino App Lab app. Keep it stopped. The ZIP is a source package. The board needs internet access to prepare its dependencies, including `websockets`.
2. For an existing robot, support the duck, turn servo torque off and stop the old app. Save the old default app, its directory, calibration, controller settings and any customized host helpers. Follow the [v0.3.10 upgrade instructions](../README.md#4-configure-the-board-and-start-the-app). Only migrate this robot's persistent data with the correct ownership. Exclude caches, sockets and generated native files. Keep the old app for rollback.
3. From the new app directory over Wi-Fi SSH as `arduino`, configure the new app before first start. The support installer changes the boot default and host services. App startup builds and uploads the matching STM32 sketch. Do not overlay these files onto an older installation.

```sh
bash tools/install-ai-support.sh && sudo bash tools/router-2m.sh
python3 tools/live-voice.py enable --language pl --wake manual --set-key
arduino-app-cli app start "$PWD"
```

Enter your OpenAI project key at the hidden prompt. The helper writes `data/voice-state/openai.key` with mode 0600. This file is private but unencrypted. Keep it out of backups you share. Alternatively supply `OPENAI_API_KEY` to the **app process** and omit `--set-key`. A host SSH shell variable alone may not reach App Lab. Never enter a key in the cockpit or commit it. [Key handling guidance](https://help.openai.com/en/articles/5112595-best-practices-for-api-key-safety)

## Pause or resume voice

Open **Link AI** in the cockpit. Choose **China**, **International** or **GPT-Live**. The first two retain their XGO links and account setup. GPT-Live uses the key saved locally on the board and keeps its language and wake mode when you switch away. Switching providers ends the session and restarts only the voice process. Use **Voice interaction** to pause or resume chat. Wait for **Off** before assuming the current conversation and wake detector have stopped. This saves XGO’s chat setting across restarts and provider changes. Turn it back on here to restore the configured language and wake mode. Enabling voice does not start a conversation. Battery alerts, manual media controls and motor controls are independent.

Anyone with cockpit access on the local network can change this setting. The switch accepts only an enabled flag. It cannot set a key or start a streaming session. Keep the cockpit on a trusted network.

## Kropka’s voice and personality

In **Link AI → GPT-Live**, scroll below the movement switch to **Kropka’s personality** (in Polish, **Osobowość Kropki**). Select a built-in voice and edit the personality section of the system prompt. Describe the tone, humour and answer length in up to 1,200 characters. **Save changes** applies both settings on the next conversation, including after restart. A blank prompt uses the default personality. Select **Restore defaults**, then **Save changes**, to return to Marin and the original style. Existing conversations retain their [initial voice](https://developers.openai.com/api/docs/guides/live-conversations).

The language, wake word, movement permission and tool definitions remain separate. The text is stored on Duck in a private, unencrypted file and sent to OpenAI during session setup. Anyone with cockpit access on the local network can read or change it. Keep secrets out of this field. The regular status response omits the prompt.

## Voice movement

Both motion switches in **Link AI → GPT-Live** are independent and off by default. Support the robot during setup. Check calibration, the protective cover and battery, then put Duck on a clear level floor, away from people, pets, stairs and edges. Disable gamepad control. With GPT-Live idle, enable **Classic actions** for standing, sitting and other presets or **Walking and turning** for short travel, or both, and accept the cockpit reminder if shown. Retry the switch after acknowledging it. Each voice process restart or switch-off of voice interaction clears movement permission. Disabling movement cancels voice control and leaves balance active.

Say your wake phrase (default **Hey Ducky**), wait for the quack, and ask for one action at a time. During the conversation the name “Kropka” is optional. Wake Duck again after the session ends. Wait for Duck to stand steady before asking for another action.

| Polish | English | XGO preset |
| --- | --- | --- |
| Czy możesz teraz wstać? | Please stand up | Stand |
| Usiądź, proszę | Please sit down | Sit |
| podnieś przedmiot | pick up | Pick |
| zrób przewrót | roll over | Roll |
| kopnij lewą nogą | kick left | Left kick |
| kopnij prawą nogą | kick right | Right kick |
| Idź do przodu | Walk forward | Walk forward |
| Cofnij się | Back up | Walk backward |
| Obróć się w lewo | Turn left | Turn left in place |
| Skręć w prawo | Turn right | Turn right in place |
| Stój | Stop | Cancel voice motion |

For Polish or automatic voice language, look for **Chodzenie i obracanie**. Duck must already be standing steadily. Use the cockpit to stand if classic actions are off. Ordinary commands request one 0.8 second movement. You can issue more commands in the same conversation once the previous movement ends.

For continuous travel, say “Idź do przodu aż powiem stop”, “Obracaj się w lewo bez przerwy” or “Keep walking forward”. Use an explicit Polish or English continuous phrase. The controller stops on a stop command, loss of the session heartbeat or the 10 second safety timeout. It never resumes automatically. “Stop”, “stój” and “zatrzymaj się” can interrupt travel directly from the incoming transcript, before model delegation completes. Cloud transcription may be delayed or miss speech. Keep the cockpit Stop button within reach. Stop remains available with either switch on. Exact step counts, angles and distances are unsupported.

The system instructions describe physical abilities and enabled controls separately, even with a custom personality.

With voice movement enabled, GPT-Live uses [Responses delegation](https://developers.openai.com/api/docs/guides/live-delegation?delegation-mode=responses) to send requests to GPT-6 Luna. This can incur additional API charges. The model interprets natural speech and calls `duck_motion` with one of the enabled actions above. Only the action and a limited controller result are returned by the tool. With movement disabled at session start, no motion tools are registered.

The controller checks permission, input freshness, battery, calibration, gamepad activity and robot readiness. Duplicate tool calls, arbitrary parameters, queues, model-selected speeds or durations and torque release are excluded. The app checks the action ID for completion. Standing needs stable feedback, while a timed action ending does not prove physical success. A missed or delayed call can leave Duck still. Speech recognition and intent detection can make mistakes. Anyone nearby can trigger movement. Keep cockpit controls within reach. Voice Stop is not an emergency stop. Support Duck before releasing torque.

## First conversation

Confirm the USB microphone and speaker work in the cockpit. Stop any media tests. Open Link AI and check the GPT-Live card and voice status. On the board, in the imported directory, run

```sh
python3 tools/live-voice.py status
python3 tools/live-voice.py start
```

Wait for the quack. Try **„Opowiedz mi krótką historię o kaczce z Łodzi.”** Then interrupt with **„Poczekaj, jednak ze Szczecina!”** To try automatic switching, run

```sh
python3 tools/live-voice.py stop
python3 tools/live-voice.py language auto
python3 tools/live-voice.py start
```

Ask a question in Polish, then a full sentence in English. The language command saves the setting for the next conversation. To go hands-free, stop the app, run `python3 tools/live-voice.py enable --language auto --wake hey-ducky`, then start the app again. Say “Hey Ducky” and wait for the quack. The existing key stays in place.

## Limits and troubleshooting

- **Privacy and usage.** Wake detection works offline. Once activated, the app sends audio to OpenAI, including pauses, until stopped. The [Live WebSocket](https://developers.openai.com/api/docs/guides/voice-websockets?api=live) uses 16 kHz mono PCM16 and `store: false`. The extension does not log conversation text. The app closes after 30 seconds without transcript activity or a five-minute session limit. [Active time is billed](https://developers.openai.com/api/docs/guides/voice-latency-cost?api=live). A new activation starts a fresh conversation.
- **No control socket.** Check `/api/voice/status` on port 9527. Confirm `provider` is `openai-live`, voice is enabled and USB audio is ready. The controls use a private Unix socket while the voice child owns audio. A battery announcement, local duck call or cockpit audio test can end the conversation and temporarily take priority. Wait for idle and activate again.
- **No response.** Inspect `live.last_error`, check connectivity, project access and key permissions. Failed sessions do not automatically retry. Lower the speaker volume if the duck hears itself. Check `audio_playback.aec_enabled`, especially after migrating older settings. The voice provider uses XGO's echo canceller and feeds speaker samples to the existing beak controller. With voice movement enabled, an explicit stand command can arm the servos. Test motion only after calibration.
- **Rollback.** Stop the app, run `python3 tools/live-voice.py disable` and restart to restore XGO voice. The key file remains private on disk. For a full downgrade, restore the old app, host support, router configuration and boot default following the [deployment guide](deployment.md). Never run both apps together.

## Verification without a robot

With the project Python dependencies installed, run `python3 -m unittest discover -s tests -p test_live_voice.py` and `node tools/test-mobile-binding.js`. The integration tests use a loopback WebSocket and simulated sound devices. No OpenAI key is required. These tests do not establish real-world latency, pronunciation or echo suppression.
