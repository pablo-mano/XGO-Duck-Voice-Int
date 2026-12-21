"""Train a binary ONNX classifier on the same two-second windows used by XGO."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unicodedata
import wave
import zipfile

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper
import onnxruntime as ort

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parent / "python"
VENDOR = RUNTIME / "vendor/luwu_os"
os.environ["LUWU_ROOT"] = str(VENDOR)
sys.path.insert(0, str(VENDOR))
from apps.ai.wakeword_manager import WakeWordManager

RATE, WINDOW, HOP = 16000, 32000, 1280
WORK = HERE / "workspace"


def phrase(text):
    text = " ".join(unicodedata.normalize("NFC", text).split())
    if not (2 <= len(text) <= 40 and all(c.isalpha() or c in " -" for c in text)
            and text[0].isalpha() and text[-1].isalpha()):
        raise ValueError("Wpisz od 2 do 40 znaków. Użyj liter, spacji lub łącznika.")
    return text


def project(text):
    key = sha256(phrase(text).casefold().encode()).hexdigest()[:20]
    path = WORK / key
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (path / 'phrase.txt').write_text(phrase(text))
    return path


def decode(raw):
    with wave.open(io.BytesIO(raw), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
            raise ValueError("Potrzebny jest dźwięk mono PCM16 16 kHz.")
        return np.frombuffer(wav.readframes(RATE * 6), dtype="<i2").astype("f") / 32768


def wav_bytes(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", ""))
        wav.writeframes(pcm)
    return buf.getvalue()


def trim(x):
    # Leave a little context on either side of the voiced portion.
    energy = np.sqrt(np.mean(x[:len(x)//160*160].reshape(-1, 160)**2, axis=1))
    if not len(energy) or energy.max() < .002:
        raise ValueError("Nagranie jest zbyt ciche. Spróbuj bliżej mikrofonu.")
    active = np.where(energy > max(.001, energy.max() * .062))[0]
    return x[max(0, active[0]-3)*160:(active[-1]+4)*160]


def clean_positive(x):
    x = trim(x)
    if len(x) < 2400 or len(x) > 30000:
        raise ValueError("Wypowiedz hasło raz, w czasie krótszym niż 1,8 s.")
    return x


def voice_available():
    if sys.platform != "darwin":
        return False
    voices = subprocess.check_output(["/usr/bin/say", "-v", "?"], text=True)
    return any(line.startswith("Zosia ") for line in voices.splitlines())


def synth(text, rate):
    with tempfile.TemporaryDirectory() as folder:
        src, dst = Path(folder)/"clip.aiff", Path(folder)/"clip.wav"
        subprocess.run(["/usr/bin/say", "-v", "Zosia", "-r", str(rate), "-o", src,
                        phrase(text)], check=True, timeout=12, capture_output=True)
        subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000",
                        "-c", "1", src, dst], check=True, timeout=12, capture_output=True)
        return trim(decode(dst.read_bytes()))


def confusers(text):
    words = text.lower().split()
    items = ["Hej", "Cześć", "Dzień dobry", "Chodź tutaj", "Wstań proszę", "Kaczka",
             "Halo", "Hej Ducky", "Co robisz", "Hej kotku", "Kto tam", "Hej Kropelka",
             "Tropka", "Kropki", "Hej kotka", "Chodź do mnie", "Proszę", "Kropla",
             "Kropka", "Zatrzymaj się", "Hej robot", "To jest proste", "Hej szopka", "Moja kaczka", "Co to za ptak", "Widzisz mnie",
             "Gdzie jest moja kaczka", "Proszę usiąść", "Chcesz się bawić", "Czy jesteś gotowa",
             "Jaka pogoda", "Hej kotek", "Włącz światło", "Zrób przewrót", "Czekaj chwilę",
             "Co mam zrobić", "No dobrze", "Pora na spacer", "To jest kropelka",
             "Słyszysz mnie", "Jeszcze raz", "Powiedz coś", "W lewo", "Spokojnie",
             "Raz dwa trzy", "Dzisiaj pada deszcz", "Hejka", "Jesteś robotem",
             "Porozmawiajmy", "Kotek śpi", "Tak", "Nie", "Kawa gotowa", "Hej mała",
             "Proszę bardzo", "Kto to powiedział", "Chodź no tu", "Wszystko gra"]
    if len(words) > 1:
        items += [words[0], " ".join(words[1:]), "Halo " + words[-1], words[0] + " Ania"]
    return sorted({w.lower() for w in items if len(w) >= 2 and
                   not re.search(r"\b"+re.escape(text.lower())+r"\b", w.lower())})


@lru_cache(maxsize=1)
def frontend():
    model = WakeWordManager(model_path=str(RUNTIME/"models/hey_ducky.onnx"),
                            input_scale=1., backend="onnx", stride_duration=.08)
    if not model._load_model():
        raise RuntimeError("Nie udało się załadować modeli dźwięku XGO.")
    return model


def features(x):
    model = frontend()
    assert x.shape == (WINDOW,)
    return model._compute_embeddings(model._compute_mel(x))[-16:]


def windows(x):
    # Simulate continuous capture, including wake detections just after the phrase.
    padded = np.pad(x, (WINDOW - HOP, HOP * 6))
    return np.stack([features(padded[i:i+WINDOW]) for i in range(0, len(padded)-WINDOW+1, HOP)])


def session(model):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = opts.inter_op_num_threads = 1
    return ort.InferenceSession(model, opts, providers=["CPUExecutionProvider"])


def scores(detector, x):
    return detector.run(None, {"features": windows(x)})[0][:, 0]


def variant(x, positive, rng):
    speed = rng.uniform(.86, 1.17)
    x = np.interp(np.arange(0, len(x), speed), np.arange(len(x)), x)
    x = x[:WINDOW]
    delay = .4 if positive else (.12 if rng.random() < .58 else 1.3)
    shift = min(WINDOW-len(x), int(rng.uniform(0, delay)*RATE))
    y = np.zeros(WINDOW)
    y[WINDOW-shift-len(x):WINDOW-shift] = x
    y *= rng.uniform(.07, .90) / max(.01, abs(y).max())
    for _ in range(rng.integers(0, 4)):
        delay = rng.integers(240, 2800)
        y[delay:] += y[:-delay] * rng.uniform(.04, .24)
    noise = rng.normal(0, 10**rng.uniform(-4.5, -2.0), WINDOW)
    return np.clip(y + noise, -1, 1).astype("f")


def fit(x, y, rng):
    """Two dense layers, more negatives than positives and Adam. Fold normalization into W."""
    x = x.reshape(len(x), -1).astype("f")
    y = y.reshape(-1, 1).astype("f")
    mu = x.mean(axis=0)
    scale = np.maximum(x.std(axis=0), .1)
    x = (x-mu)/scale
    params = [rng.normal(0, .025, (1536, 32)).astype("f"), np.zeros(32, "f"),
              rng.normal(0, .12, (32, 1)).astype("f"), np.zeros(1, "f")]
    m, v = [[np.zeros_like(p) for p in params] for _ in range(2)]
    w, b, h, c = params
    t = 0
    for _ in range(24):
        order = rng.permutation(len(x))
        for start in range(0, len(x), 48):
            ids = order[start:start+48]
            a = x[ids]
            z = np.maximum(0, np.einsum("ij,jk->ik", a, w) + b)
            d = (1/(1+np.exp(-np.clip(z @ h+c, -35, 35))) - y[ids])/len(ids)
            dz = (d @ h.T) * (z > 0)
            grads = [np.einsum("ij,ik->jk", a, dz) + .0003*w, dz.sum(0), z.T @ d + .0003*h, d.sum(0)]
            t += 1
            for i, grad in enumerate(grads):
                m[i] = .9*m[i] + .1*grad
                v[i] = .999*v[i] + .001*grad**2
                params[i] -= .002 * (m[i]/(1-.9**t))/(np.sqrt(v[i]/(1-.999**t))+1e-8)
    w /= scale[:, None]
    b -= np.einsum("i,ij->j", mu, w)
    if not all(np.isfinite(a).all() for a in params):
        raise ValueError("Nieprawidłowe wagi modelu.")
    return params


def export(params):
    nodes = [helper.make_node("Flatten", ["features"], ["flat"], axis=1),
             helper.make_node("Gemm", ["flat", "w", "b"], ["z"]),
             helper.make_node("Relu", ["z"], ["a"]),
             helper.make_node("Gemm", ["a", "h", "c"], ["logits"]),
             helper.make_node("Sigmoid", ["logits"], ["score"])]
    graph = helper.make_graph(nodes, "DuckWake",
        [helper.make_tensor_value_info("features", TensorProto.FLOAT, ["batch",16,96])],
        [helper.make_tensor_value_info("score", TensorProto.FLOAT, ["batch",1])],
        initializer=[numpy_helper.from_array(p, name) for p, name in zip(params, "wbhc")])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=9)
    onnx.checker.check_model(model)
    return model.SerializeToString()


def partition(clips, rng):
    ids = rng.permutation(len(clips))
    split = min(len(clips)//4, 12)
    return [clips[i] for i in ids[split:]], [clips[i] for i in ids[:split]]


def train(text, folder, synthetic, count, progress):
    rng = np.random.default_rng(412)
    positives, negatives, held = [], [], []
    own = {}
    for kind, target in [("yes", positives), ("no", negatives)]:
        files = sorted(folder.glob(kind+"-*.wav"))
        data = [decode(p.read_bytes()) for p in files]
        if kind == "yes":
            data = [clean_positive(x) for x in data]
        base, validation = partition(data, rng)
        own[kind] = base
        target.extend(base)
        held.extend((kind == "yes", "mic", x) for x in validation)
    if synthetic:
        if not voice_available():
            raise ValueError("Brak głosu Zosia. Wyłącz syntezę i użyj własnych nagrań.")
        for rate in (120, 137, 153, 168, 185, 201, 213, 225, 144, 178, 192):
            progress(5, "Generuję polskie przykłady")
            clip = synth(text, rate)
            if len(clip) > 30000:
                continue
            if rate in (144, 178, 192):
                held.append((True, "tts", clip))
            else:
                positives.append(clip)
        words = confusers(text)
        parts = text.lower().split()
        hard = {"hej kropelka", "gdzie jest moja kaczka", "hej kotka", "hej szopka"}
        if len(parts) > 1:
            hard.update((" ".join(parts[:-1]), " ".join(parts[1:])))
        hard = {w for w in hard if len(w) > 1 and text.lower() not in w}
        tasks = [(w, int(rng.integers(140, 190)), i % 4 == 1 and w not in hard)
                 for i, w in enumerate(words)]
        tasks += [(w, r, False) for w in sorted(hard) for r in (133, 166, 204)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            clips = pool.map(lambda a: synth(a[0], a[1]), tasks)
            for i, (clip, (_, _, hold)) in enumerate(zip(clips, tasks)):
                progress(9+int(10*i/len(tasks)), "Generuję przykłady polskiej mowy")
                if hold:
                    held.append((False, "tts", clip))
                else:
                    negatives.append(clip)
    if min(len(positives), len(negatives)) < 3:
        raise ValueError("Dodaj przynajmniej 4 nagrania z każdej grupy lub wybierz krótsze hasło i syntezę.")
    # Split original recordings before any augmentation.
    negatives += [np.zeros(RATE, "f")]
    rows, labels = [], []
    for i in range(count):
        if i % 8 == 0:
            progress(20+int(65*i/count), f"Analizuję dźwięk · {i} / {count}")
        yes = i % 3 == 0
        batch = positives if yes else negatives
        personal = own["yes" if yes else "no"]
        if personal and rng.random() < .48:
            batch = personal
        x = batch[rng.integers(len(batch))]
        if not yes and rng.random() < .43:
            # Negative windows also include the first syllables of ordinary speech.
            x = x[:int(rng.uniform(.15, .95)*len(x))]
        if not yes and len(x) > WINDOW:
            start = rng.integers(len(x)-WINDOW+1)
            x = x[start:start+WINDOW]
        rows.append(features(variant(x, yes, rng)))
        labels.append(yes)
    progress(86, "Trenuję klasyfikator")
    model = export(fit(np.stack(rows), np.array(labels), rng))
    detector = session(model)
    checks = []
    for i, (positive, origin, clip) in enumerate(held):
        progress(90+int(9*i/len(held)), "Sprawdzam odłożone nagrania")
        score = float(scores(detector, clip).max())
        if not 0 <= score <= 1:
            raise ValueError("Nieprawidłowy wynik klasyfikatora.")
        checks.append(dict(positive=positive, source=origin, score=score))
    profile = dict(phrase=text, sample_rate=RATE, window_seconds=2, stride_duration=.08,
                   threshold=.85, cooldown_sec=2., input_scale=1., backend="onnx",
                   model_path="wake.onnx", sha256=sha256(model).hexdigest(),
                   frontend={name:sha256((VENDOR/"model"/name).read_bytes()).hexdigest()
                             for name in ("melspectrogram.onnx","embedding_model.onnx")},
                   variants=count, synthetic=synthetic, validation=checks)
    return model, profile


def package(model, profile, threshold):
    if not .05 <= threshold <= .99 or sha256(model).hexdigest() != profile["sha256"]:
        raise ValueError("Sprawdź model i próg.")
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as arc:
        arc.writestr("wake.onnx", model)
        arc.writestr("profile.json", json.dumps(dict(profile,threshold=threshold), ensure_ascii=False,indent=2))
    return data.getvalue()
