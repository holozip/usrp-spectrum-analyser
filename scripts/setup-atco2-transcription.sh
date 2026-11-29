#!/usr/bin/env bash
set -euo pipefail

python=$1
directory=build/transcription
checkpoint=$directory/atco2-source
conversion=$directory/conversion
model=$directory/ggml-large-v3-atco2.bin

if [[ -s "$model" ]]; then
    printf 'ATCO2 transcription model is already installed at %s\n' "$model"
    exit 0
fi

mkdir -p "$conversion/whisper/assets"
staging=$(mktemp -d "$conversion/ggml.XXXXXXXX")
trap 'rm -rf -- "$staging"' EXIT

env HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 \
    HF_HUB_CACHE="$directory/hub-cache" hf download jlvdoorn/whisper-large-v3-atco2-asr \
    --revision f7a0dddfea9de70f9f5b2e1332ae19734e60081f --local-dir "$checkpoint" \
    config.json generation_config.json model.safetensors tokenizer.json vocab.json
gh api 'repos/ggml-org/whisper.cpp/contents/models/convert-h5-to-ggml.py?ref=v1.8.3' \
    -H 'Accept: application/vnd.github.raw+json' > "$conversion/convert-h5-to-ggml.py"
gh api 'repos/openai/whisper/contents/whisper/assets/mel_filters.npz?ref=v20250625' \
    --jq .content | base64 --decode > "$conversion/whisper/assets/mel_filters.npz"
printf '%s  %s\n' \
    cf49b415ea67378ce91ae66ee6ecb3aebe1c7b002a03658d413f14442d8f3313 "$checkpoint/model.safetensors" \
    9cc282dfcd9a24da03ffa1b4123b5508ee935e19e369c33520b1a73f89440094 "$conversion/convert-h5-to-ggml.py" \
    7450ae70723a5ef9d341e3cee628c7cb0177f36ce42c44b7ed2bf3325f0f6d4c "$conversion/whisper/assets/mel_filters.npz" \
    | sha256sum --check

uv --cache-dir "$directory/uv-cache" pip install --python "$python" --target "$conversion/python" \
    --only-binary :all: --index https://download.pytorch.org/whl/cpu \
    --index-strategy unsafe-best-match torch==2.11.0 transformers==4.57.6

# The upstream converter also expects the added vocabulary as a standalone file.
"$python" - "$checkpoint" <<'PY'
import json
from pathlib import Path
import sys

checkpoint = Path(sys.argv[1])
tokenizer = json.loads((checkpoint / "tokenizer.json").read_text())
added = {token["content"]: token["id"] for token in tokenizer["added_tokens"]}
(checkpoint / "added_tokens.json").write_text(json.dumps(added))
PY

env HF_HUB_OFFLINE=1 OMP_NUM_THREADS=2 PYTHONPATH="$conversion/python" "$python" \
    "$conversion/convert-h5-to-ggml.py" "$checkpoint" "$conversion" "$staging"
mv -- "$staging/ggml-model.bin" "$model"
