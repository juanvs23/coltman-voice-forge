# pause-marker — `[pause]` intra-line smoke (T7, voiceforge-adaptations)

One real line with an authored `[pause 500ms]` through the fragments path on
the current default engine. The interior gap in the fragment wav must measure
≈500 ms (±50 ms, plus whatever padding the engine leaves at span edges; the
script's spans carry no punctuation, so no engine punctuation pause hides
inside them).

## Run

```bash
nvidia-smi --query-gpu=name,memory.total,memory.used,memory.free --format=csv,noheader
uv run voice-forge up
uv run voice-forge warm
uv run voice-forge render tests/e2e/pause-marker/script.yaml \
    --out tests/e2e/pause-marker/evidence/fragments --fragments
ffmpeg -hide_banner -i tests/e2e/pause-marker/evidence/fragments/line-0000.wav \
    -af "silencedetect=noise=-50dB:d=0.1" -f null - 2>&1 | grep -E "silence_(start|end|duration)"
uv run voice-forge down
```

GPU gate: if free VRAM is under 2.5 GiB, do not kill anything — record the
snapshot and report the smoke blocked (unit-test evidence stands alone).

## Result (2026-12-14, RTX 4060 Laptop)

GPU snapshot before `up`: **8188 MiB total, 321 MiB used, 7537 MiB free**
(only the desktop on the card) — above the 2.5 GiB gate, nothing killed.
Engine up (pid 554741), warmed in 5.0 s, one fragment rendered (5.34 s),
engine down again afterwards (`via: signal`, 7537 MiB free after).

Measured with `silencedetect=noise=-50dB:d=0.1` on `line-0000.wav`:

- Interior silence (speech end → next audio above threshold): **1.058 s**
  (1.844833 → 2.903083). That raw number is NOT the authored pause: span 1's
  own wav carries 475 ms of engine tail padding after its last word.
- Control render (the two span texts as separate lines, `evidence/control/`
  from the same run, since deleted with the rest of `evidence/`): span 1
  wav is 2.320 s (last word ends 1.844833 — identical to the marker render);
  span 2 carries a characteristic 115.8 ms internal silence starting
  0.334583 s into its wav (0.334583 → 0.450417; tail padding 505.8 ms).
- In the marker render that same internal silence sits at
  3.154583 → 3.270417. Offset vs control: **exactly 2.820000 s**
  = span-1 wav (2.320 s) + **0.500 s authored pause**. The authored
  `[pause 500ms]` landed exactly; the audible gap is longer only because
  the engine pads its own span wavs (475 ms tail on span 1), which the
  next span's head does not erase.

So: authored component 500.0 ms exact; naive interior-silence duration
1058 ms, attributed above. (With `--trim` the outer padding would go, the
interior engine padding between spans would remain — that is span wav
padding, not authored silence.)
