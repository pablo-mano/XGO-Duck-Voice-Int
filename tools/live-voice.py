#!/usr/bin/env python3
"""Local Live controls for the UNO Q owner. Key entry and direct session activation stay local."""
import argparse
import getpass
import json
import socket
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import live_voice as live


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    enable = commands.add_parser("enable", help="Use GPT-Live after restarting the App")
    enable.add_argument("--language", choices=live.LANGUAGES, default="pl")
    enable.add_argument("--wake", choices=live.WAKE, default="hey-ducky")
    enable.add_argument("--set-key", action="store_true", help="Prompt privately and save a new key")
    commands.add_parser("install-wake", help="Activate a trusted Wake Word Trainer ZIP after restart").add_argument("archive")
    commands.add_parser("disable", help="Restore stock voice after restarting the App")
    commands.add_parser("language", help="Select language for next conversation").add_argument(
        "code", choices=live.LANGUAGES)
    for name in ("start", "stop", "status"):
        commands.add_parser(name)
    args = parser.parse_args()
    try:
        if args.command == "install-wake":
            print("Restart the App to activate", live.install_wake(args.archive))
        elif args.command == "enable":
            if args.wake == "custom":
                live.read_custom_wake()
            if args.set_key:
                if not sys.stdin.isatty():
                    parser.error("Use an interactive terminal to enter a key.")
                key = getpass.getpass("OpenAI project key (hidden) ").strip()
                if not key or not key.isascii() or not key.isprintable() or " " in key:
                    parser.error("Invalid key.")
                live.write_private(live.KEY, key + "\n")
            live.write_private(live.SETTINGS, json.dumps({"language": args.language, "wake": args.wake}))
            print("Live selected. Provide a key to the App and restart it.")
        elif args.command == "disable":
            live.SETTINGS.unlink(missing_ok=True)
            print("Restart the App to restore XGO voice. The private key file is retained.")
        else:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(3)
                client.connect(str(live.SOCKET))
                request = {"command": args.command, "code": getattr(args, "code", None)}
                client.sendall(json.dumps(request).encode() + b"\n")
                with client.makefile("rb") as stream:
                    result = json.loads(stream.readline(4096))
                if "error" in result:
                    parser.error(result["error"])
                print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.error(f"{type(exc).__name__}. Check App directory, voice status, permissions and USB audio.")


if __name__ == "__main__":
    main()
