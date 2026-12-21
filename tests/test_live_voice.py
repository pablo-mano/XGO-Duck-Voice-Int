"""Offline Live integration. Never contacts OpenAI, a sound card or a servo."""
import asyncio
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from websockets.asyncio.server import serve

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
import live_voice as live
from live_application import LiveApplication, PCMEncoder
from onboarding import Onboarding
from voice_config import DEFAULTS, VoiceConfig
from voice_process import Runtime


class SettingsTest(unittest.TestCase):
    def test_live_provider_round_trip_preserves_settings_and_xgo_region(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            config = VoiceConfig(root / "config.json")
            config.update(dict(cloud_region="global", volume=54, enabled=False))
            prefs = {"language":"de", "wake":"manual"}
            with (patch.object(live, "SETTINGS", root/"active"), patch.object(live, "SAVED", root/"saved"),
                  patch.object(live, "KEY", root/"key"), patch.dict(os.environ, OPENAI_API_KEY="")):
                with self.assertRaises(ValueError):
                    live.select_provider(config,None,"live")
                live.write_private(live.KEY,"test")
                live.write_private(live.SETTINGS,json.dumps(prefs))
                live.select_provider(config,prefs,"global")
                self.assertIsNone(live.read_settings())
                live.select_provider(config,None,"live")
                self.assertEqual(live.read_settings(),prefs)
                self.assertEqual(config.get()["cloud_region"],"global")
                self.assertFalse(config.get()["enabled"])
                self.assertEqual(config.get()["volume"],54)

    def test_client_delegation_only_executes_exact_fresh_commands_once(self):
        from live_motion import MotionTurn
        for text,expected in [(" Kropka, wstań.", "stand"), ("Kropko, usiądź!", "sit"),
                              ("Kropka, stand up!", "stand"), ("Stop.", "stop"),
                              ("wstań", None), ("Kropka, nie wstań", None),
                              ("Kropka, wstań i kopnij", None), ("Kropka, wstań?", None),
                              ("Powiedz Kropka, wstań", None)]:
            turn = MotionTurn()
            for part in (text[:4], text[4:]):
                turn.delta(dict(type="session.input_transcript.delta", delta=part, end_ms=2600))
            event = dict(offset_ms=2600, delegation=dict(id="one", target="client"))
            self.assertEqual(turn.take(event), expected)
            self.assertIsNone(turn.take(event))
            self.assertIsNone(turn.take(dict(event, delegation=dict(id="two",target="client"))))
        turn.delta(dict(type="session.input_transcript.delta", delta=" Kropka , wstań", end_ms=2400))
        turn.delta(dict(type="session.input_transcript.delta", delta=" ", end_ms=2600))
        self.assertEqual(turn.take(dict(offset_ms=2400,delegation=dict(id="space",target="client"))),"stand")
        turn.delta(dict(type="session.input_transcript.delta", delta="Kropka, wstań", end_ms=3000))
        self.assertIsNone(turn.take(dict(offset_ms=9000, delegation=dict(id="late",target="client"))))

    def test_presets_and_automatic_switching(self):
        for code, name in live.LANGUAGES.items():
            session = live.start_event(code)["session"]
            self.assertFalse(session["store"])
            self.assertEqual(session["model"], "gpt-live-1.2")
            self.assertEqual(session["audio"]["format"], {"type": "audio/pcm", "rate": 16000})
            self.assertIn({"pl": "po polsku", "auto": "Switch when they"}.get(code, name),
                          session["instructions"])
            self.assertEqual(session["delegation"], {"type": "client"})

    def test_allowlist_does_not_accept_credentials_or_arbitrary_prompts(self):
        for changes in ({"language": "say xyz"}, {"wake": "pl"}, {"key": "fake"},
                        {"language": []}, {"wake": True}):
            with self.assertRaises(ValueError):
                live.validate({"language": "pl", "wake": "manual", **changes})

    def test_private_key_permissions_and_no_credentials_in_status(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, OPENAI_API_KEY=""):
            path = Path(folder)
            with patch.object(live, "KEY", path / "key"), patch.object(live, "SETTINGS", path / "settings"):
                self.assertIsNone(live.read_settings())
                live.write_private(live.KEY, "dummy-key")
                self.assertEqual(live.api_key(), "dummy-key")
                self.assertEqual(live.KEY.stat().st_mode & 0o777, 0o600)
                live.KEY.chmod(0o644)
                with self.assertRaises(ValueError):
                    live.api_key()
                live.write_private(live.SETTINGS, '{"language":"pl","wake":"manual"}')
                runtime = Runtime("test", 0, config=VoiceConfig(path / "stock"), onboarding=Mock())
                self.addCleanup(runtime.mouth_sender.close)
                runtime.onboarding.snapshot.return_value = {}
                status = runtime.status()
                self.assertEqual(status["provider"], "openai-live")
                self.assertNotIn("dummy-key", json.dumps(status))
                self.assertFalse(status["cloud_connected"])
                with self.assertRaises(ValueError):
                    runtime.dispatch("POST", "/region", {"cloud_region": "global"})
                self.assertFalse((path / "stock").exists())

    def test_voice_switch_rejects_broken_config_and_persists_one_setting(self):
        with tempfile.TemporaryDirectory() as folder:
            config = VoiceConfig(Path(folder) / "voice_config.json")
            before = config.update({"volume": 71, "cloud_region": "global", "enable_wakeword": True})
            target = SimpleNamespace(live={}, config=config, motion_lock=threading.Lock())
            def save(body):
                return Runtime.dispatch(target, "POST", "/live/enabled", body)
            with self.assertRaises(ValueError):
                save({"enabled": False})
            target.live = {"language": "pl", "wake": "hey-ducky"}
            for value in ({"enabled": 0}, {"enabled": True, "volume": 100}):
                with self.assertRaises(ValueError):
                    save(value)
            for enabled in (False, True):
                self.assertEqual(save({"enabled": enabled}), {"enabled": enabled})
                self.assertEqual(VoiceConfig(config.path).get(), dict(before, enabled=enabled))
            config.path.write_text("invalid")
            with self.assertRaises(ValueError):
                save({"enabled": True})
            self.assertEqual(config.path.read_text(), "invalid")

    def test_invalid_config_does_not_fall_back_to_vendor(self):
        with patch.object(live, "read_settings", side_effect=ValueError), patch("voice_process.Onboarding") as mock:
            runtime = Runtime("test", 0)
            self.addCleanup(runtime.mouth_sender.close)
            self.assertEqual(runtime.live, {})
            mock.assert_called_once_with(runtime.config, local_only=True)


class LiveTest(unittest.IsolatedAsyncioTestCase):
    async def test_no_activation_or_binding_probe_in_live_mode(self):
        hardware, probe = AsyncMock(), AsyncMock()
        hardware.snapshot.return_value = {"network": {"connected": True, "ipv4": "192.0.2.1"}}
        onboard = Onboarding(Mock(), hardware=hardware, probe=probe, local_only=True)
        await onboard.step()
        self.assertEqual(onboard.snapshot()["ipv4"], "192.0.2.1")
        self.assertIsNone(onboard.probe_task)
        probe.assert_not_called()

    async def test_real_websocket_handshake_pcm_delegation_and_idle_close(self):
        sent = []
        block = b"\x00\x01" * 320
        microphone = asyncio.Queue()
        microphone.put_nowait(block)
        audio = Mock(begin=AsyncMock(), read=microphone.get)

        async def server(ws):
            self.assertEqual(ws.request.headers["Authorization"], "Bearer unit-test")
            sent.append(json.loads(await ws.recv()))
            audio.begin.assert_not_awaited()
            await ws.send('{"type":"session.started"}')
            sent.append(json.loads(await ws.recv()))
            await ws.send(json.dumps({"type": "session.output_audio.delta",
                                      "delta": base64.b64encode(block).decode()}))
            await ws.send('{"type":"session.output_transcript.delta","delta":"Cześć"}')
            await ws.send('{"type":"session.delegation.created","delegation":{"id":"local"}}')
            sent.append(json.loads(await ws.recv()))
            sent.append(json.loads(await ws.recv()))
            await ws.send('{"type":"session.closed","usage":{"seconds":1}}')

        async with serve(server, "127.0.0.1", 0) as listener:
            url = "ws://127.0.0.1:" + str(listener.sockets[0].getsockname()[1])
            with patch.object(live, "URL", url), patch.dict(os.environ, OPENAI_API_KEY="unit-test"):
                usage = await live.converse("pl", audio, idle=.2, limit=3)
        self.assertEqual(usage, {"seconds": 1})
        self.assertEqual([item["type"] for item in sent], [
            "session.start", "session.input_audio.append", "session.commentary.append", "session.close"])
        self.assertEqual(base64.b64decode(sent[1]["audio"]), block)
        self.assertEqual(sent[2]["delegation_id"], "local")
        audio.play.assert_called_once_with(block)
        audio.end.assert_called_once()

    async def test_live_tool_uses_only_the_input_transcript_after_delegation(self):
        ws = AsyncMock()
        ws.recv.side_effect = [json.dumps(e) for e in [
            dict(type="session.started"),
            dict(type="session.input_transcript.delta",delta=" Kropka, wstań.",end_ms=2600),
            dict(type="session.delegation.created",offset_ms=2600,delegation=dict(id="one",target="client")),
            dict(type="session.output_transcript.delta",delta=" Kropka, usiądź.",end_ms=3000),
            dict(type="session.delegation.created",offset_ms=3000,delegation=dict(id="two",target="client")),
            dict(type="session.closed")]]
        audio = Mock(motion_enabled=True, begin=AsyncMock(), read=asyncio.Queue().get,
                     preset=AsyncMock(return_value="accepted"))
        await live.stream(ws, "pl", audio, 5, 10)
        audio.preset.assert_awaited_once_with("stand")
        self.assertIn("delegate", json.loads(ws.send.await_args_list[0].args[0])["session"]["instructions"])

    async def test_rejected_session_never_opens_capture(self):
        ws = AsyncMock()
        ws.recv.return_value = '{"type":"error","message":"sensitive"}'
        audio = AsyncMock()
        with self.assertRaisesRegex(RuntimeError, "^Live session rejected$"):
            await live.stream(ws, "auto", audio, 30, 300)
        audio.begin.assert_not_called()

    async def test_bad_audio_stops_upload_and_releases_mic(self):
        ws = AsyncMock()
        ws.recv.side_effect = ['{"type":"session.started"}',
                               '{"type":"session.output_audio.delta","delta":"YQ=="}',
                               '{"type":"session.closed"}']
        audio = Mock(begin=AsyncMock(), read=asyncio.Queue().get)
        with self.assertRaises(ValueError):
            await live.stream(ws, "en", audio, 1, 2)
        audio.end.assert_called_once()
        audio.play.assert_not_called()

    async def test_unbound_runtime_uses_live_and_releases_devices_for_media(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = {"language": "pl", "wake": "manual"}
            with patch.object(live, "read_settings", return_value=settings):
                onboard = Mock(bound=None)
                onboard.ready_for.return_value = False
                onboard.snapshot.return_value = {}
                runtime = Runtime("test", 0, VoiceConfig(Path(folder) / "stock"), onboarding=onboard)
            self.addCleanup(runtime.mouth_sender.close)
            runtime.withdraw_motion = AsyncMock()
            runtime.bench = Mock()
            app = SimpleNamespace(start=AsyncMock(return_value=True), shutdown=AsyncMock(),
                                  _duck_session=None, connected=False)
            runtime.build_application = Mock(return_value=app)
            cards = [{"key": "usb:a", "card": "1", "input": True, "output": True}]
            with patch("voice_process.usb_audio_cards", return_value=cards):
                runtime.session = asyncio.create_task(runtime.chat_session(runtime.config.get()))
                try:
                    async with asyncio.timeout(1):
                        while runtime.info["state"] != "idle":
                            await asyncio.sleep(.01)
                    self.assertIsNone(runtime.info["bound"])
                    self.assertTrue(runtime.audio_ready)
                    onboard.ready_for.assert_not_called()
                finally:
                    await runtime.pause_for_media()
            app.shutdown.assert_awaited_once()
            self.assertFalse(runtime.audio_ready)
            self.assertEqual(runtime.info["state"], "media")

    async def test_manual_stop_closes_a_session_even_in_continuous_silence(self):
        queue = asyncio.Queue()
        sent = []
        ready = asyncio.Event()
        queue.put_nowait('{"type":"session.started"}')

        async def send(raw):
            sent.append(json.loads(raw)["type"])
            if sent[-1] == "session.close":
                queue.put_nowait('{"type":"session.closed"}')

        ws = SimpleNamespace(send=send, recv=queue.get)
        audio = Mock(begin=AsyncMock(side_effect=ready.set), read=asyncio.Queue().get)
        task = asyncio.create_task(live.stream(ws, "pl", audio, 30, 300))
        await asyncio.wait_for(ready.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        audio.end.assert_called_once()
        self.assertEqual(sent, ["session.start", "session.close"])

    async def test_wake_detection_is_local_and_independent_of_conversation_language(self):
        detector = Mock()
        driver = SimpleNamespace(AudioCodec=Mock(return_value=Mock()))
        with (patch.dict(sys.modules, {"audio_codec": driver, "apps.ai.wakeword_manager": detector}),
              patch("asyncio.start_unix_server", return_value=Mock(wait_closed=AsyncMock())),
              patch.object(live, "converse", new_callable=AsyncMock) as connect):
            for wake, filename in (("hey-ducky", "hey_ducky.onnx"), ("xiaoya", "xiaoya.onnx")):
                runtime = Mock(live={"language": "pl", "wake": wake})
                runtime.gate.busy.return_value = False
                app = LiveApplication(runtime, DEFAULTS, 1, 2, 1)
                await app.start()
                options = detector.WakeWordManager.call_args.kwargs
                self.assertTrue(options["model_path"].endswith(filename))
                self.assertTrue(options["shared_input"])
                connect.assert_not_awaited()
                options["on_wakeup"]()
                await asyncio.sleep(0)
                await asyncio.wait_for(app.task, 2)
                connect.assert_awaited_once_with("pl", app)
                await app.shutdown()
                connect.reset_mock()

    async def test_actual_xgo_codec_streams_pcm_and_schedules_the_beak(self):
        # Use the real capture worker, speaker queue and DAC callback. Substitute
        # devices and native dependencies so the test cannot access a microphone.
        import importlib.util

        from capture_channels import CaptureChannels
        from speech_mouth import SpeechMouthPublisher

        vendor = ROOT / "python/vendor/luwu_os/apps/voice_chat/audio_codec.py"
        spec = importlib.util.spec_from_file_location("test_codec", vendor)
        codec = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"opuslib": Mock(), "sounddevice": Mock()}):
            spec.loader.exec_module(codec)
        with (patch.dict(sys.modules, {"audio_codec": codec}),
              patch.object(codec, "LocalAEC") as echo):
            echo.return_value.available = False
            runtime = Mock(live={"language": "pl", "wake": "manual"})
            runtime.mouth = SpeechMouthPublisher(Mock())
            runtime.volume.pcm.side_effect = lambda pcm, **kw: pcm
            runtime.capture_channels = CaptureChannels(2, "right")
            app = LiveApplication(runtime, DEFAULTS, 1, 2, 2)
            audio = app.audio
            try:
                audio.start()
                with patch.object(audio, "play_wav"):
                    await app.begin()
                stamp = SimpleNamespace(currentTime=1., inputBufferAdcTime=1., outputBufferDacTime=1.18)
                audio._input_callback(b"\x00\x00\x34\x12" * 320, 320, stamp, None)
                block = await asyncio.wait_for(app.read(), 1)
                self.assertEqual(block, b"\x34\x12" * 320)
                app.play(block)
                output = bytearray(640)
                audio._output_callback(output, 320, stamp, None)
                self.assertEqual(output, block)
                self.assertEqual(runtime.mouth.frames[-1][1], block)
                app.end()
                self.assertIsNone(runtime.mouth.context)
                self.assertFalse(audio._capture_enabled)
            finally:
                await app.shutdown()

    async def test_local_controls_bounded_capture_and_playback(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            root = Path(folder)
            await self.exercise_adapter(root)

    async def exercise_adapter(self, root):
        settings = {"language": "pl", "wake": "manual"}
        runtime = Mock(live=settings)
        runtime.status.return_value = {"state": "idle"}
        runtime.mouth.context = None
        runtime.gate.busy.return_value = False
        codec = Mock(_play_pcm_lock=threading.Lock(), _play_pcm_buf=b"")
        adapter = SimpleNamespace(AudioCodec=Mock(return_value=codec))
        started = asyncio.Event()

        async def conversation(language, audio):
            self.assertEqual(language, "auto")
            await audio.begin()
            started.set()
            await asyncio.Future()

        async def command(action, code=None):
            reader, writer = await asyncio.open_unix_connection(str(live.SOCKET))
            writer.write(json.dumps({"command": action, "code": code}).encode() + b"\n")
            result = await reader.readline()
            writer.close()
            await writer.wait_closed()
            return json.loads(result)

        with (patch.dict(sys.modules, {"audio_codec": adapter,
                                       "apps.ai.wakeword_manager": Mock()}),
              patch.object(live, "SETTINGS", root / "live.json"),
              patch.object(live, "SOCKET", root / "live.sock"),
              patch.object(live, "converse", side_effect=conversation) as connect):
            live.write_private(live.SETTINGS, json.dumps(settings))
            app = LiveApplication(runtime, DEFAULTS, 1, 2, 1)
            await app.start()
            try:
                connect.assert_not_called()
                self.assertIn("error", await command("language", "xx"))
                self.assertEqual((await command("language", "auto"))["language"], "auto")
                self.assertEqual(live.read_settings()["language"], "auto")
                await command("start")
                await asyncio.wait_for(started.wait(), 2)
                self.assertIn("error", await command("start"))
                for i in range(20):
                    app.capture(PCMEncoder.encode(bytes([i]) * 640, 320))
                await asyncio.sleep(0)
                self.assertEqual(app.queue.qsize(), 15)
                self.assertEqual(await app.read(), bytes([5]) * 640)
                # More than one second of silence can arrive at once after the cue.
                for _ in range(14):
                    app.play(bytes(3200))
                self.assertEqual(codec._play_pcm_buf, b"")
                runtime.mouth.begin.assert_not_called()
                app.play(b"\x01\x02")
                runtime.mouth.begin.assert_called_once_with(app._duck_session)
                self.assertEqual(codec._play_pcm_buf, b"\x01\x02")
                app.play(bytes(3200))
                app.play(bytes(3200))
                self.assertEqual(codec._play_pcm_buf, b"\x01\x02" + bytes(3200))
                with self.assertRaises(BufferError):
                    app.play(b"\x01" * 32000)
                stale = app.queue
                await command("stop")
                app.enqueue(stale, b"stale")
                self.assertIsNone(app.queue)
                self.assertIsNone(app._duck_session)
                self.assertFalse(app.connected)
                codec.clear_play_queue.assert_called_once()
                connect.assert_awaited_once()
            finally:
                await app.shutdown()
            codec.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
