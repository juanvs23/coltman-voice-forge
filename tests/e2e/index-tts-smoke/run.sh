#!/usr/bin/env bash
# IndexTTS-2.5 wired-host smoke (Point 1, full-stack-audio-pipeline).
# Refuses to run under 2.5 GiB free VRAM; never kills a process it did not start.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
EV="tests/e2e/index-tts-smoke/evidence"
mkdir -p "$EV/fragments"
export VOICEFORGE_ADAPTER=indextts
export VOICEFORGE_SPEECH_ENGINE=indextts

free_mib="$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1)"
if [ "$free_mib" -lt 2560 ]; then
  echo "blocked: only ${free_mib} MiB free (< 2.5 GiB); not killing anything" | tee "$EV/BLOCKED.txt"
  exit 3
fi

cleanup() { uv run voice-forge down >/dev/null 2>&1 || true; kill "${SAMPLER:-}" 2>/dev/null || true; }
trap cleanup EXIT

uv run voice-forge up | tee "$EV/up.json"
uv run voice-forge status | tee "$EV/health-before-warm.json"
uv run voice-forge warm | tee "$EV/warm.json"

( for _ in $(seq 1 240); do
    nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits
    sleep 1
  done > "$EV/vram-samples.txt" 2>/dev/null ) &
SAMPLER=$!

uv run voice-forge render tests/e2e/index-tts-smoke/script.yaml \
  --out "$EV/fragments" --fragments | tee "$EV/render.txt"
kill "$SAMPLER" 2>/dev/null || true; SAMPLER=""
echo "vram_peak_mib: $(sort -n "$EV/vram-samples.txt" | tail -1)" | tee -a "$EV/render.txt"

# Contract probes against the still-up host.
curl -s -X POST http://127.0.0.1:8710/synthesize -H 'content-type: application/json' \
  -d '{"text":"Hola.","ref_audio":"x.wav","out_path":"/tmp/x.wav","seed":1}' \
  | tee "$EV/probe-seed.json"
curl -s -X POST http://127.0.0.1:8710/design -H 'content-type: application/json' -d '{}' \
  | tee "$EV/probe-design.json"

uv run voice-forge down | tee "$EV/down.json"

engines/index-tts/venv/bin/python - <<'EOF' | tee "$EV/asr.txt"
from faster_whisper import WhisperModel
import re

expected = "La casa llevaba veinte años vacía, y aun así alguien cerró la puerta."
model = WhisperModel("small", device="cpu", compute_type="int8")
segs, _ = model.transcribe(
    "tests/e2e/index-tts-smoke/evidence/fragments/line-0000.wav", language="es"
)
heard_text = " ".join(s.text for s in segs).strip()
words = lambda s: re.findall(r"[a-záéíóúñü]+", s.lower())
ew, aw = words(expected), words(heard_text)
heard = sum(1 for w in ew if w in aw)
print(f"expected: {expected}")
print(f"asr: {heard_text}")
print(f"coverage: {heard}/{len(ew)} = {heard/len(ew):.0%}")
print(f"missing: {[w for w in ew if w not in aw]}")
print("method: faster-whisper small cpu int8 (index-tts venv), language=es")
EOF
echo "smoke done; see tests/e2e/index-tts-smoke/README.md"
