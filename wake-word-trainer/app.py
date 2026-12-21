"""Private, loopback-only UI. Audio stays on the laptop."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote
import argparse
import errno
import http.client
import hashlib
import json
import os
import re
import threading
import traceback
import webbrowser
import zipfile

import trainer as t

LOCK = threading.RLock()
JOB = {}
VOICE = False
CATEGORIES = ("yes", "no")


def progress(n, message):
    with LOCK:
        JOB.update(percent=n, message=message)


def worker(text, folder, synthetic, count):
    try:
        model, profile = t.train(text, folder, synthetic, count, progress)
        tmp = folder/"training.tmp"
        tmp.write_bytes(t.package(model, profile, profile["threshold"]))
        tmp.replace(folder/"trained.zip")
        progress(100, "Model gotowy")
    except Exception as exc:
        traceback.print_exc()
        progress(-1, str(exc) if isinstance(exc, ValueError) else "Trening przerwany. Sprawdź okno Terminala.")


def saved(folder):
    path = folder/"trained.zip"
    if not path.exists():
        raise ValueError("Najpierw wytrenuj model.")
    with zipfile.ZipFile(path) as z:
        model = z.read("wake.onnx")
        profile = json.loads(z.read("profile.json"))
    if hashlib.sha256(model).hexdigest() != profile["sha256"]:
        raise ValueError("Uszkodzony model. Powtórz trening.")
    return model, profile


def state(text, folder):
    project_list = [p.read_text() for p in t.WORK.glob("*/phrase.txt")]
    files = {k:[p.name for p in sorted(folder.glob(k+"-*.wav"), key=lambda p:p.stat().st_mtime)]
             for k in CATEGORIES}
    model = folder/"trained.zip"
    profile = saved(folder)[1] if model.exists() else None
    changed = profile is not None and (
        (folder/"changed").exists() and (folder/"changed").stat().st_mtime_ns > model.stat().st_mtime_ns)
    return dict(phrase=text, projects=sorted(project_list), files=files, voice=VOICE,
                profile=profile, changed=changed, job=JOB.copy())


def process(action, data, body):
    text = t.phrase(data.get("phrase", "Hej Kropka"))
    folder = t.project(text)
    if action == "state":
        return state(text, folder)
    if action in ("play", "remove"):
        name = data["file"]
        if not re.fullmatch(r"(yes|no)-[a-f0-9]{64}\.wav", name):
            raise ValueError("Niepoprawna nazwa.")
        if action == "play":
            return (folder/name).read_bytes(), "audio/wav"
    if action == "export":
        return t.package(*saved(folder), float(data["threshold"])), "application/zip"
    if 0 <= JOB.get("percent", 100) < 100:
        raise ValueError("Zaczekaj na zakończenie treningu.")
    if action in ("record", "test"):
        if len(body)%2 or not 8000 <= len(body) <= t.RATE*2*5:
            raise ValueError("Długość próbki powinna wynosić od 0,25 do 5 sekund.")
        raw = t.wav_bytes(body)
        x = t.decode(raw)
        if action == "test":
            detector = t.session(saved(folder)[0])
            values = t.scores(detector, x)
            return {"score": float(values.max()), "scores": values.tolist()}
        kind = data["kind"]
        if kind not in CATEGORIES:
            raise ValueError("Nieznany rodzaj próbki.")
        if kind == "yes":
            t.clean_positive(x)
        key = hashlib.sha256(raw).hexdigest()
        if any(folder.glob("*-"+key+".wav")):
            raise ValueError("Ta próbka jest już w projekcie.")
        if len(list(folder.glob("*.wav"))) >= 300:
            raise ValueError("Limit 300 próbek w projekcie.")
        (folder/f"{kind}-{key}.wav").write_bytes(raw)
        (folder/"changed").touch()
    elif action == "remove":
        (folder/name).unlink()
        (folder/"changed").touch()
    elif action == "train":
        count = int(data["count"])
        if count not in (480, 2400, 6000):
            raise ValueError("Niepoprawny rozmiar treningu.")
        JOB.update(phrase=text, percent=0, message="Przygotowuję nagrania")
        threading.Thread(target=worker, args=(text, folder, data["synthetic"] is True, count),
                         daemon=True).start()
    else:
        raise ValueError("Nieznana operacja.")
    return state(text, folder)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, mime="application/json", code=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; media-src 'self' blob:; style-src 'self' 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        files = {"/":("index.html","text/html; charset=utf-8"), "/app.js":("app.js","text/javascript"),
                 "/style.css":("style.css","text/css")}
        if self.local() and self.path == "/health":
            return self.reply({"app":"duck-wake-word-trainer"})
        if not self.local() or self.path not in files:
            return self.reply({}, code=404)
        name, mime = files[self.path]
        self.reply((t.HERE/name).read_bytes(), mime)

    def do_POST(self):
        if (not self.local() or self.headers.get("Origin") != "http://"+self.headers["Host"]
                or self.headers.get("X-Trainer") != "local"):
            return self.reply({}, code=403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 <= n <= 170000:
                raise ValueError("Próbka jest zbyt duża.")
            data = json.loads(unquote(self.headers["X-Input"]))
            body = self.rfile.read(n)
            with LOCK:
                result = process(self.path.lstrip("/"), data, body)
            if isinstance(result, tuple):
                return self.reply(*result)
            self.reply(result)
        except (KeyError, ValueError, OSError, TypeError) as exc:
            self.reply({"error":str(exc)}, code=400)
        except Exception:
            traceback.print_exc()
            self.reply({"error":"Sprawdź okno Terminala."}, code=500)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    VOICE = t.voice_available()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        url = f"http://127.0.0.1:{args.port}/"
        client = http.client.HTTPConnection("127.0.0.1", args.port, timeout=2)
        client.request("GET", "/health")
        result = client.getresponse()
        if result.status != 200 or b'duck-wake-word-trainer' not in result.read(200):
            raise SystemExit("Port zajęty przez inną aplikację. Użyj --port 8766.")
        if not args.no_browser:
            webbrowser.open(url)
        print("Wake Word Trainer działa pod adresem", url)
        raise SystemExit(0)
    url = f"http://127.0.0.1:{server.server_port}/"
    print("Wake Word Trainer •", url, "• Ctrl+C kończy pracę", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
