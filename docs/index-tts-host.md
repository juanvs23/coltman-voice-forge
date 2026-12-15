# IndexTTS host contract — spec (not yet implemented)

The future HTTP host for IndexTTS-2.5 narration, written against the qwen
precedent (`engines/qwen_host.py` + `EngineSupervisor` + `HttpEngine`). This
is a spec: **no host exists yet**, and nothing in voice-forge selects this
engine today. The client-side mapping it will consume is real and tested
(`src/voiceforge/adapters/secondary/index_tts_mapping.py`); the host must
implement this contract when the operator gives the go.

Why this host: the operator's two-engine end state — Ming creates a voice,
IndexTTS-2.5 narrates it with a numeric emotion dial. Licence: the bilibili
Model Use License (free below 100M MAU / RMB 1B revenue; the LICENSE text is
retained in the models directory and must travel with every copy of the
weights). See [`docs/models-tested.md`](models-tested.md).

## Shape (qwen precedent)

- Runs **inside the model venv** (torch live there, never in the core env).
  Stdlib-only HTTP side, like `qwen_host.py`: if the venv is rebuilt, the
  host still runs.
- One process, one model, behind the existing admission rules: `up` refuses
  a second instance and the host itself holds an OS `flock`, exiting with
  code 3 if taken (`EngineSupervisor` already enforces both signs).
- All model work goes through the one `SerialQueue`; the host never competes
  with the audiocpp server for VRAM. Explicit cycle only: **up → warm →
  render → down**. There is **no auto-reap default**: an idle host stays up
  until the operator says `down`.
- Speech only. Voice *design* stays Ming's job (two-engine decision); this
  host answers 405 to `/design` if ever called.

## Endpoints (all JSON)

| Endpoint | Method | Meaning |
|---|---|---|
| `/health` | GET | Capability block (below) + loaded flags. Cheap: no model call. |
| `/warm` | POST | Load weights once. Body `{"modes": ["speech"]}`. |
| `/synthesize` | POST | One line → wav at `out_path`. Field allowlist below. |
| `/shutdown` | POST | `{"status": "stopping"}`; the process exits shortly after. |

Responses: `/synthesize` → `{"duration": <s>, "sample_rate": 22050}`.
Errors are `{"error": "..."}` with 400 for a contract violation (unknown
field, out-of-range value, missing required field) and 500 for a model
failure, so the client can tell "you sent nonsense" from "the engine broke".

### `/health` capability block

```json
{
  "status": "up",
  "engine": "indextts",
  "models": {"speech": true},
  "device": "cuda",
  "sample_rate": 22050,
  "supports_emotion": true,
  "supports_cloning": true,
  "min_vram_gb": 6.0,
  "languages": ["es", "en", "zh", "ja", "yue", "ko"],
  "low_vram": true,
  "vram_free_gb": 1.25
}
```

Field notes, all measured in the channel-studio prototype (2026-12) on the
RTX 4060 Laptop (8188 MiB): output is **22,050 Hz mono**; sampled peak during
rendering was **6603 MiB used total** (≈6.3 GiB for the engine over the
desktop baseline), so `min_vram_gb` is an **advisory floor of 6.0** —
`doctor` reports "fits alone, little headroom" rather than a guarantee.
`low_vram` mirrors the engine's own mode (upstream segments text longer than
40 chars at punctuation and joins with 200 ms silences when total VRAM is
under 10 GB); the host must report it, because segmentation is observable in
pause structure. `vram_free_gb` is self-reported via torch at health time.

### `/synthesize` field allowlist

Unknown keys are **rejected loudly** (400, naming them), never ignored: a
silently dropped field is a direction the operator gave that nobody heard.
The client mapping (`index_tts_mapping.build_synthesize_fields`) is the only
producer this spec blesses; its output passes
`validate_synthesize_payload` unchanged.

| Field | Required | Type / range | Meaning |
|---|---|---|---|
| `text` | yes | non-empty string | The line to speak (one span; `[pause]` markers are already resolved by the service). |
| `ref_audio` | yes | path string | Catalog `ref.wav` for the voice. |
| `ref_transcript` | no | string | Accepted for payload homogeneity with the qwen host and **ignored**: IndexTTS-2.5 cloning takes only the wav (measured: no transcript argument exists). |
| `language` | no | string | Voice language label (e.g. `Spanish`). |
| `emo_vector` | no | 8 numbers, 0..1 | Fixed order `[happy, angry, sad, afraid, disgusted, melancholic, surprised, calm]`; missing axes are 0. |
| `emo_alpha` | no | number, 0..1 | Global strength of the vector/text emotion (default 0.6). |
| `emo_text` | no | string | Free-text emotion direction (the engine's text path); used with or instead of the vector. |
| `duration_factor` | no | number, 0.5..2.0 | Speaking-rate multiplier on duration (1.0 neutral; the client maps `speed` to `1/speed` and clamps). |

Explicitly **not** in the allowlist: `speed` (mapped client-side; sending it
is a 400), `seed` (the port carries none), `out_path` rules follow the qwen
host (the host writes the wav where the client says, under paths the client
already vetted). Values outside a range are a 400 at this boundary — the
client clamps when mapping, so an out-of-range value here is a caller bug,
not something to repair silently.

## Timeouts and wedges

Per-operation, on the existing precedents (`HttpEngine` 900 s,
`EngineSupervisor` boot 180 s):

| Operation | Client timeout | Host behaviour on overrun |
|---|---|---|
| `/health` | 5 s | — (a health that cannot answer in 5 s is a wedged host) |
| `/warm` (boot + load) | 180 s | `up` fails loudly; no half-loaded host is announced |
| `/synthesize` | 900 s | The job fails; see wedge handling |
| `/shutdown` | 5 s | Fall back to the verified-signal path below |

**Wedge kill/respawn.** A host that stops answering `/health`, or blows the
synthesize timeout mid-job, is wedged. The supervisor then kills **only its
own** host — pidfd plus boot-token proof, TERM, wait 15 s, KILL, wait 5 s,
exactly the `EngineSupervisor.down()` path; never a process name, never a
group. Respawn goes through the normal `up` (which refuses a second
instance, so a missed kill fails loudly instead of doubling VRAM pressure).
At most **one** respawn per render job: a host that wedges twice fails the
job with the reason, rather than retry-looping against the GPU. An idle
healthy host is never reaped (no auto-reap default); `down` and the wedge
path are the only two ways this host dies.

## Lifecycle (once implemented)

```
VOICEFORGE_ADAPTER=indextts uv run voice-forge up      # spawn, lock, wait for /health
VOICEFORGE_ADAPTER=indextts uv run voice-forge warm    # load weights
VOICEFORGE_ADAPTER=indextts uv run voice-forge render …  # through the serial queue
VOICEFORGE_ADAPTER=indextts uv run voice-forge down    # explicit stop, frees VRAM
```

These env/adapter names are **proposed by this spec**; until the host lands,
`VOICEFORGE_ADAPTER=indextts` is unknown and refused, and `doctor` reports
the engine as planned/unavailable. Weights live at
`models/IndexTTS-2.5/` (gitignored, like every model), overridable by a
future `VOICEFORGE_INDEXTTS_MODEL`; the host script would live at
`engines/index_tts_host.py` and run under its own venv python
(`VOICEFORGE_INDEXTTS_PYTHON`, defaulting like the qwen precedent).

## Rejected alternatives

- **Auto-reap / idle shutdown**: surprising VRAM behaviour and a second
  owner for the lifecycle; the operator says `down`.
- **`/design` on this host**: design is Ming's half of the two-engine split.
- **`speed` passthrough**: two names for one control; the mapping owns the
  conversion once, client-side.
- **Unknown-field tolerance**: qwen's host silently accepted anything; for a
  contract whose whole point is graded direction, a dropped field is a
  silent failure — the exact class this codebase is built to refuse.
