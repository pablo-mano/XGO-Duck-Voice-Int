#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! .venv/bin/python -c 'import numpy, onnx, onnxruntime' 2>/dev/null; then
    if ! command -v uv >/dev/null; then
        echo "Zainstaluj uv, np. przez brew install uv, i uruchom ponownie."
        exit 1
    fi
    if [ ! -x .venv/bin/python ]; then uv venv --python 3.12 .venv; fi
    uv pip install --python .venv/bin/python -r requirements.txt
fi
exec .venv/bin/python app.py "$@"
