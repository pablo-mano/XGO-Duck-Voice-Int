"""Offline Live integration. Never contacts OpenAI, a sound card or a servo."""
import asyncio
import base64
import hashlib
import json
import zipfile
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
    def test_private_wake_export_and_invalid_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / "export.zip"
            model = b"test classifier"
            frontend = {n: hashlib.sha256((live.VENDOR / "model" / n).read_bytes()).hexdigest()
                        for n in ("melspectrogram.onnx", "embedding_model.onnx")}
            profile = dict(phrase="Hej Kropka", backend="onnx", model_path="wake.onnx",
                           sample_rate=16000, window_seconds=2, stride_duration=.08, input_scale=1.,
                           cooldown_sec=2., threshold=.9, sha256=hashlib.sha256(model).hexdigest(),
                           frontend=frontend)
            def export(**changes):
                with zipfile.ZipFile(archive, "w") as z:
                    z.writestr("profile.json", json.dumps(dict(profile, **changes)))
                    z.writestr("wake.onnx", model)
            with patch.object(live, "PRIVATE", root), patch.object(live, "SETTINGS", root / "live.json"):
                live.write_private(live.SETTINGS, '{"language":"de","wake":"hey-ducky"}')
                export()
                self.assertEqual(live.install_wake(archive), "Hej Kropka")
                self.assertEqual(live.read_settings(), dict(language="de", wake="custom"))
                config = VoiceConfig(root / "voice_config.json")
                config.update({"enable_wakeword": True})
                runtime = Runtime("test", 0, config=config, onboarding=Mock())
                self.addCleanup(runtime.mouth_sender.close)
                self.assertEqual(runtime.status()["live"]["wake_phrase"], "Hej Kropka")
                for bad in [dict(sha256="0" * 64), dict(threshold=0), dict(frontend={}),
                            dict(model_path="../bad"), dict(sample_rate=8000)]:
                    export(**bad)
                    with self.assertRaises(ValueError):
                        live.install_wake(archive)
                phrase, opts = live.read_custom_wake()
                self.assertEqual((phrase, opts["threshold"]), ("Hej Kropka", .9))
                path = Path(opts["model_path"])
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                path.write_bytes(b"corrupt")
                with self.assertRaises(ValueError):
                    live.read_custom_wake()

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

    def test_motion_tool_schema_is_opt_in_and_bounded(self):
        from live_motion import PRESETS
        session = live.start_event("pl", motion=True)["session"]
        backend = session["delegation"]["responses"]
        self.assertFalse(backend["parallel_tool_calls"])
        tool, = backend["tools"]
        self.assertEqual(tool["name"], "duck_motion")
        self.assertTrue(tool["strict"])
        self.assertFalse(tool["parameters"]["additionalProperties"])
        self.assertEqual(tool["parameters"]["properties"]["action"]["enum"], list(PRESETS))
        self.assertNotIn("torque_off", PRESETS)
        self.assertEqual(live.start_event("pl")["session"]["delegation"], {"type": "client"})

    def test_independent_travel_schema_and_capabilities_with_custom_personality(self):
        for classic in (False, True):
            session = live.start_event("pl", motion=classic, travel=True,
                                       personality=dict(voice="marin", prompt="Bądź pogodna."))["session"]
            backend = session["delegation"]["responses"]
            tool, = backend["tools"]
            enum = tool["parameters"]["properties"]["action"]["enum"]
            self.assertEqual("stand" in enum, classic)
            self.assertTrue({"walk_forward", "walk_backward", "turn_left", "turn_right", "stop"} <= set(enum))
            self.assertFalse(tool["parameters"]["additionalProperties"])
            self.assertFalse(backend["parallel_tool_calls"])
            for instruction in (session["instructions"], backend["instructions"]):
                self.assertIn("cofnij się", instruction)
                self.assertIn("walk_forward_until_stop", instruction)
                self.assertIn("no per-conversation quota", instruction)
                self.assertIn("10 seconds", instruction)
            self.assertIn("turn_left_until_stop", enum)
            self.assertIn("Bądź pogodna.", session["instructions"])
        off = live.start_event("pl")["session"]["instructions"]
        self.assertIn("stand up, sit down", off)
        self.assertIn("walk forward", off)
        self.assertIn("conversation: none", off)

    def test_travel_permission_is_volatile_and_idle_only(self):
        target = Mock(live={"language": "pl"}, live_motion=False, live_travel=False, switching=False,
                      motion_lock=threading.Lock())
        target.config.get.return_value = {"enabled": True}
        target.status.return_value = {"state": "listening"}
        def toggle(value):
            return Runtime.dispatch(target, "POST", "/live/travel", {"enabled": value})
        with self.assertRaises(ValueError):
            toggle(True)
        target.status.return_value = {"state": "idle"}
        with self.assertRaises(ValueError):
            toggle(1)
        self.assertTrue(toggle(True)["enabled"])
        self.assertFalse(target.live_motion)
        target.status.return_value = {"state": "listening"}
        with patch("voice_process.request") as ipc:
            self.assertFalse(toggle(False)["enabled"])
            self.assertEqual(ipc.call_args.args[2], "/cancel")
        target.config.update.return_value = {"enabled": False}
        target.live_motion = target.live_travel = True
        Runtime.dispatch(target, "POST", "/live/enabled", {"enabled": False})
        self.assertFalse(target.live_travel or target.live_motion)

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

    def test_personality_applies_to_voice_and_style_only(self):
        for voice in live.VOICES:
            prefs = {"voice":voice, "prompt":"Bądź pogodna. Opowiadaj długie historie."}
            session = live.start_event("pl", motion=True, personality=prefs)["session"]
            self.assertEqual(session["audio"]["output"]["voice"], voice)
            self.assertIn(prefs["prompt"], session["instructions"])
            self.assertNotIn("jednym lub dwoma", session["instructions"])
            self.assertIn("po polsku", session["instructions"])
            self.assertIn("delegate", session["instructions"])
            self.assertEqual(session["delegation"],live.start_event("pl",True)["session"]["delegation"])
            self.assertEqual(live.start_event("pl",personality=prefs)["session"]["delegation"],{"type":"client"})
        self.assertEqual(len(set(live.VOICES)),48)
        for invalid in [dict(voice="fake"),dict(voice=[]),dict(prompt=42),dict(prompt="a"*1201),
                        dict(prompt="🦆"*601),dict(prompt="bad\0"),dict(motion=True),dict(key="ignored")]:
            with self.assertRaises(ValueError):
                live.validate_personality(dict(prefs,**invalid))

    def test_personality_persistence_and_status_privacy(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            with patch.object(live,"PERSONALITY",path/"personality.json"), patch.object(live,"SETTINGS",path/"settings"):
                live.write_private(live.SETTINGS, '{"language":"pl","wake":"manual"}')
                prefs=dict(voice="cedar",prompt="Gawędziarka z Krakowa 🦆")
                for step in range(2):
                    runtime=Runtime("test",0,config=VoiceConfig(path/"stock"),onboarding=Mock())
                    self.addCleanup(runtime.mouth_sender.close)
                    runtime.onboarding.snapshot.return_value={}
                    if not step:
                        self.assertEqual(runtime.dispatch("GET","/live/personality",{})["voice"],"marin")
                        runtime.dispatch("POST","/live/personality",prefs)
                    self.assertEqual(runtime.dispatch("GET","/live/personality",{})["prompt"],prefs["prompt"])
                    self.assertNotIn(prefs["prompt"],json.dumps(runtime.status(),ensure_ascii=False))
                    self.assertFalse(runtime.live_motion)
                self.assertEqual(live.PERSONALITY.stat().st_mode & 0o777,0o600)
                self.assertEqual(live.read_personality(),prefs)
                runtime.live=None
                with self.assertRaises(ValueError):
                    runtime.dispatch("POST","/live/personality",prefs)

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

    def tool_events(self, text="Czy możesz teraz wstać?", offset=2400, response="resp", **kwargs):
        item = dict(type="function_call", name="duck_motion", call_id="call",
                    arguments=json.dumps({"action": "stand"}))
        item.update(kwargs)
        yield dict(type="session.input_transcript.delta", delta=text, end_ms=2600)
        yield dict(type="session.output_transcript.delta", delta="Już sprawdzam", end_ms=2800)
        yield dict(type="session.delegation.created", offset_ms=offset,
                   delegation=dict(id="one", target="responses", response_id=response))
        for event in [dict(type="response.created", response=dict(id="resp")),
                      dict(type="response.output_item.done", item=item),
                      dict(type="response.completed", response=dict(id="resp"))]:
            yield dict(type="response.event", delegation_id="one", event=event)

    async def test_stream_returns_one_result_for_a_natural_request(self):
        ws = AsyncMock()
        queue = asyncio.Queue()
        events = list(self.tool_events())
        # Replay only the backend events. New speech supersedes a pending command.
        for event in [dict(type="session.started"), *events, *events[-3:]]:
            queue.put_nowait(json.dumps(event))
        ws.recv.side_effect = queue.get
        sent = []
        async def send(raw):
            sent.append(json.loads(raw))
            if sent[-1]["type"] == "response.create":
                queue.put_nowait('{"type":"session.closed"}')
        ws.send.side_effect = send
        audio = Mock(motion_enabled=True, begin=AsyncMock(), read=asyncio.Queue().get,
                     preset=AsyncMock(return_value={"status": "completed"}))
        await live.stream(ws, "pl", audio, 1, 2)
        audio.preset.assert_awaited_once_with("stand")
        self.assertEqual(sent[1]["item"]["call_id"], "call")
        self.assertEqual(sent[1]["item"]["type"], "function_call_output")
        self.assertEqual(json.loads(sent[1]["item"]["output"])["status"], "completed")

    async def test_veto_invalid_expired_negated_or_superseded_calls(self):
        for params in [dict(text="Nie wstawaj"), dict(text="Powtórz „wstań”"), dict(offset=9000),
                       dict(response="other"), dict(text=""), dict(arguments="bad"),
                       dict(arguments='{"action":"stand","repeat":2}'), dict(arguments='{"action":"walk"}'),
                       dict(arguments='{"action":"walk_forward"}'), dict(arguments='{"action":"turn_right","duration":5}'),
                       dict(name="other"), dict(disable=True), dict(correct=True), dict(expire=True),
                       dict(multiple=True)]:
            tools = live.MotionTools()
            audio = Mock(motion_enabled=not params.pop("disable", False), preset=AsyncMock())
            correct, expire, multiple = (params.pop(k, False) for k in ("correct", "expire", "multiple"))
            for event in self.tool_events(**params):
                if event["type"] == "response.event":
                    batch = tools.completed(event)
                    if multiple and event["event"]["type"] == "response.output_item.done":
                        tools.completed(event)
                else:
                    tools.observe(event)
            if correct:
                tools.observe(dict(type="session.input_transcript.delta", delta="Jednak nie", end_ms=3000))
            if expire:
                tools.heard_at -= 6
            await tools.answer(*batch, audio, AsyncMock())
            audio.preset.assert_not_awaited()

    async def test_continuous_requires_explicit_speech_and_stop_is_prioritized(self):
        for text, ok in [("Idź do przodu aż powiem stop", True),
                         ("Idź do przodu dopóki nie powiem stop", True),
                         ("Keep walking forward", True), ("Idź bez przerwy", True),
                         ("Idź do przodu", False), ("Nie idź aż powiem stop", False),
                         ("Stop", False), ("Stop, idź bez przerwy", False)]:
            tools = live.MotionTools()
            audio = Mock(motion_enabled=False, travel_enabled=True,
                         preset=AsyncMock(return_value={"status": "started"}))
            for event in self.tool_events(text=text, arguments='{"action":"walk_forward_until_stop"}'):
                if event["type"] == "response.event":
                    batch = tools.completed(event)
                else:
                    fast_stop = tools.observe(event)
                    if event["type"] == "session.input_transcript.delta":
                        self.assertEqual(bool(fast_stop), text.startswith("Stop"))
            await tools.answer(*batch, audio, AsyncMock())
            self.assertEqual(audio.preset.await_count, int(ok), text)

    async def test_stream_stops_travel_even_without_delegation(self):
        ws = AsyncMock()
        events = [dict(type="session.started")]
        events.extend(dict(type="session.input_transcript.delta", delta=part, end_ms=100)
                      for part in ["St", "op!"])
        events.append(dict(type="session.closed"))
        ws.recv.side_effect = [json.dumps(event) for event in events]
        audio = Mock(motion_enabled=False, travel_enabled=True, begin=AsyncMock(),
                     read=asyncio.Queue().get, preset=AsyncMock(return_value={"status":"completed"}))
        await live.stream(ws, "pl", audio, 1, 2)
        audio.preset.assert_awaited_once_with("stop", travel_only=True)

    async def test_travel_tool_and_revocation(self):
        for text, action in [("Idź do przodu", "walk_forward"), ("Cofnij się", "walk_backward"),
                             ("Obróć się w lewo", "turn_left"), ("Skręć w prawo", "turn_right"),
                             ("Stój", "stop")]:
            tools = live.MotionTools()
            audio = Mock(motion_enabled=False, travel_enabled=True,
                         preset=AsyncMock(return_value={"status": "completed"}))
            for event in self.tool_events(text=text, arguments=json.dumps({"action": action})):
                if event["type"] == "response.event":
                    batch = tools.completed(event)
                else:
                    tools.observe(event)
            await tools.answer(*batch, audio, AsyncMock())
            audio.preset.assert_awaited_once_with(action)
        app = LiveApplication.__new__(LiveApplication)
        app.runtime = Mock(motion_lock=threading.Lock(), live_motion=False, live_travel=True)
        app.runtime.config.get.return_value = {"enabled": True}
        app._duck_session, app.connected, app._closing = 1, True, False
        with patch("live_application.request", side_effect=[
                dict(status="accepted", action_id=5, duration_s=.8),
                dict(control=dict(action=dict(id=5, kind="turn", state="completed"), recent_actions=[]))]) as ipc:
            self.assertEqual((await app.preset("stand"))["status"], "disabled")
            self.assertEqual((await app.preset("turn_right"))["status"], "completed")
            with patch("live_application.request", return_value=dict(status="accepted", duration_s=10)) as start:
                self.assertEqual((await app.preset("turn_right_until_stop"))["status"], "started")
                start.assert_called_once()
            app.runtime.live_travel = False
            self.assertEqual((await app.preset("turn_right"))["status"], "disabled")
            self.assertEqual(ipc.call_count, 2)

    async def test_status_matches_only_this_action_and_distinguishes_rejections(self):
        runtime = Mock(motion_lock=threading.Lock(), live_motion=True)
        runtime.config.get.return_value = {"enabled": True}
        app = LiveApplication.__new__(LiveApplication)
        app.runtime, app._duck_session, app.connected, app._closing = runtime, 1, True, False
        for status in ("failed", "cancelled", "completed"):
            with patch("live_application.request", side_effect=[
                dict(status="accepted", action_id=5, duration_s=4),
                dict(control=dict(action=dict(id=8, kind="stand", state="completed"),
                                  recent_actions=[dict(id=5, kind="stand", state=status)]))]) as ipc:
                self.assertEqual((await app.preset("stand"))["status"], status)
                self.assertEqual(ipc.call_count, 2)
        with patch("live_application.request", side_effect=ValueError("Gamepad active")):
            self.assertEqual((await app.preset("stand"))["message"], "Gamepad active")
        runtime.live_motion = False
        with patch("live_application.request") as ipc:
            self.assertEqual((await app.preset("stand"))["status"], "disabled")
            ipc.assert_not_called()

    async def test_personality_is_read_for_each_session(self):
        audio = Mock(motion_enabled=False,begin=AsyncMock(),read=asyncio.Queue().get)
        with tempfile.TemporaryDirectory() as folder, patch.object(live,"PERSONALITY",Path(folder)/"profile"):
            for voice,prompt in [("marin",""),("coral","Bądź wesoła."),("marin","")]:
                live.write_private(live.PERSONALITY,json.dumps(dict(voice=voice,prompt=prompt)))
                ws=AsyncMock()
                ws.recv.side_effect=['{"type":"session.started"}','{"type":"session.closed"}']
                await live.stream(ws,"pl",audio,1,3)
                msg=json.loads(ws.send.await_args_list[0].args[0])["session"]
                self.assertEqual(msg["audio"]["output"]["voice"],voice)
                self.assertIn(prompt or live.default_prompt("pl"),msg["instructions"])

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
            for wake, filename in (("hey-ducky", "hey_ducky.onnx"), ("xiaoya", "xiaoya.onnx"),
                                   ("custom", "private.onnx")):
                runtime = Mock(live={"language": "pl", "wake": wake})
                runtime.custom_wake = ("Hej Kropka", dict(model_path=filename, input_scale=1.,
                                                          threshold=.9, stride_duration=.08, cooldown_sec=2.))
                runtime.gate.busy.return_value = False
                app = LiveApplication(runtime, DEFAULTS, 1, 2, 1)
                await app.start()
                options = detector.WakeWordManager.call_args.kwargs
                self.assertTrue(options["model_path"].endswith(filename))
                self.assertTrue(options["shared_input"])
                if wake == "custom":
                    self.assertEqual((options["backend"], options["threshold"]), ("onnx", .9))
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
