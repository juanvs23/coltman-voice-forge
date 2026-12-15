# Roadmap

> Structure contract: Next step pinned at top, phases with status
> (done/current/next), acceptance criteria per phase, then the backlog and the
> debt schedule. Update the Next Step on every completed work unit.

## Next step
**IndexTTS-2.5 host wired 2026-12-14** (`engines/index_tts_host.py` + adapter,
smoke `tests/e2e/index-tts-smoke/`; `doctor` reports it `available`). Chatterbox
remains the `auto` narrator until the operator flips selection to
`VOICEFORGE_SPEECH_ENGINE=indextts` (watch: measured limits — `emo_text` needs
the opt-in QwenEmotion model that OOM'd at inference here, and low-VRAM 200 ms
segment joins). Still open, in order: (1) words/min per line in the fragments
manifest, so a delivery can be checked against a pace band; (2) `verify-lines`
as an option of `render --fragments` that re-renders a cut line with another
seed (the `SpeechSynthesizer` port has no seed argument yet); (3) an emotion
path for Chatterbox that the ear accepts (its `exaggeration` mapping is an
unheard heuristic) — moot once IndexTTS narrates; (4) engines untried:
Qwen3-TTS VoiceDesign, VoxCPM2, dots.tts, FireRedTTS3; (5) P7 (operational
polish: `dist/` pruning, CI) still pending. Zonos3 (deleted) and CosyVoice3
(unwired) are rejected by ear — see `models-tested.md`.

## Snapshot (2026-11-23)

| Thing | State |
|---|---|
| Create a voice from a prompt | ✅ `vdes`, catalog, recipe |
| Clone a voice from any clip | ✅ zero-shot, human clip verified |
| Narrate with graded emotion | ✅ freeform instruction from the eight axes |
| Narration engine | ✅ Chatterbox through the resident server (`VOICEFORGE_SPEECH_ENGINE`), Ming for design · `verify-lines` checks every fragment against its text |
| Long-form delivery | ✅ chapters (`render --chapter`) with measured loudness · acted lines (`source:`) mixed with synthesised ones · `render --fragments [--trim]`: one wav per line plus `manifest.json`, and `join` to put them together with exact silences |
| Modify a voice into a new one | ✅ `derive` by pitch/formants (no model) or by timbre (`vc`, 22.05 kHz) |
| Speed | ✅ 2.5 s of model work for a two-line render (CUDA, resident server, warm); 6.4 s end to end including CLI startup and assembly (2026-11-23) · timbre conversion 1.0 s for a 10.17 s clip · 3.2 s for a mixed two-line render (one acted, 10.2 s take) |
| Interfaces | CLI · REST API · Gradio console at `/ui` · MCP tools over stdio |
| Tests | 324, no GPU or models required |
| Licences | Apache-2.0 code; MIT runtime models; IndexTTS-2.5 exception (bilibili, adopted for narration, host wired) — `docs/models-tested.md` |
| Disk | `dist/` 1.1 GB after pruning (runtime 476 MB + sources 369 MB); the object tree (~9.7 GB) is recreated on demand by `runtime build --force` · TTS model 1.7 GB · VC model 63 MB · catalog is user data |

## Principles (do not renegotiate per feature)

1. **The core owns nothing external.** `domain/` and `application/` never name a
   model, an HTTP client or a process. Adapters are replaceable by design.
2. **Apache-2.0 code, MIT models by default; one documented exception.** IndexTTS-2.5
   (bilibili licence, thresholds inapplicable at operator scale, LICENSE retained with
   the weights) is adopted for narration under the two-engine decision. All other
   custom, copyleft and research-only weights are out, regardless of quality.
   Record: [`models-tested.md`](models-tested.md).
3. **One instance, one job.** A second `up` fails; work queues in FIFO.
4. **A voice is a neutral identity.** Emotion belongs to each line. The rule
   gates storage, never audition.
5. **The catalog belongs to the operator.** The tool defines the contract; it
   never backs up, migrates, prunes or relocates a catalog.
6. **Consent is the operator's responsibility.** No consent fields, no DRM, no
   policing of imported voices. Documented, not implemented.

## Phases

### P1 — Skeleton that runs — done
Hexagonal layout, five ports, filesystem catalog with recipe and guide, dialogue
service, ffmpeg assembler, CLI, REST API, tests with fakes.

### P2 — Emotion that lands — done
Ming-3.0-TTS-0.5B GGUF (MIT) over audio.cpp. Adapter composes the eight axes into
one Spanish instruction; operator confirmed the emotion is audible.

| Fact | Value |
|---|---|
| Licence | MIT · languages zh, en, ja, ko, de, fr, **es** |
| Size | Q8_0 1.7 GB · bf16 3.0 GB |
| VRAM | 1.9 GB (Q8) |
| Runtime | `audiocpp_cli` / `audiocpp_server`, CUDA build from a local cuFFT prefix |
| Tasks | `tts`, `clon`, `vdes` |

Known limit: no numeric intensity dial — intensity is expressed in words.

### P3 — De-risk the silent failures — done

> Spec: [proposals/p3-derisk.md](proposals/p3-derisk.md) · Tasks: [tasks/p3-derisk.md](tasks/p3-derisk.md)

Four defects that produce no error message, closed before any new capability.

**Outcome (2026-11-23)**
- **The builder owns the CUDA prefix.** `voice-forge runtime build --backend cuda
  --force` ran unattended for ~21 min, exited 0 with `action: built`, and recorded
  the local prefix, the compiler, arch 89 and all eight flags in `dist/BUILD.json`.
  The resulting `audiocpp_cli` (99 MB) and `audiocpp_server` (107 MB) both report
  `backends: cpu,cuda`.
- **`down` is pid-scoped and ownership-verified.** `up` persists
  `{pid, port, token, started_at}` (atomic write) with a random token that it
  also injects as `VOICEFORGE_SERVER_TOKEN` into the server's environment.
  `down` opens a pidfd for the recorded pid, checks `/proc/<pid>/environ` for
  that exact token, and only then signals — through the same descriptor — TERM,
  `wait(15)`, KILL, `wait(5)`; the wait is a `select` on the pidfd, never
  `os.kill(pid, 0)`. A pidfd alone proves continuity, not ownership, so a pid
  recycled with a live owner fails the token check and is never touched; no
  token (legacy file) also means no signal. Without a token match and with the
  server still up, `down` raises `EngineUnavailable` and keeps the pid file; if
  the server is gone the file is removed as garbage. It refuses with
  `EngineBusy` while a job runs unless `--force`. The two-servers-one-killed case
  is proven by a unit test (it signals the pid in the file and nothing else), not
  by a live pair of servers.
  Also measured: `audio.cpp` has no `/shutdown` (404), and the old HTTP path
  waited out its five-second grace period after a refusal. `down` now only waits
  when the endpoint answers below 400, so a real stop went from **5.33 s to
  0.217 s** with `via: "signal"`.
- **The event loop stays free.** Blocking handlers are plain `def`, so Starlette
  runs them in its threadpool; `GET /api/queue` answers during a render.
- **Admission crosses processes.** `SerialQueue` announces the running job
  through a `JobState` port (`out/active-job.lock` held with `flock` for the
  whole job, `out/active-job.json` written atomically), so `down` in a second
  terminal sees it and exits 2 ("a job is running") instead of stopping the host
  under a live render; `voice-forge queue` from that terminal reports
  `busy: true` with `active: {kind: render, pid: 72528}`. A second concurrent job
  is refused with `EngineBusy`.

E2E after the rebuild: `up` → pid 41376 with `out/server.pid` written, `warm` 0.6 s,
`render examples/dialogo.yaml` → 6.4 s for 2 lines, `down` → `{"status":"down",
"pid":41376}` leaving no stale pid file. The cross-process run was separate: a
ten-line render in one terminal (exit 0, 32.0 s), `queue` and a refused `down`
(exit 2) from another, then `down` exit 0 with `out/server.pid` and
`out/active-job.json` removed. 114 tests pass.

### P4 — Operator console (UI) — done

> Spec: [proposals/p4-ui.md](proposals/p4-ui.md) · Tasks: [tasks/p4-ui.md](tasks/p4-ui.md)

Before P4 the UI was one page: catalog table, design form, add form, render
textarea and a preview panel. It proved the API and nothing more. The console
replaced it with the four things an operator actually does, one screen each.

**Scope**
1. **Voices** — cards instead of a table: name, slug, origin badge
   (`designed` / `imported` / `derived`), language, rate, recipe summary,
   `derived_from` link when applicable, and the actions that belong to a voice
   (preview, derive, remove).
2. **Preview** — text, emotion selector, intensity and speed sliders, inline
   player, and a short history of the last takes so two emotions can be compared
   without leaving the page.
3. **Design** — prompt, candidate count, generated candidates played side by
   side, pick one and register it with its recipe; the neutral-reference rule
   surfaced inline instead of as a raw error.
4. **Narrate** — script editor with YAML validation, live cost estimate (lines ×
   rate), render button, and the queue state while it runs.
5. **Engine** — up / warm / down with real status, queue depth and the active
   device, so the lifecycle stops being a CLI secret.

**Constraints**
- Gradio 6.32.0, pinned, mounted at `/ui` with `gr.mount_gradio_app`. No Node, no
  build step, no CDN; the FastAPI app stays the single server. `SerialQueue`
  remains the only scheduler — Gradio's own queue is display plumbing, never a
  second admission path. The pin is recorded in the proposal; the measured cost
  is +221 MB and no torch.
- Every screen degrades honestly when the engine is down: it says so and offers
  `up`.
- Errors from the domain (`ValidationError`, `EngineBusy`, `VoiceExists`) render
  as operator language, not stack traces.

**Acceptance**
- A new voice can be designed, compared, registered and previewed without
  opening a terminal.
- Render a two-line script from the console and see the queue state while it runs.
- No UI action exists that the API cannot do; the UI is a client, never a special
  path.

**Outcome (2026-11-23)**
- **Five screens on one process.** Gradio 6.32.0 is mounted at `/ui` with
  `gr.mount_gradio_app`: Voices (cards, derive and remove folded into closed
  accordions), Preview (text, an emotion preset plus per-axis control behind
  *Advanced*, intensity, speed, three rotating slots), Design (audition
  candidates, play them, register the chosen one — the register block appears
  with the takes), Narrate (YAML editor, validation and
  estimate, streamed queue progress, `gr.Audio` result) and Engine (up / warm /
  down, real status, queue depth). No Node, no build step, no CDN.
- **Audition never touches the catalog.** `POST /api/voices/design/candidates`
  writes the takes to `out/candidates/` and returns a token;
  `POST /api/voices/design/register` stores the chosen candidate through the same
  path as the one-call `POST /api/voices/design`, writing the same `voice.json`.
- **The console is the only page.** `GET /` answers **308** to `/ui/`; `GET /ui`
  answers **200** with a meta-refresh to `/ui/` so Gradio's relative assets stay
  correct; `GET /ui/` is the app. The legacy vanilla template (`ui.py`) is
  deleted.
- **`SerialQueue` is still the only planner.** Gradio's own queue is never
  started; render, design and preview handlers submit to ours and paint
  `busy`/`pending`.
- Tests: **226**, no GPU or models required. The Narrate progress test blocks a
  synthesizer on a `threading.Event` and asserts an intermediate yield carries
  `busy`/`running` before the final one.

### P5 — Derive by timbre (voice conversion) — done

> Spec: [proposals/p5-derive-timbre.md](proposals/p5-derive-timbre.md) · Tasks: [tasks/p5-derive-timbre.md](tasks/p5-derive-timbre.md)

Current `derive` shifts pitch and formants (0 MB, instant). The missing half is
moving a voice **toward another voice's timbre**.

| Item | Value |
|---|---|
| Model | `tone-color-vc-f16.gguf` (OpenVoiceV2) — MIT, 65.6 MB (63 MiB) |
| Task | `--task vc --family tone_color_vc --audio <source> --voice-ref <target>` |
| Output | 22.05 kHz (the assembler already normalises mixed rates) |
| Code | a second `TimbreTransformer` port + `--timbre <slug>` |

```bash
voice-forge derive alex --timbre narrador-terror --slug alex-hibrido
```

Excluded: `seed_vc` (GPL-3.0), `vevo2` (CC-BY-NC-ND).

**Acceptance:** a derived voice keeps the source performance and the target
timbre, is registered with `derived_from` + both source hashes, and previews
distinctly from both parents.

**Outcome (2026-11-23)**
- **One-shot process, own model.** `voice-forge derive alex --timbre
  narrador-terror --slug alex-hibrido` ran the VC runtime in **1.0 s** and
  registered a **22,050 Hz mono** clip of **10.170 s** from a **10.176 s**
  source — the performance (timing, emphasis) is the source's. The recipe
  records both parents:
  `transform=timbre`, `timbre_from=narrador-terror`,
  `source_sha256=dae1f4d5…`, `timbre_sha256=5d0f75c2…`,
  `model=tone-color-vc-f16`. `reference_neutral` stays the source's, because
  the target contributes timbre only.
- **The derived clip is its own voice.** `voice-forge verify` reports all six
  catalog voices `ok`, including `alex-hibrido`; deleting either parent leaves
  it intact (unit test).
- **Objectively between its parents.** The same sentence was previewed with
  `alex`, `narrador-terror` and `alex-hibrido`; mean spectral centroid over the
  take: **2,006 Hz / 2,364 Hz / 2,310 Hz**, with RMS **-20.78 / -18.81 /
  -22.27 dB** and duration **5.2 / 4.8 / 5.1 s**. The hybrid sits beside the
  target and clearly away from the source — a measurement, not a listening
  claim.
- **The conversion is queued.** `derive` is model work, so the API, the CLI and
  the console submit it to the same `SerialQueue` as design and render; `down`
  sees it and a second conversion cannot race the GPU. The service also rejects
  an explicit pitch + timbre pair, and a timbre request with no converter
  configured fails with "timbre conversion is not configured".
- **Licence and disk.** `LICENSE` in `models/tone-color-vc/` is MIT
  (MyShell.ai, 2024), SHA-256 `7dcaff08…` matches the downloaded blob. The
  63 MB GGUF lives in `models/` and is gitignored, like every weight.
- Tests: **300**, no GPU or models required (283 before).

### P6 — Long-form delivery — done

> Spec: [proposals/p6-longform.md](proposals/p6-longform.md) · Tasks: [tasks/p6-longform.md](tasks/p6-longform.md)

Four independent slices. A (chapters) and B (acted lines) are shipped; C is a
pending decision and D is deferred.

**A — chapters: shipped (2026-11-23).**
`voice-forge render guion.yaml --chapter` splits the raw script on
`## chapter: name` markers, renders each group to `<out>-01.wav`, `-02.wav`… and
masters each file independently at `--lufs` (default −14), then **measures** the
result with `loudnorm`. The CLI prints one line per chapter
(`NN path duration LUFS lines name`) plus a total, and
`POST /api/dialogues/render` with `chapter: true` returns the same list. The
marker is a YAML comment, so the split happens on the raw text before parsing;
text before the first marker is the header and may only set `title`. Without
markers the old single-file path is unchanged. Real run:
`examples/guion-3-capitulos.yaml` → **−14.89 / −13.82 / −14.13 LUFS**
(6.00 / 5.00 / 5.55 s), all within ±1 LUFS of −14.

**B — acted lines: shipped (2026-11-23).**
A line may carry `source:` instead of `text`; the take is converted to the
line's voice with the P5 timbre converter and keeps its performance. `text` and
`source` are mutually exclusive (both or neither is a `ValidationError`), a
relative `source` resolves against the script's folder (`Dialogue.base_dir`, the
cwd for API text), and a render with acted lines but no converter configured is
refused before any model work. The converted segment's duration is read from the
produced wav. Real run: synthetic **2.300 s** + acted take converted **10.170 s**
(source 10.176 s) + 400 ms pause → mixed **12.870 s**, `verify` ok; E2E in
`tests/e2e/acted-lines/`.

**C — voice versioning: moved to the backlog (2026-11-23).**
`slug@2` was not built. A bare voice name has to keep meaning the same clip
forever, or every published render loses its reproducibility and `verify` stops
proving what aired. A correction is a new slug; if a script ever needs to follow
one, the address will be explicit (`voice: narrador@2`), never an implicit
latest. See the backlog entry and the decision log.

**D — duration guard: moved to the backlog.**
Off by default and not requested; the measurement that motivated it (≈25 %
longer under strong emotion) is recorded in the proposal, not enforced.

### P7 — Operational polish

> Spec: [proposals/p7-ops.md](proposals/p7-ops.md) · Tasks: [tasks/p7-ops.md](tasks/p7-ops.md)

Give `dist/` pruning an explicit, auditable command: the build tree (~9.7 GB) is
recreated by `runtime build --force`, so it can go between builds and must never
be deleted by hand. The 2026-11-23 cleanup (`build`, the superseded `build-cuda`
tree and the downloaded rpms) was done manually and is what the command automates.
Also add CI so a regression cannot reach main unnoticed. The build and stop
defects moved to P3; preview retention was solved by the three-slot rotation.

## Backlog (unprioritised)

> Detail: [proposals/backlog.md](proposals/backlog.md)

- Per-voice `conditioning: speaker | icl` — waiting for a character that needs it.
- Bilingual scripts (one voice per language, same character).
- Speaker diarisation of an imported long recording, to cut references.
- Emotion library: named presets (`terror-susurro`, `cierre-amargo`) stored per
  project, so a script can reference `emotion: terror-susurro`.
- Loudness report per render (LUFS integrated, true peak) instead of blind trust.
- Voice versioning, **only** as an explicit address (`voice: narrador@2`) with
  the bare name pinned to the original clip. Implicit latest was rejected in P6:
  it would change what an already-published script means without an edit. Needs
  a product decision on the bare-name rule before any code.
- Per-line duration guard (`max_duration_factor`), off by default: fail loudly
  instead of shipping a line that a strong emotion made ~25 % longer.

## Debt schedule

No open debt contracts.

## Decision log

| Date | Decision |
|---|---|
| 2026-11-20 | Apache/MIT only; IndexTTS excluded by licence |
| 2026-12-14 | Two-engine end state supersedes the row above for one model: Ming creates voices, IndexTTS-2.5 narrates (bilibili exception documented in `docs/models-tested.md`; host spec-only in `docs/index-tts-host.md`, mapping implemented) |
| 2026-12-14 | IndexTTS-2.5 HTTP host wired and smoke-verified (`engines/index_tts_host.py`, `index_tts_http` adapter, `VOICEFORGE_ADAPTER/SPEECH_ENGINE=indextts`); QwenEmotion text path opt-in after a measured inference OOM on 8 GB |
| 2026-11-20 | One instance, one job: reject a second `up`, queue the rest |
| 2026-11-20 | Identity is the clip, not the prompt; `ref_sha256` + `verify` |
| 2026-11-20 | Catalog is user data; no backup/migrate/prune features |
| 2026-11-20 | Neutral reference enforced at storage, audition always allowed |
| 2026-11-20 | Consent is the operator's responsibility, not a field |
| 2026-11-20 | Speaker-only conditioning is the default; ICL stays unimplemented |
| 2026-11-23 | The builder owns the CUDA prefix; no hand builds, and `dist/BUILD.json` is the only record of how the binary was made |
| 2026-11-23 | `down` is pid-scoped — it signals the pid `up` recorded, never a process name — and refuses while a job runs |
| 2026-11-23 | Blocking endpoints are sync handlers, so Starlette's threadpool keeps the event loop free |
| 2026-11-23 | Admission state is a file, not IPC: `flock` on `out/active-job.lock` held for the job plus atomic `out/active-job.json`; the kernel releases the lock on a crash, so no daemon and no stale "busy" |
| 2026-11-23 | The CLI keeps parity with the API/UI for the design flow: `audition` writes the same `out/candidates` layout and `register-candidate` writes the same `voice.json`, instead of a CLI-only path |
| 2026-11-23 | Stopping the host needs two facts: **pidfd for continuity, boot token for ownership, no `killpg`**. A pid file is a hint; a pidfd alone cannot tell our server from a stranger that inherited the number |
| 2026-11-23 | MCP is a **client of the API**, not a second engine: `voice-forge mcp` speaks stdio and calls `serve` over HTTP, so agent work enters the same `SerialQueue` and the admission lock stays the truth. No delete tool: an autonomous agent must not remove the operator's voices |
| 2026-11-23 | Voice conversion is a **second transformer backend with its own port and model**, not a variant of the pitch shift: `TimbreTransformer.timbre(source, target, out)` keeps `pitch` untouched, the VC model lives in its own one-shot process, and every `derive` — pitch or timbre — enters the serial queue so it is visible to `down` and cannot race the GPU |
| 2026-11-23 | Chapters are split on the **raw text**, not on parsed YAML: `## chapter:` is a comment, so `yaml.safe_load` erases it. The header before the first marker carries global keys only (`title`); its `lines` would be an unnamed chapter, so it is a `ValidationError` |
| 2026-11-23 | A voice name never changes meaning. P6 shipped chapters and acted lines; `slug@2` was rejected as implicit-latest versioning because it would make an old script render differently without an edit, and moved to the backlog as an explicit `narrador@2` address if a real correction ever needs one |
| 2026-11-23 | An acted line is a **conversion**, not a second synthesis: `source:` replaces `text`, its take is converted to the line's voice with the P5 timbre converter, and `emotion`/`speed` are ignored because the performance is the recording. Duration is read from the produced wav, never trusted from a return value. Relative takes resolve against the script's folder, stored as `Dialogue.base_dir`; API text has no folder, so it resolves against the cwd |
