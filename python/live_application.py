"""Adapter between the existing XGO voice child and an opt-in GPT-Live session."""
import asyncio
import contextlib
import json
import time

import live_voice as live
from live_motion import CONTINUOUS, controller_kind, permitted
from local_ipc import request
from audio_devices import CaptureGain, aec_playback_transform
from voice_application import WAKE_CUE
from voice_config import wake_profile


class PCMEncoder:
    """The codec already performs channel selection, echo cancellation and gain."""
    @staticmethod
    def encode(pcm, frames):
        if len(pcm) != frames * 2:
            raise ValueError("Expected mono PCM16")
        return pcm


class LiveApplication:
    def __init__(self, runtime, cfg, input_device, output_device, channels):
        from audio_codec import AudioCodec

        self.runtime = runtime
        self.settings = runtime.live
        self.wake_enabled = cfg["enable_wakeword"]
        self.loop = asyncio.get_running_loop()
        self.connected = self._closing = False
        self.task = self.server = self.wakeword = self._duck_session = None
        self.queue = None
        self.last_error = self.active_language = None
        self.mouth = runtime.mouth if cfg["tts_mouth_enabled"] else None
        self.audio = audio = AudioCodec(
            input_device=input_device, output_device=output_device, input_channels=channels,
            input_rate=16000, output_rate=16000, frame_ms=20,
            input_latency=.16, output_latency=.18, aec_ref_delay_ms=260,
        )
        # Only this codec instance bypasses Opus. Keep the vendor sources intact.
        audio.opus_encoder = PCMEncoder()
        audio.input_downmix = runtime.capture_channels.pcm
        audio.input_transform = CaptureGain(cfg["input_gain_db"]).pcm
        audio.on_audio_frame = self.capture
        audio.on_output_stall = runtime._on_output_stall
        self.apply_aec_enabled(cfg["enable_aec"])
        audio.output_transform = aec_playback_transform(
            runtime.volume, cfg["aec_output_headroom_db"],
            lambda: audio.aec_enabled and self.connected, knee_volume=30,
        )
        if self.mouth:
            audio.output_observer = self.mouth.observe
            audio.output_reset_observer = self.mouth.stop

    def apply_aec_enabled(self, enabled):
        self.audio.aec_enabled = self.aec_enabled = bool(enabled and self.audio.aec.available)

    async def start(self):
        self.audio.start()
        if self.wake_enabled and self.settings["wake"] != "manual":
            from apps.ai.wakeword_manager import WakeWordManager

            custom = self.settings["wake"] == "custom"
            if custom:
                _, profile = self.runtime.custom_wake
            else:
                region = "global" if self.settings["wake"] == "hey-ducky" else "cn"
                _, profile = wake_profile({"cloud_region": region})
            self.wakeword = WakeWordManager(
                on_wakeup=lambda: self.loop.call_soon_threadsafe(self.activate),
                shared_input=True, backend="onnx" if custom else "auto", **{k: profile[k] for k in (
                    "model_path", "input_scale", "threshold", "stride_duration", "cooldown_sec")},
            )
            self.audio.open_input()
            if self.audio.input_stream is None:
                raise OSError("Microphone unavailable")
            self.listen()
        self.server = await asyncio.start_unix_server(self.control, path=str(live.SOCKET), limit=512)
        return True

    def listen(self):
        if self.wakeword:
            self.audio.on_idle_audio = self.wakeword.feed_pcm
            if not self.wakeword.start():
                raise RuntimeError("Wake model unavailable")

    async def control(self, reader, writer):
        try:
            async with asyncio.timeout(2):
                request = json.loads(await reader.readline())
                action = request["command"]
                if action == "start":
                    if not self.activate():
                        raise ValueError("Busy")
                elif action == "stop":
                    await self.stop()
                elif action == "language":
                    updated = live.validate(dict(self.settings, language=request["code"]))
                    if live.read_settings() != self.settings:
                        raise ValueError("Restart after changing the provider")
                    live.write_private(live.SETTINGS, json.dumps(updated))
                    self.settings.update(updated)
                elif action != "status":
                    raise ValueError("Unknown command")
                result = dict(state=self.runtime.status()["state"], **self.settings,
                              connected=self.connected, active_language=self.active_language, last_error=self.last_error)
        except (OSError, ValueError, KeyError, TypeError, TimeoutError):
            result = {"error": "Request failed. Check status, settings and app restart."}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()

    def activate(self):
        if self._closing or self.task is not None or self.runtime.gate.busy():
            return False
        self.last_error = None
        self.runtime.update(state="connecting", message="Opening GPT-Live.")
        self.active_language = self.settings["language"]
        self.task = self.loop.create_task(self.conversation(self.active_language))
        return True

    @property
    def motion_enabled(self):
        return self.runtime.live_motion is True

    @property
    def travel_enabled(self):
        return self.runtime.live_travel is True

    async def preset(self, kind, *, travel_only=False):
        session, issued = self._duck_session, time.monotonic()
        if kind == "stop":
            self._last_stop = issued

        def submit():
            with self.runtime.motion_lock:
                if kind != "stop" and issued <= getattr(self, "_last_stop", 0.):
                    return {"status": "cancelled"}
                if not permitted(self, kind):
                    return {"status": "disabled"}
                if (not self.connected or self._closing or session is None
                        or session != self._duck_session or not self.runtime.config.get()['enabled']):
                    return {"status": "session_ended"}
                body = dict(kind=kind, session=session, issued_at=issued)
                if travel_only:
                    body['travel_only'] = True
                return request(self.runtime.motion_port, self.runtime.token, '/live-preset', body, .6)

        try:
            result = await asyncio.to_thread(submit)
        except ValueError as error:
            reason = str(error)
            if reason not in {"Gamepad active", "Motion busy", "Low battery", "Stand first",
                              "Robot or controls unavailable", "Already sitting", "Already active",
                              "voice session ended or heartbeat is stale"}:
                reason = "Controller rejected the request"
            return dict(action=kind, status="rejected", message=reason)
        except OSError:
            return dict(action=kind, status="unknown", message="No controller reply. Do not retry.")

        if result["status"] != "accepted":
            return dict(action=kind, status=result["status"])
        if kind in CONTINUOUS:
            # Let the model listen for stop immediately. The motion process
            # owns the deadline and cancels on loss of the session heartbeat.
            return dict(action=kind, status="started", max_seconds=result["duration_s"])
        # Release the submission lock while waiting so stop and revocation can interrupt.
        deadline = time.monotonic() + min(7., result["duration_s"] + 1.)
        while self.connected and session == self._duck_session and time.monotonic() < deadline:
            await asyncio.sleep(.25)
            try:
                state = await asyncio.to_thread(request, self.runtime.motion_port, self.runtime.token,
                                                "/state", None, .5)
            except (OSError, ValueError):
                break
            control = state["control"]
            for job in [control["action"], *control["recent_actions"]]:
                if not job or job["id"] != result["action_id"] or job["kind"] != controller_kind(kind):
                    continue
                status = job["state"]
                if status == "completed":
                    message = ("Stable stance confirmed." if kind == "stand" else
                               "Timed action ended. Physical outcome unverified.")
                    return dict(action=kind, status=status, message=message)
                if status in ("blocked", "cancelled", "failed"):
                    message = ("Stable stance not confirmed in time." if kind == "stand" and
                               status == "failed" else "Controller interrupted the action.")
                    return dict(action=kind, status=status, message=message)
        return dict(action=kind, status="unconfirmed", message="No final confirmation. Do not retry.")

    async def conversation(self, language):
        try:
            self.audio.on_idle_audio = None
            if self.wakeword:
                await asyncio.to_thread(self.wakeword.stop)
            await live.converse(language, self)
        except Exception as exc:  # noqa: BLE001 - isolate provider failures from the robot
            # Neither upstream messages nor credentials belong in cockpit logs.
            self.last_error = type(exc).__name__
        finally:
            self.end()
            self.task = self.active_language = None
            if not self._closing:
                if self.wakeword:
                    self.listen()
                else:
                    self.audio.close_input()
                self.runtime.update(state="idle", message=(
                    "GPT-Live unavailable. Check key, network and audio." if self.last_error
                    else "GPT-Live ready."))

    async def begin(self):
        self.audio.open_input()
        if self.audio.input_stream is None:
            raise OSError("Microphone unavailable")
        self._duck_session = time.monotonic_ns()
        self.audio.play_wav(str(WAKE_CUE))
        async with asyncio.timeout(3):
            while not self.audio.is_playback_idle():
                await asyncio.sleep(.02)
        self.queue = asyncio.Queue(maxsize=15)
        self.connected = True
        self.audio.set_capture_enabled(True, after_playback=time.monotonic())
        self.runtime.update(state="listening", message="Audio is streaming to OpenAI.")

    def capture(self, pcm):
        queue = self.queue
        if queue is not None:
            self.loop.call_soon_threadsafe(self.enqueue, queue, pcm)

    def enqueue(self, queue, pcm):
        if queue is not self.queue:
            return
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(pcm)

    async def read(self):
        return await asyncio.wait_for(self.queue.get(), 3)

    def play(self, pcm):
        if not self.connected:
            return
        # Live starts sending 100 ms silence packets during the wake cue.
        # The DAC already emits silence when idle. Don't replay that backlog
        # or let it delay speech. Keep short gaps between queued speech frames.
        silent = not pcm.strip(b"\0")
        with self.audio._play_pcm_lock:
            queued = len(self.audio._play_pcm_buf)
            if silent and (not queued or queued >= 3200 or queued + len(pcm) > 32000):
                return
            if queued + len(pcm) > 32000:
                raise BufferError("Speaker fell behind")
        # The vendor cue queue masks jaw activity. Stream speech through the same
        # DAC buffer as decoded speech to retain volume, AEC and beak timestamps.
        if not silent and self.mouth and self.mouth.context is None:
            self.mouth.begin(self._duck_session)
        with self.audio._play_pcm_lock:
            self.audio._play_pcm_buf += pcm

    def end(self):
        if self.connected or self._duck_session is not None:
            self.connected = False
            self.queue = self._duck_session = None
            self.audio.set_capture_enabled(False)
            self.audio.clear_play_queue(reset_aec=False)

    async def stop(self):
        task = self.task
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if self.task is task:  # Cancellation before the coroutine's first instruction.
                self.task = self.active_language = None
                self.runtime.update(state="idle", message="GPT-Live ready.")

    async def shutdown(self):
        self._closing = True
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        try:
            await self.stop()
        finally:
            await asyncio.to_thread(self.audio.close)
            if self.wakeword:
                await asyncio.to_thread(self.wakeword.cleanup)
