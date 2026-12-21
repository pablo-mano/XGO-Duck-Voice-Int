"""GPT-Live wire protocol and non-secret settings. No dependency on robot hardware."""
import asyncio
import base64
import contextlib
import hashlib
import json
import zipfile
import os
import tempfile
import time
from pathlib import Path

from app_paths import PRIVATE, VENDOR
from live_motion import MotionTools, delegation, physical_instructions

MODEL = "gpt-live-1.2"
URL = "wss://api.openai.com/v1/live/sessions"
LANGUAGES = {
    "auto": "Automatic", "pl": "Polish", "en": "English", "de": "German",
    "fr": "French", "es": "Spanish", "it": "Italian", "pt": "Portuguese",
    "uk": "Ukrainian", "nl": "Dutch", "zh": "Mandarin Chinese", "ja": "Japanese",
}
WAKE = {"hey-ducky": "Hey Ducky", "xiaoya": "小鸭小鸭", "manual": None, "custom": None}
SETTINGS = PRIVATE / "live.json"
KEY = PRIVATE / "openai.key"
SAVED = PRIVATE / "live.saved.json"
SOCKET = PRIVATE / "live.sock"
PERSONALITY = PRIVATE / "live-personality.json"
DEFAULT_VOICE = "marin"
PROMPT_LIMIT = 1200
# Built-in names from the Live session audio.output.voice schema.
VOICES = (
    "aabha", "alloy", "ash", "bailin", "ballad", "beacon", "bossa", "brise",
    "calandria", "cedar", "cinder", "compas", "coral", "delta", "destello", "echo",
    "flitz", "gleam", "halo", "harema", "hornero", "juni", "lino", "luciernaga",
    "marin", "meridian", "nader", "nira", "noeul", "nuri", "orkun", "pearl",
    "quartz", "ripple", "sage", "sandeul", "senda", "shida", "shimmer", "sillage",
    "stone", "tanyang", "tempo", "verse", "vesper", "willow", "yaz", "yomna",
)


def default_prompt(language):
    if language == "pl":
        return ("Jesteś Kropką, przyjazną małą kaczką robotem. Mów naturalnie, ciepło i z humorem. "
                "Odpowiadaj krótko, zwykle jednym lub dwoma zdaniami.")
    return ("You are Kropka, a friendly little robot duck. Be playful and concise, usually "
            "one or two sentences.")


def validate_personality(data):
    if not isinstance(data, dict) or set(data) != {"voice", "prompt"} or data["voice"] not in VOICES:
        raise ValueError("Choose a supported voice and supply a prompt.")
    prompt = data["prompt"]
    # Match the browser's textarea maxlength, including surrogate pairs.
    if (not isinstance(prompt, str) or len(prompt.encode("utf-16-le")) > 2 * PROMPT_LIMIT
            or any(ord(ch) < 32 and ch not in "\n\r\t" for ch in prompt)):
        raise ValueError("Invalid personality prompt.")
    return dict(voice=data["voice"], prompt=prompt.strip())


def read_personality():
    try:
        return validate_personality(json.loads(PERSONALITY.read_text()))
    except FileNotFoundError:
        return dict(voice=DEFAULT_VOICE, prompt="")


def personality_panel(language):
    return dict(read_personality(), voices=VOICES, default_voice=DEFAULT_VOICE,
                default_prompt=default_prompt(language), limit=PROMPT_LIMIT)


def validate(settings):
    if (not isinstance(settings, dict) or set(settings) != {"language", "wake"}
            or not isinstance(settings["language"], str) or settings["language"] not in LANGUAGES
            or not isinstance(settings["wake"], str) or settings["wake"] not in WAKE):
        raise ValueError("Invalid Live settings. Run tools/live-voice.py enable again.")
    return settings


def read_settings():
    try:
        return validate(json.loads(SETTINGS.read_text()))
    except FileNotFoundError:
        return None


def write_private(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="wb" if isinstance(value, bytes) else "w", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(value)
            f.flush()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def wake_model_path(profile):
    digest = profile.get("sha256") if isinstance(profile, dict) else None
    if not isinstance(digest, str) or len(digest) != 64 or set(digest) - set("0123456789abcdef"):
        raise ValueError("Invalid model digest.")
    return PRIVATE / f"wake-{digest}.onnx"


def validate_wake(profile, model):
    path = wake_model_path(profile)
    phrase, threshold = profile.get("phrase"), profile.get("threshold")
    frontend = {name: hashlib.sha256((VENDOR / "model" / name).read_bytes()).hexdigest()
                for name in ("melspectrogram.onnx", "embedding_model.onnx")}
    expected = dict(backend="onnx", model_path="wake.onnx", sample_rate=16000,
                    window_seconds=2, input_scale=1., stride_duration=.08, cooldown_sec=2.,
                    frontend=frontend, sha256=hashlib.sha256(model).hexdigest())
    if (not model or any(profile.get(k) != v for k, v in expected.items())
            or not isinstance(phrase, str) or not 1 <= len(phrase.strip()) <= 64
            or not phrase.isprintable() or not isinstance(threshold, (float, int))
            or not .05 <= threshold <= .99):
        raise ValueError("Incompatible Wake Word Trainer export.")
    return phrase.strip(), dict(model_path=str(path), threshold=threshold, input_scale=1.,
                                stride_duration=.08, cooldown_sec=2.)


def read_custom_wake():
    profile = json.loads((PRIVATE / "custom-wake.json").read_text())
    return validate_wake(profile, wake_model_path(profile).read_bytes())


def install_wake(archive):
    """Install a trusted local Trainer export without extracting archive paths."""
    settings = read_settings()
    if not settings:
        raise ValueError("Enable GPT-Live first.")
    with zipfile.ZipFile(archive) as z:
        if (sorted(z.namelist()) != ["profile.json", "wake.onnx"]
                or z.getinfo("profile.json").file_size > 65536
                or z.getinfo("wake.onnx").file_size > 1048576):
            raise ValueError("Invalid Wake Word Trainer archive.")
        profile, model = json.loads(z.read("profile.json")), z.read("wake.onnx")
    phrase, _ = validate_wake(profile, model)
    # Publish the profile only after its content-addressed model is complete.
    write_private(wake_model_path(profile), model)
    write_private(PRIVATE / "custom-wake.json", json.dumps(profile))
    write_private(SETTINGS, json.dumps(dict(settings, wake="custom")))
    return phrase


def select_provider(config, current, choice):
    """Keep XGO region and binding independent of Live preferences."""
    region = config.region_status()
    if choice == "live":
        if current:
            return dict(region, changed=False, reconnecting=False)
        try:
            api_key()
        except (OSError, ValueError):
            raise ValueError("Configure the OpenAI key locally first.") from None
        settings = validate(json.loads(SAVED.read_text())) if SAVED.is_file() else {
            "language": "pl", "wake": "hey-ducky"}
        write_private(SETTINGS, json.dumps(settings))
    elif choice in ("cn", "global"):
        region = config.select_region(choice)
        if current is None:
            return region
        SETTINGS.replace(SAVED)
    else:
        raise ValueError("Unknown voice provider.")
    return dict(region, changed=True, reconnecting=True)


def api_key():
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        if KEY.is_symlink() or KEY.stat().st_mode & 0o077:
            raise ValueError("The key file must be private.")
        key = KEY.read_text().strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("Invalid OpenAI key.")
    return key


def start_event(language, motion=False, personality=None, travel=False):
    profile = (validate_personality(personality) if personality is not None else
               dict(voice=DEFAULT_VOICE, prompt=""))
    prompt = profile["prompt"] or default_prompt(language)
    name = LANGUAGES[language]
    if language == "auto":
        rule = ("Reply in the language of the user's last clear sentence. Switch when they "
                "switch languages. Ignore isolated names, noise and the wake phrase. "
                "If their language is unclear, use Polish.")
    elif language == "pl":
        rule = ("Zawsze odpowiadaj po polsku. "
                "Angielskie nazwy i słowo wybudzające nie zmieniają języka rozmowy.")
    else:
        rule = f"Always speak {name}, even after a foreign name or a wake phrase in another language."
    return {"type": "session.start", "event_id": "duck_start", "session": {
        "model": MODEL, "store": False, "speech_eagerness": "medium",
        "instructions": (
            prompt + "\n\nWait for the human to speak. Ask for clarification when uncertain. "
            + physical_instructions(motion, travel) + rule
        ),
        "audio": {"format": {"type": "audio/pcm", "rate": 16000}, "output": {"voice": profile["voice"]}},
        "delegation": delegation(motion, travel) if motion or travel else {"type": "client"},
    }}


async def converse(language, audio, *, idle=30, limit=300):
    """Open exactly one billable session. Never reconnect without another activation."""
    from websockets.asyncio.client import connect
    async with connect(URL, additional_headers={"Authorization": "Bearer " + api_key()},
                       compression=None, proxy=None, open_timeout=8, close_timeout=.25,
                       max_size=1024 * 1024, max_queue=8) as ws:
        return await stream(ws, language, audio, idle, limit)


async def stream(ws, language, audio, idle, limit):
    motion = getattr(audio, "motion_enabled", False) is True
    travel = getattr(audio, "travel_enabled", False) is True
    tools = MotionTools() if motion or travel else None

    async def send(event):
        await ws.send(json.dumps(event))

    async def upload():
        while True:
            block = await audio.read()
            await send({"type": "session.input_audio.append",
                        "audio": base64.b64encode(block).decode("ascii")})

    last_activity = time.monotonic()

    async def receive():
        if not tools:
            return await receive_events(None)
        async with asyncio.TaskGroup() as group:
            return await receive_events(group)

    async def receive_events(group):
        nonlocal last_activity
        pending = set()
        while True:
            event = json.loads(await ws.recv())
            kind = event["type"]
            if kind == "session.closed":
                for task in pending:
                    task.cancel()
                return event.get("usage")
            if kind == "error":
                raise RuntimeError("Live session error")
            if kind == "session.output_audio.delta":
                pcm = base64.b64decode(event["delta"], validate=True)
                if len(pcm) % 2:
                    raise ValueError("Incomplete PCM sample")
                if pcm:
                    audio.play(pcm)
            elif kind in ("session.input_transcript.delta", "session.output_transcript.delta"):
                if tools and tools.observe(event) and travel:
                    # The input transcript can arrive well before delegation.
                    # Never interrupt unrelated poses or manual control here.
                    stopped = await audio.preset("stop", travel_only=True)
                    if stopped["status"] != "idle":
                        print("[live-tool] transcript_stop", stopped["status"], flush=True)
                # Audio can be continuous silence.
                if event.get("delta", "").strip():
                    last_activity = time.monotonic()
            elif kind == "session.delegation.created":
                if tools:
                    tools.observe(event)
                elif event["delegation"].get("target", "client") == "client":
                    await send({"type": "session.commentary.append",
                                "delegation_id": event["delegation"]["id"],
                                "content": "Voice movement is off in Link AI. No action taken."})
            elif kind == "response.event" and tools:
                request = tools.completed(event)
                if request:
                    # Keep audio, cancellation and subsequent stop requests responsive.
                    task = group.create_task(tools.answer(*request, audio, send))
                    pending.add(task)
                    task.add_done_callback(pending.discard)

    async def timeout():
        while True:
            left = last_activity + idle - time.monotonic()
            if left <= 0:
                return
            await asyncio.sleep(left)

    await send(start_event(language, motion=motion, travel=travel, personality=read_personality()))
    async with asyncio.timeout(10):
        if json.loads(await ws.recv())["type"] != "session.started":
            raise RuntimeError("Live session rejected")
    timer = asyncio.timeout(limit)
    tasks = []
    closed = False
    usage = None
    try:
        async with timer:
            await audio.begin()
            last_activity = time.monotonic()
            receiver = asyncio.create_task(receive())
            tasks = [receiver, asyncio.create_task(upload()), asyncio.create_task(timeout())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                usage = receiver.result()
                closed = True
            for task in done:
                task.result()
    except TimeoutError:
        if not timer.expired():
            raise
    finally:
        audio.end()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # A web recording or battery alert may already be waiting for ALSA.
        if not closed:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(.35):
                    await send({"type": "session.close"})
                    while True:
                        final = json.loads(await ws.recv())
                        if final["type"] == "session.closed":
                            usage = final.get("usage")
                            break
    return usage
