# Architecture — hexagonal

## Why the core is model-free

The operator's rule: *the system is the owner; it depends on models, but it is
independent of what is outside.* That translates to one mechanical test:

```bash
grep -rn "qwen\|torch\|indextts\|zonos" src/voiceforge/domain src/voiceforge/application
```

It must return nothing. If it returns a hit, the dependency rule is broken and
swapping a model would mean editing the core — which is exactly what this
architecture exists to prevent.

## Layers

```
        ┌────────────────────────────────────────────┐
        │ adapters/primary  CLI · HTTP · Web UI · MCP │
        └───────────────────┬────────────────────────┘
                            │ calls use cases
        ┌───────────────────▼────────────────────────┐
        │ application         ports + services       │
        │  CatalogService · DialogueService          │
        └───────────────────┬────────────────────────┘
                            │ depends only on ports
        ┌───────────────────▼────────────────────────┐
        │ domain              entities + rules       │
        └────────────────────────────────────────────┘
                            ▲
        ┌───────────────────┴────────────────────────┐
        │ adapters/secondary  catalog · http · ffmpeg│
        └────────────────────────────────────────────┘
```

Dependencies point inwards only. `adapters` may import `application` and
`domain`; `application` may import `domain`; `domain` imports nothing.

Of the primary adapters, the CLI, the HTTP API and the Gradio console call the
use cases in-process. The **MCP server** is the exception: `adapters/primary/mcp/`
is a stdio tool server that calls the HTTP API over `127.0.0.1`, not a second
engine, so agent work stays behind the API's single `SerialQueue`.

## The eight ports

| Port | Contract | Today's adapters |
|---|---|---|
| `CatalogRepository` | save / list / get / remove / verify | `fs_catalog.FileCatalog` (one directory per voice) |
| `VoiceDesigner` | brief → candidates | `audiocpp_cli.AudiocppCli` (`vdes`, **default**) · `HttpEngine` → Qwen host (alternative) · IndexTTS host refuses (405; Ming designs) |
| `SpeechSynthesizer` | text + voice + emotion → wav | `audiocpp_cli.AudiocppCli` (`clon` + freeform, **default**) · Qwen host (alternative) · `index_tts_http.IndexTTSHttpEngine` → IndexTTS-2.5 host |
| `AudioAssembler` | segments → one mastered file | `FfmpegAssembler` |
| `VoiceTransformer` | reference + semitones → new reference | `FfmpegTransformer` (pitch/formants) |
| `TimbreTransformer` | source performance + target reference → new reference | `AudiocppTimbre` (`--task vc` with `tone-color-vc`) |
| `EngineControl` | up / warm / status / down | `AudiocppControl` (default: `cli` or `server` transport) · `EngineSupervisor` (qwen, indextts) |
| `JobState` | begin / end / current — cross-process visibility of the running job | `fs_job_state.FileJobState` (`out/active-job.lock` + `out/active-job.json`) |

Three adapter pairs exist today and are selected by `VOICEFORGE_ADAPTER`
(`audiocpp` | `qwen` | `indextts`), or narration-only by
`VOICEFORGE_SPEECH_ENGINE=indextts`. That is the swap this architecture was built for. The
default pair drives `audio.cpp`/Ming-3.0 either as a one-shot CLI or as a
long-lived local server (`transport=server`); the qwen and indextts pairs speak
HTTP to Python hosts under `EngineSupervisor`. The indextts pair is speech
only (design refused loudly), with the wedged-host one-respawn rule in the
adapter on top of the supervisor's verified kill.

Timbre conversion is deliberately not part of that pair: it is a **one-shot
process with its own model** (`--task vc --family tone_color_vc`), never loaded
into the resident TTS host, and it enters the same `SerialQueue` as every other
model job.

## Swapping a model

For the default pair, "swapping the model" means swapping the runtime/binary and
the GGUF behind the same adapters: point the adapter at a new `dist/bin/...`
entry point or GGUF path and change nothing in `domain/`, `application/`, the
CLI, the API or the tests.

For the alternative pair, it means replacing `engines/qwen_host.py` with a host
that speaks the same JSON endpoints and pointing `VOICEFORGE_ENGINE_SCRIPT` and
`VOICEFORGE_ENGINE_PYTHON` at it. That file is the worked example of the
alternative adapter, not the default path.

Either way the catalog, the interfaces and the tests keep working. That is the
whole point: IndexTTS or ZONOS3 are adapter work, not a rewrite.

## The design-then-clone invariant

A generated voice does **not** get a privileged path. `CatalogService.design`
registers the chosen candidate through the same `CatalogRepository.save` that
an uploaded clip uses, and every later line is cloned from `ref.wav`. This is
what makes a voice "created once, used a thousand times" — and it means a
designed voice and a third-party clip are indistinguishable downstream.

## Emotion is a per-line instruction

The default adapter (Ming-3.0 over `audio.cpp`) has no style-embedding input.
It composes the eight normalised axes, the global `intensity` and the optional
`hint` into **one freeform instruction in Spanish**, and the model follows it.
Intensity therefore lives in words — "susurrante", "con rabia contenida", "apenas
un hilo de voz" — not in a numeric dial. Two lines with the same axes and
different wording will not sound the same, which is why the instruction is
recorded in the recipe.

Qwen3-TTS was the previous backend. Its **Base** variant cloned but ignored
style instructions, so the speech port could not apply the emotion axes and the
host reported `"emotion": "unsupported-by-speech-backend"` in `/health`. That
limitation is the recorded reason for the change to Ming-3.0, not a property of
the port.

**IndexTTS-2.5 is adopted for narration** (operator decision, superseding the
Apache/MIT-only admission recorded earlier): it has the best measured Spanish
cloning and a numeric emotion dial — its `emo_vector`/`emo_alpha`/`emo_text`
interface is the reference design for the port, with the client-side mapping
implemented and tested in `adapters/secondary/index_tts_mapping.py`. Its
licence is the bilibili Model Use License (free below 100M MAU / RMB 1B
revenue; the LICENSE copy is retained in the models directory), an explicit
exception documented in [`docs/models-tested.md`](models-tested.md). The HTTP
host is wired (`engines/index_tts_host.py` + `adapters/secondary/index_tts_http.py`;
speech only — design is refused with 405) and smoke-verified 2026-12-14:
[`docs/index-tts-host.md`](index-tts-host.md), `tests/e2e/index-tts-smoke/`.

## Runtime bootstrap

The only compiled piece is the model runtime (`audio.cpp`). It is never built by
hand: `voice-forge runtime` decides from evidence and records the decision.

```
runtime plan ──> HardwareProbe ──> choose_backend ──> BuildPlan
runtime build ─> (fetch pinned source) → cmake configure → cmake build → dist/bin
                 └─> dist/BUILD.json  (backend, reason, hardware, flags, revision)
```

Decision order (`auto`):

| Evidence | Backend |
|---|---|
| NVIDIA GPU **and** a CUDA toolkit | `cuda` (`-DENGINE_ENABLE_CUDA=ON`, arch from `nvidia-smi`) |
| otherwise, Vulkan driver/tooling | `vulkan` (`-DENGINE_ENABLE_VULKAN=ON`) |
| otherwise | `cpu` (portable kernels) |

`--backend cuda|vulkan|cpu` overrides, and fails loudly when the machine cannot
honour it — never silently downgrades.

Properties that matter:
- **Idempotent.** A manifest matching backend + binaries returns
  `already-built` without invoking cmake.
- **Reproducible.** The manifest stores the resolved git SHA, not "main".
- **Auditable.** `dist/BUILD.json` is the record; `dist/` is gitignored.
- **Testable without a GPU.** Probe and command runner are injected, so the
  whole matrix runs in unit tests.

## Identity is the clip, not the prompt

A prompt is a **recipe**; the reference clip is the **voice**. This distinction
drives the whole design.

- Re-running a prompt never returns the same voice. Even with a fixed seed the
  identity moves as soon as the model, the version, the quantization or the
  device changes. A seed only makes *one* execution on *one* binary repeatable.
- Therefore a voice is frozen the moment it is registered. Later synthesis
  clones `ref.wav`; it never re-executes the prompt.
- The prompt stays in `voice.json` as provenance: it explains how the voice was
  made and lets you create siblings, not reproduce the original.
- `voice.json` stores the SHA-256 of `ref.wav`, and `voice-forge verify` proves
  the clip is still the one that was registered.

Consequence, stated plainly: **if `ref.wav` is lost, the voice is lost.** The
catalog is the only irreplaceable asset in this project — back it up. The
binaries, the model weights and `dist/` are all reproducible; a voice is not.

## Admission control

Two hard rules, enforced by the system rather than by documentation:

| Rule | Mechanism | Failure mode |
|---|---|---|
| One host instance | `up` checks health first and raises; the host itself takes `flock` on `out/engine.lock` and exits with code 3 if taken | HTTP 409, CLI exit 2 |
| One job at a time | `application/queue.py` — a FIFO with a single worker thread; the running job is announced through `JobState` → `FileJobState` (`out/active-job.lock` + `out/active-job.json`), so any process sees it; submissions beyond 32 pending are refused | extra requests wait in order; a second concurrent job raises `EngineBusy`; `409` only for stop-while-busy |
| No killing work | `EngineSupervisor` (qwen) and `AudiocppServerControl.down()` consult `SerialQueue.busy()`, which reads the same cross-process state; `down` raises while a job runs from any terminal | `EngineBusy`; `--force` overrides |
| One owner per host | `up` writes a random boot token into the server's environment (`VOICEFORGE_SERVER_TOKEN`) and into `out/server.pid`; `down` signals that process through a pidfd, after verifying the boot token | no token match → no signal; `EngineUnavailable`, pid file kept |

Why the state is a file and not IPC: every CLI invocation builds its own
`SerialQueue`, so an in-process flag cannot see work started elsewhere. An
advisory `flock` on one file is the shared truth, and the kernel releases it when
the process dies — a crashed render cannot leave a false "busy" behind. The
companion json only describes the job (`job_id`, `kind`, `pid`, `started_at`) and
is written atomically, so readers never see a half-written record. No daemon, no
socket, no protocol to keep in sync.

Why a queue instead of parallel calls: one GPU, one model in VRAM. Running two
syntheses concurrently makes both slower and can abort with OOM. The queue is
the concurrency policy, and it is observable (`GET /api/queue`,
`voice-forge queue`).

### Stopping the host safely

A pid file is a **hint**, not the truth: it outlives a server that crashed, and
the kernel recycles pids. Two separate facts are required before any signal.

- **A pidfd proves continuity.** `os.pidfd_open(pid)` pins the process that held
  the number at open time, and every later signal goes through that descriptor.
  It does **not** prove ownership: a pid recycled before `down` runs has a live
  owner, and the pidfd points straight at the stranger.
- **The boot token proves ownership.** `up` generates a random token, injects it
  as `VOICEFORGE_SERVER_TOKEN` into the server's environment and persists it in
  `out/server.pid` (`{pid, port, token, started_at}`, written atomically).
  `down` reads `/proc/<pid>/environ` for that exact entry — an exact entry, not a
  prefix match. A recycled pid was never given the token and is rejected.

The order is what makes it safe: **open the pidfd → verify the token of the
process the descriptor is bound to → signal through the same descriptor.** TERM,
a wait of up to 15 s, then KILL after another 5 s all use that one handle, and
the wait is a `select` on the pidfd, never `os.kill(pid, 0)` — that call would
answer about whatever process owns the number now. Without a token (a legacy
text pid file) or with a token that does not match, nothing is signalled: if the
server is still reachable the result is `EngineUnavailable` and the pid file is
kept for the operator; if it is not, the file is garbage and is removed
(`{"status":"down","via":"garbage"}`).

`audio.cpp` exposes no `/shutdown` (it answers 404), so the HTTP stop is only
taken when the endpoint acknowledges with a status below 400; otherwise the
verified signal path is the normal one. That is also why `down` fell from ~5.3 s
to ~0.2 s: the old code waited the full five-second grace period for a silence
the runtime was never going to produce.

Never signal a process group or a process name: `killpg`, `getpgid` and
`pkill`-style matching are forbidden in this codebase.
