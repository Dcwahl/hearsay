#!/usr/bin/env bash
# Start the resident pronunciation server on http://127.0.0.1:8787
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  command -v uv >/dev/null || { echo "uv not found: https://docs.astral.sh/uv/"; exit 1; }
  uv venv -q --python 3.12 .venv && uv sync -q
fi
export PHONEMIZER_ESPEAK_LIBRARY="${PHONEMIZER_ESPEAK_LIBRARY:-/opt/homebrew/lib/libespeak-ng.dylib}"
export TOKENIZERS_PARALLELISM=false
echo "pronunciation-loop → http://127.0.0.1:${PL_PORT:-8787}  (first start downloads the 1.2 GB model)"
exec .venv/bin/python server.py
