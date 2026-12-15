# E2E — IndexTTS-2.5 wired host smoke

Run: 2026-12-14 · branch `feat/indextts-host` · RTX 4060 Laptop (8188 MiB) ·
host `engines/index_tts_host.py` under `engines/index-tts/venv` ·
weights `models/IndexTTS-2.5/` · catalog voice `storyteller-grave`.

## Why this run exists

Point 1 of `full-stack-audio-pipeline` wires IndexTTS-2.5 as an HTTP-host
adapter (the qwen precedent): explicit up → warm → render → down, lazy model
load, `/synthesize` allowlist, domain emotion/speed through
`index_tts_mapping`. This run proves the whole path with the real model, not
fakes:

1. `voice-forge up` starts the host; `/health` answers the spec capability
   block with `models.speech: false` (lazy — health loads nothing).
2. `warm` loads the weights once; a second up-warm-render cycle reuses the
   resident model.
3. One real Spanish line renders through `voice-forge render --fragments`
   with `speed: 0.85` (→ `duration_factor` 1.176) and `sad: 0.5` at
   `intensity: 0.4` (→ `emo_vector` sad scaled 0.4×, visible in the host log).
4. The fragment is verified non-silent at 22050 Hz and transcribed back.
5. Unknown `/synthesize` fields (`seed`, `speed`) are a loud HTTP 400 naming
   them; `/design` is 405. `down` frees the VRAM.

## How to reproduce

```bash
tests/e2e/index-tts-smoke/run.sh
```

`run.sh` refuses to start when free VRAM is under 2.5 GiB (it never kills
anything), then runs up/status/warm/render (1 s VRAM sampler)/400+405
probes/down, and writes the ASR check with the index venv's faster-whisper.
Raw products land in `evidence/` (gitignored).

## Results (this run)

| Check | Result |
|---|---|
| Line | «La casa llevaba veinte años vacía, y aun así alguien cerró la puerta.» (69 chars → low-VRAM segmentation at punctuation, 200 ms joins) |
| Fragment | `line-0000.wav` 22050 Hz mono, 9.63 s, peak 21275/32767, RMS 2981, 76 % nonzero — non-silent |
| ASR coverage | faster-whisper `small`, CPU int8, `language=es` (the index venv; `verify-lines`/whisper.cpp is absent on this box): 12/13 words token-exact = **92 %**; the one "miss" is `aun` heard as `aún` — every word was actually said |
| VRAM peak | **6980 MiB used total** sampled at 1 s over baseline 323 MiB (≈6.5 GiB engine; advisory floor 6.0 GiB in `/health` and `engines.yaml`) |
| Contract probes | `seed` → 400 naming it; `speed` → 400 naming it; `/design` → 405 |
| Wedge path | exercised *before* this run: with `VF_INDEXTTS_USE_QWEN_EMO=1` the first inference OOM'd (500), the adapter respawned the host exactly once through the supervisor, retried, OOM'd again and failed the job loudly — the one-respawn rule working as specified. The QwenEmotion model is therefore **off by default** (prototype parity); `emo_text` with it off is a loud 400 |

Not an ear verdict: audibility/quality of the cloned line is the operator's
listen. Coverage and non-silence are measurements, not approval.

## Lifecycle note

The host was started and stopped explicitly (`up`/`down`); there is no
auto-reap. After `down`, GPU memory returned to the 323 MiB desktop
baseline.
