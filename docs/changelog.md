# Changelog

## [Unreleased]

### Added
- **IndexTTS-2.5 HTTP host wired.** `engines/index_tts_host.py` (qwen
  precedent, stdlib HTTP side, flock singleton, lazy load, bf16 CUDA with
  honest CPU fallback) + `IndexTTSHttpEngine` adapter mapping domain
  emotion/speed through `index_tts_mapping`, one supervisor respawn per
  wedged job (400s never respawn), design refused (Ming creates voices).
  Selection: `VOICEFORGE_ADAPTER=indextts` or
  `VOICEFORGE_SPEECH_ENGINE=indextts` (`index-tts` alias); `auto` unchanged.
  `/synthesize` rejects unknown keys and out-of-range values with a loud
  400. Measured first run: QwenEmotion (`emo_text`) loaded by default OOM'd
  at inference on the 8 GB card, so it is opt-in
  (`VF_INDEXTTS_USE_QWEN_EMO=1`); with it off, `emo_text` is a loud 400.
  Smoke (`tests/e2e/index-tts-smoke/`): one Spanish line via
  `render --fragments` cloning a catalog voice — 22050 Hz non-silent,
  faster-whisper coverage 92 % token-exact, VRAM peak 6980 MiB used total.
  `doctor` now reports indextts `available` (host-script based).
- **`[pause]` intra-line markers.** A synthesised line's `text` may carry authored
  silences: `[pause]` (350 ms), `[pause 500]`/`[pause 500ms]` (milliseconds),
  `[pause 0.5s]`, clamped at 10 000 ms, adjacent markers summing, a leading marker
  silencing before the first word, unknown `[...]` passing as text. The dialogue
  service (`domain.script.parse_pause_spans`) synthesises span by span through the
  existing `SpeechSynthesizer` port, applies `tempo` per span BEFORE stitching
  (authored silences are never stretched) and hands the assembler a flat
  `[(wav, pause_ms)]` list; a trailing marker stacks onto `pause_after_ms`.
  Authored silence stacks on top of the engine's punctuation pauses, and there is
  no whole-line duration target: the port cannot mean one per span, so none is
  invented. Acted (`source:`) lines are untouched. Real-line smoke (fragments
  path, default engine): the authored 500 ms landed exactly between the span
  wavs (raw interior silence is longer — the engine pads its span wavs);
  evidence record in `tests/e2e/pause-marker/`.
- **A registered candidate carries its preview text as `ref_transcript`.**
  `register_candidate` (and therefore `design`) copies the brief's `preview_text`
  — the words the clip was generated saying — into the catalog entry's
  `ref_transcript`, so transcript-aware cloning hosts (the qwen host switches mode
  on its presence; the planned IndexTTS host consumes it) get it without a manual
  `add --transcript`. No preview text, no transcript: unchanged.
- **IndexTTS host contract (spec) + tested emotion mapping.** `docs/index-tts-host.md`
  specifies the future HTTP host on the qwen precedent (endpoints, `/health`
  capability block, `/synthesize` field allowlist with unknown keys rejected,
  per-op timeouts, wedge kill/respawn through the existing pidfd+token path,
  explicit up/warm/render/down with no auto-reap). The client mapping is
  implemented and unit-tested now, with no model load:
  `adapters/secondary/index_tts_mapping.py` (axes → `emo_vector` in the pinned
  order, `intensity` → `emo_alpha`, `hint` → `emo_text`, `speed` →
  `duration_factor` = 1/speed clamped 0.5–2.0). The host itself is not wired;
  `doctor` reports the engine as planned.
- **`voice-forge doctor` + `engines.yaml`.** A read-only diagnostic over a data
  table of the five engines (ming, chatterbox, qwen, cosyvoice3, indextts):
  per-engine availability (available / missing / unwired / planned — planned and
  unwired are never reported available, whatever is on disk), reason, install
  hint, model env/default, advisory VRAM floor vs the probed host total, and the
  would-be narrator from the existing `narrator_engine` selection. It runs
  without building the container, starts no host and loads no model.
  `narrator_engine` itself is unchanged (the table is a tested mirror of its
  defaults, not a second source of truth).
- **Chatterbox as the narrating engine.** `AudiocppChatterboxServer` performs the narration
  through the resident `audio.cpp` server (family `chatterbox`, MIT, 24 kHz native, cloning the
  catalog voice's reference); Ming still designs voices. `VOICEFORGE_SPEECH_ENGINE` is `auto`
  (Chatterbox when `VOICEFORGE_CHATTERBOX_MODEL` exists), `chatterbox` or `ming`. The eight
  emotion axes fold into its one control (`exaggeration`, lively raises, quiet lowers; a heuristic
  no ear has judged yet); the free-text hint and `speed` are ignored. `warm` borrows a catalog
  reference, because Chatterbox cannot speak without one. Chosen by the operator's ear on
  2026-12-08 (clean with a 118 s human recording as the reference; Ming boxy, Zonos3 rain-like
  noise and clipped word endings). Measured on 14 real lines through the server: 60 s, half of
  what one process per line takes.
- **`voice-forge verify-lines <manifest>`**: transcribes every fragment with whisper.cpp and
  compares it with the text that was sent (share of the words heard, and of the last five, which
  is where a cut line shows). Writes `coverage` and `tail` into the manifest; exit code 3 if a
  line falls below `--min` (0.85) or `--min-tail` (0.6). Needs `VOICEFORGE_WHISPER_BIN` and
  `VOICEFORGE_WHISPER_MODEL`. It reports and never re-renders. On its first real run it found
  that the language was not reaching the engine.

### Changed
- **Licence record corrected: IndexTTS-2.5 adopted for narration (exception).** The
  operator's two-engine decision (Ming creates voices, IndexTTS-2.5 narrates)
  supersedes the blanket Apache/MIT-only admission stated in older entries. New
  [`docs/models-tested.md`](models-tested.md) records every model tried or
  researched with its status and why — Ming narration rejected by ear (kept for
  creation), Chatterbox current default at a fixed ~192–198 wpm (upstream retired,
  to be superseded once the IndexTTS host is wired), CosyVoice3-GGUF measured
  mel-resize speed only with L3 seed truncation (unwired), Zonos3 and F5-Spanish
  rejected and deleted, Qwen as host precedent — and documents the bilibili
  exception (free below 100M MAU / RMB 1B revenue; LICENSE retained in
  `models/IndexTTS-2.5/`). README, `docs/architecture.md`, `docs/context.md`,
  `docs/roadmap.md` and AGENTS.md no longer state that IndexTTS is excluded.
- **The master is a constant gain and a true-peak limiter, not `loudnorm`.** The operator heard the
  mastered file as dirty. Measured on Chatterbox with the operator's voice: the raw output is -33.4
  LUFS with a 22 dB crest, so reaching -15.5 LUFS with `loudnorm` squashed 8 dB of peaks (crest 14 dB);
  the signal-to-noise ratio at equal loudness was identical (the master adds no noise of its own, it
  lifts the engine's by the gain). FFmpeg documents a dynamic and a linear mode for `loudnorm`; the
  single-pass default rides the gain. The new master measures the integrated loudness, applies one
  constant gain, and limits only the peaks over -1.5 dBTP (4x oversampled, as FFmpeg recommends), so a
  peaky voice ends quieter than the target instead of being compressed. Compared at -18 LUFS on the same
  audio, the waveform differs from a pure gain by -20.4 dB with this system, -17.7 dB with `loudnorm`
  and -11.3 dB with `dynaudnorm`. The default target is now **-18 LUFS** (`--lufs`, `VOICEFORGE_LUFS`,
  the API and the MCP tool); YouTube is reported to turn loud videos down and not to turn quiet ones up
  (third-party sources). A real ffmpeg test fails with the old master and passes with the new.
- `measure_lufs` returns `None` for silence (it returned -inf, and a gain computed from it was infinite).

### Fixed
- **The language of a Chatterbox request goes in the body, not in `options`.** The server reads
  `language` from the top level of `/v1/audio/speech`; inside `options` it was ignored and
  Chatterbox spoke Spanish with an English accent ("digerón" for "dijeron"), 10 of 14 lines
  passing the check instead of 14. Ming reads it from `options` and is unchanged.

- **`render --fragments`: one wav per line, nothing joined.** `--out` is a folder; it
  receives `line-0000.wav`... and a `manifest.json` (per line: voice, text, file, real
  duration read from the wav, `pause_after_ms`). The silence between lines is then the
  montage's decision, a defective line can be rendered again alone, and the per-line
  timings a video needs now exist. No mastering is applied to fragments (the joined
  piece is mastered as a whole). The synthesis loop is shared with the one-file render,
  so both paths stay in step (358 tests pass, 3 new). Measured on 14 real lines:
  14 fragments, 100.0 s of speech.

- **`render --fragments --trim [DB]`** cuts the silence off both ends of every line
  below DB (default -50), keeping a 30 ms margin and a 10 ms fade at each end so a join
  does not click. The milliseconds removed per line are recorded as `trimmed_ms`. New
  port `SilenceTrimmer`, adapter `FfmpegSilenceTrimmer`. `--trim` without `--fragments`
  is refused.
- **`join <manifest.json> --out <wav> [--gap-ms N] [--lufs L | --no-master]`** joins the
  fragments of a `--fragments` render with the silence the montage chose (`--gap-ms`
  replaces every line's `pause_after_ms`; without it each keeps its own) and masters the
  whole once, never line by line. It reuses `AudioAssembler`, needs no model and does not
  queue. Measured on 14 real lines trimmed: asked 1200 ms, heard 1.23-1.25 s; asked
  900 ms, heard 0.92-0.94 s (the margin adds about 50 ms). 363 tests pass, 5 more.

### Changed
- **`join --rate N`** (default 48000, range 44100..96000) sets the sample rate of the joined file;
  `AudioAssembler.assemble` gains a keyword `out_rate`. A mastered file was already 48 kHz. Going
  from 44.1 to 48 kHz adds no content (it is the video standard, so nothing resamples it later);
  a rate below 44.1 kHz is refused. 366 tests pass.

### Fixed
- **The assembler no longer takes the first line's sample rate for the whole piece.** A timbre
  conversion comes out at 22.05 kHz and the synthesised lines at 44.1; with the converted line
  first, the entire join was silently brought down to 22.05 kHz. The highest rate now wins
  (a real ffmpeg test fails without the fix, 364 tests pass).

### Documented
- Operator listening test, 2026-12-08: the `tempo` time-stretch (rubberband and atempo
  at 0.82) sounded robotic "like a loudspeaker"; the raw and the mastered renders
  without it were the best. Spectral metrics did not show it. Prefer shorter lines
  and `pause_after_ms` to slow a narration.
- Punctuation is a weak pause control: any sign gives 0.2-0.45 s, repeated signs
  (`;;;`, `,,,`, `...`) add nothing, signs separated by spaces add up only slightly
  (five spaced commas: +1.2 s over one sign). Silences above ~0.4 s need
  `pause_after_ms` or fragments.

## [0.20.0] - 2026-12-07

### Added
- **`tempo`: a speaking-rate control that works.** The model speaks at about
  190 words per minute whatever it is asked: measured on the same paragraph,
  `speed` 0.85 changed nothing and 1.15 was slower, and instructions such as
  "narra muy despacio" moved it +0 to +4%. `tempo` time-stretches the rendered
  line afterwards, pitch kept (`rubberband` with formant preserved when ffmpeg has
  it, `atempo` otherwise). `render --tempo 0.72` sets it for every line that has
  none (190 to 140 wpm on a 14-line chapter), a line can carry `tempo: 0.8`, the
  written silences are never stretched, range 0.5..1.5, default 1.0 changes
  nothing. A new port (`TimeStretcher`) and adapter (`FfmpegTimeStretcher`);
  `speed` and every existing behaviour are untouched (301 existing tests pass,
  7 new ones).

### Documented
- The model answers to punctuation: a comma or full stop is a pause of about
  0.2 to 0.4 s, a text with no punctuation runs about 10% faster, a new line adds
  no pause.

## [0.19.2] - 2026-11-23

### Changed
- **No machine paths in the repository.** Documentation and the optional qwen
  adapter no longer carry absolute paths from the developer's box: placeholders
  (`/path/to/voice-forge`, `/path/to/qwen-tts/.venv`), `HF_HOME` defaults to the
  standard cache, and `VOICEFORGE_ENGINE_PYTHON` defaults to `python3` instead of
  a local venv.
- **README: which model does it use.** A dedicated section names both GGUF
  models (Ming-3.0-TTS Q8_0 and tone-color-vc-f16, both MIT), their licences,
  sizes, output rates, the audio.cpp runtime that runs them, the exact download
  URLs and the environment variables that override each path.

## [0.19.1] - 2026-11-23

### Changed
- **The narration builder opens with one line, not three.** Three empty rows
  read as "fill this whole page"; one row reads as "say one thing, then add".
  Remove is disabled while only one line is shown, so the builder can never
  collapse to an empty page.

## [0.19.0] - 2026-11-23

### Added
- **Narrate is a line builder by default.** The tab now opens on up to eight
  pre-created rows — three visible, five hidden — each with a voice dropdown
  from the catalog, a text box, an emotion preset, a speed slider and a pause in
  milliseconds. *Add line* / *Remove last line* toggle visibility; hiding a row
  clears it, so re-adding starts empty. A single *Intensity* slider applies to
  the whole file, and *Validate + estimate* / *Render lines* work on the rows.
  A row with empty text is ignored; a missing voice is reported with its row
  (`line 3: pick a voice`).
- `dialogue_from_rows`, `estimate_dialogue` and `render_dialogue` in
  `webui/narrate.py`. The builder and the YAML editor both end in
  `render_dialogue`, so there is one progress loop and one render path to keep
  correct.

### Changed
- **The YAML editor is now *Advanced*.** It moved into a closed accordion
  labelled *Advanced: raw YAML (chapters, acted lines)*; chapters (`## chapter:`)
  and acted lines (`source:`) remain YAML-only, stated in its text. Its buttons
  are labelled *Validate YAML + estimate* and *Render YAML* so they cannot be
  confused with the builder's. The output path and *Master LUFS* stay shared,
  placed once above both modes.
- The eight builder voice dropdowns refresh with the catalog, exactly like the
  derive, remove and preview dropdowns: a voice registered in Design becomes
  selectable in Narrate without reloading the page.
- `estimate_script` is now "parse the YAML, then delegate to
  `estimate_dialogue`"; `render_script` is "parse the YAML, then delegate to
  `render_dialogue`". Behaviour is unchanged.

## [0.18.2] - 2026-11-23

### Fixed
- **The voice cards had classes but no stylesheet.** `webui/voices.py` emitted
  `vf-cards` / `vf-card` / `vf-badge` / `vf-meta`, yet nothing ever shipped CSS:
  the console rendered every voice as a stack of paragraphs. `webui/styles.py`
  now owns `CONSOLE_CSS`, and `mount_console` passes it to
  `mount_gradio_app(css=...)` — Gradio 6 dropped `css` from the `Blocks`
  constructor, so the mount is where it has to go.

### Changed
- **The voices list reads as a grid of cards.** Auto-fill grid (280 px minimum),
  border + radius, secondary background and a hover lift; name and origin badge
  share the header row; language, sample rate and tags are chips;
  `non-neutral reference` appears only on the voices that actually carry one;
  the recipe and the reference transcript are clamped to two lines;
  `derived_from` / `timbre_from` moved to a single lineage line. Cards are
  ordered by name, and a `N voices` counter sits above them. Every value is
  escaped.
- **Preview slots and design candidates share the same styling** (bordered
  blocks, full-width players) instead of falling back to raw markup.
- The palette uses Gradio's own CSS variables, so the console follows light and
  dark themes; only the origin badges carry literal colours, on translucent
  backgrounds.

## [0.18.1] - 2026-11-23

### Changed
- **The console now shows the essentials first and the rest one click away.**
  The default view used to render 100 % of the options 100 % of the time: two
  write forms next to the voice cards, eight emotion sliders, an empty register
  block, a duplicated "Refresh status" row at the bottom, and Gradio's own
  footer (API, "built with Gradio", settings, runs). Concretely:
  - **Preview** leads with an **Emotion** dropdown — `neutral`, `miedo`,
    `tristeza`, `alegría`, `enfado`, `sorpresa`, `calma`, `melancolía`, `asco` —
    next to intensity and speed. The eight axes moved into a closed
    *Advanced: per-axis control*. Any axis above 0 overrides the preset, so one
    name is enough for the usual take and the sliders are still one click away.
  - **Voices** keeps the cards as the screen; *Derive a new voice* and *Remove a
    voice* are closed accordions.
  - **Design** reveals *Register the chosen candidate* only once candidates
    exist, and clears its message on every generation run.
  - **Gradio's footer is gone** (`footer_links=[]` in `gr.mount_gradio_app`) and
    so is the duplicated global status row: the Engine tab already reports live
    status and queue depth, and Narrate already shows the queue.
  - **The header** counts voices and languages only; adapter, device and model
    stay in the Engine tab, where they can be read next to the live status.
- **No capability was dropped.** Every form, slider, button, player and preview
  slot is still reachable; only the default visibility changed.

## [0.18.0] - 2026-11-23

### Added
- **`voice-forge render SCRIPT --chapter`.** A long script can now carry
  `## chapter: name` markers: the render splits on them and writes
  `<out>-01.wav`, `-02.wav`… one file per chapter, in the output directory.
  Each chapter is mastered independently at `--lufs` (default −14) and then
  **measured**, so the CLI prints `NN path duration LUFS lines name` and a total
  instead of one opaque file.
- **`POST /api/dialogues/render` accepts `chapter: true`** and returns
  `{"job": …, "chapters": [{name, path, duration_s, lufs, lines}]}`; without it
  the response keeps its previous shape. Chapter work still goes through the one
  `SerialQueue`.
- **The marker is a YAML comment, so the split runs on the raw text** before
  parsing. Text before the first marker is the header and may only set `title`;
  carrying `lines` there is an error, a block without `lines` is an error that
  names the chapter, and a marker without a name becomes `chapter N`. A script
  with no marker is one chapter, byte-for-byte the old behaviour.
- **Loudness is a report, not a gate.** `AudioAssembler` gains
  `measure_lufs()`, implemented with `ffmpeg -af loudnorm=print_format=json`
  (`input_i`). A missing binary or unreadable reading returns `None` instead of
  failing a render that already succeeded.
- **Real run.** `examples/guion-3-capitulos.yaml` → 3 files,
  **−14.89 / −13.82 / −14.13 LUFS**, durations **6.00 / 5.00 / 5.55 s**,
  re-measured with ffmpeg: all inside ±1 LUFS of −14.
- **Acted lines: a script can mix `text:` with `source:`.** A line with
  `source: path/to/take.wav` is not synthesised: the recording is converted to
  that line's voice with the P5 timbre converter and keeps its own performance.
  `text` and `source` are mutually exclusive (both or neither is a
  `ValidationError` naming the line), and `emotion`/`speed` are ignored on an
  acted line because the interpretation already lives in the take;
  `pause_after_ms` still applies. The converted segment's duration is read from
  the produced wav, never trusted from a return value.
- **Relative takes resolve against the script's folder.** `Dialogue` gains
  `base_dir`, set by `load_dialogue`/`load_chapters`; a script sent as text
  through the API has no folder, so `source` resolves against the cwd. A missing
  take is a `ValidationError` with the resolved path, raised before any model
  call. A render with acted lines but no converter configured is refused with
  "this render has acted lines but no converter is configured".
- **Container reuses one converter** for acted lines and `derive --timbre`.
  The console's Narrate help and the MCP `render_dialogue` docstring document
  `source:`.
- **Real run (mixed).** Synthetic line **2.300 s** + acted take converted
  **10.170 s** (source `catalog/alex/ref.wav`, 10.176 s) + 400 ms pause →
  **12.870 s** in one mastered file, `verify` ok. E2E in
  `tests/e2e/acted-lines/`.
- **Tests: 324** (315 before), still without GPU or models.

### Changed
- **P6 closed with chapters and acted lines.** Voice versioning (`slug@2`) was
  not built: an implicit latest would make an old script render differently
  without an edit, so it stays in the backlog as an explicit `narrador@2`
  address. The per-line duration guard stays deferred by the operator.


## [0.17.0] - 2026-11-23

### Added
- **`voice-forge derive --timbre SLUG`.** A voice can now borrow another catalog
  voice's timbre while keeping its own performance (timing, emphasis, emotion):
  one MIT conversion model (`tone-color-vc-f16.gguf`, OpenVoiceV2, 63 MB) behind
  a new `TimbreTransformer` port, run as a one-shot `--task vc` process. The
  result is a normal catalog voice with `origin: derived` and a recipe that
  records **both** parents by hash (`timbre_from`, `source_sha256`,
  `timbre_sha256`, `model`). Pitch (`--pitch`) and timbre are mutually exclusive;
  sending both is a 400/exit 2, and `--pitch` with no `--timbre` keeps the
  historical `-2.0` default.
- **Timbre conversion is queued.** `derive` is model work, so the REST API, the
  CLI and the console submit it to the same `SerialQueue` as design and render;
  `down` sees it from another process and two conversions cannot race the GPU.
- **The console gains a timbre dropdown** beside the pitch slider (it wins when
  set), cards show `timbre_from`, and the MCP `derive_voice` tool accepts
  `timbre` and sends no `pitch` when it is used.
- **The VC model lives in `models/tone-color-vc/`** (gitignored), overridable
  with `VOICEFORGE_TIMBRE_MODEL`. `LICENSE` is MIT (MyShell.ai, 2024); the GGUF
  SHA-256 starts with `7dcaff08`.
- **Real run.** `derive alex --timbre narrador-terror --slug alex-hibrido`
  exited 0 in 1.0 s, produced a 22,050 Hz mono clip of 10.170 s from a 10.176 s
  source, passed `verify`, and measured between its parents: mean spectral
  centroid 2,006 / 2,364 / 2,310 Hz (source / target / hybrid).
- **Tests: 300** (283 before), still without GPU or models.

## [0.16.0] - 2026-11-23

### Added
- **`voice-forge mcp`.** The catalog becomes **MCP tools** over stdio, so an
  agent in another project can list voices, audition one with emotion, render a
  YAML script, design/register candidates, clone and derive voices, and read
  engine/queue status. Twelve tools; `docs/mcp.md` has the table and the
  Claude Desktop / OpenCode configuration.
- **The MCP server is a client of the API, not a second engine.** Every tool is
  an HTTP call to the running `serve`, so agent work enters the same
  `SerialQueue` (FIFO between agents) and the admission lock stays the truth.
  This makes `voice-forge serve` a documented prerequisite: without it each tool
  fails with the command that starts it.
- **The catalog is protected, not just respected.** No delete tool exists; a
  refused connection and an API error both surface as readable tool errors; and
  `render_dialogue` resolves `out` and rejects any path outside the output
  directory or inside `catalog/` (symlinks included), so a hallucinated path
  cannot overwrite `ref.wav`. `clone_voice` only reads an existing regular file
  and cannot choose a destination.
- **Real stdio handshake test.** `tests/e2e/mcp-stdio/handshake.py` drives
  `initialize` → `notifications/initialized` → `tools/list` → `tools/call`, proves
  every stdout line is JSON, and checks that after a refused catalog render
  `voice-forge verify` still reports every voice `ok`.
- **Tests: 283** (233 before), still without GPU or models.

## [0.15.1] - 2026-11-23

### Added
- **`voice-forge audition` and `voice-forge register-candidate`.** The CLI now
  covers the two-step design flow the API and the console already had:
  `audition DESCRIPTION` generates candidates through the serial queue, writes
  them to `out/candidates/` with an `AuditionStore` sidecar and prints the token
  plus one absolute path per candidate; `register-candidate TOKEN --pick N
  --slug …` registers the chosen one, keeping the audition's `--emotional` flag
  without asking for it again. Both write the same `voice.json` as `design`, and
  a domain error (an emotion word without consent, no candidates, an unknown
  token, a pick out of range) still exits 2 through `main()`.
- **Tests: 233** (226 before), still without GPU or models.

## [0.15.0] - 2026-11-23

### Added
- **Operator console at `/ui`.** A Gradio 6.32.0 app mounted on the same FastAPI
  process (`gr.mount_gradio_app`, no Node, no build step): **Voices** (cards with
  origin badge and `derived_from`, derive, remove), **Preview** (text, the eight
  emotion axes, intensity, speed, three rotating slots), **Design** (audition
  candidates, play them side by side, register the chosen one) and **Engine**
  (up / warm / down, real status, queue depth). `SerialQueue` remains the only
  scheduler; the console displays `busy`/`pending` instead of replacing it.
- **The console stays in step with the catalog.** Every action that changes
  voices (register, derive, remove, refresh) returns the header count and the
  three voice dropdowns, so a voice registered in Design is selectable in
  Preview without reloading the page. Found by driving the console in a real
  browser, not by reading the config payload.
- **Narrate screen.** YAML editor seeded from `examples/dialogo.yaml`, a
  "Validate + estimate" button that counts lines, sums `pause_after_ms` and
  applies the measured `SECONDS_PER_LINE = 3.2`, an output path (default
  `out/narrate.wav`), an optional LUFS master, a streamed render that re-reads
  the queue every 0.2 s, and a `gr.Audio` result.
- **Audition API.** `POST /api/voices/design/candidates` writes the takes to
  `out/candidates/` and returns a token; `POST /api/voices/design/register`
  registers one candidate by token and index. Both are served statically under
  `/candidates/`; nothing enters the catalog until the operator has listened.

### Changed
- **The legacy single-file page is gone.** `adapters/primary/ui.py` is deleted;
  `GET /` answers **308** to `/ui/`, `GET /ui` answers **200** with a
  meta-refresh to `/ui/`, and `/ui/` is the console. No template remains that
  duplicates the API.
- **Tests: 226** (215 before), still without GPU or models. The new Narrate
  test proves the generator yields an intermediate `busy`/`running` line while a
  synthesizer is blocked, before the final path and duration.

## [0.14.2] - 2026-11-23

### Fixed
- **`down` no longer signals a pid it cannot prove is its own.** A pid file can
  outlive its server, and the kernel recycles pids, so a live stranger can
  inherit the number. `up` now generates a random boot token, injects it as
  `VOICEFORGE_SERVER_TOKEN` into the server's environment and stores it in
  `out/server.pid` (`{pid, port, token, started_at}`, written atomically). `down`
  opens a pidfd, verifies the token in `/proc/<pid>/environ` (exact entry, not a
  prefix), and only then signals — TERM, `wait(15)`, KILL, `wait(5)` all on the
  same descriptor, with the wait driven by `select` on the pidfd instead of
  `os.kill(pid, 0)`. A pidfd alone only proves continuity; the token proves
  ownership. No token (a legacy pid file) or a mismatch means no signal: the pid
  file is kept and `down` raises `EngineUnavailable` while the server still
  answers, or the file is removed as garbage when it does not. Verified with a
  foreign live `sleep` in the pid file: `down` exited 0 with `via: "garbage"`
  and the `sleep` kept running. `killpg`, `getpgid` and signalling by process
  name are gone from the codebase.
- **`down` from 5.3 s to 0.2 s.** `audio.cpp` does not implement `/shutdown` (it
  answers 404), and the stop path waited out its five-second grace period after
  the refusal. It now waits only when the endpoint acknowledges with a status
  below 400, so a real stop finished in 0.217 s with `via: "signal"` and removed
  its pid file. The qwen `EngineSupervisor` uses the same scheme, accepts a
  legacy plain-text pid file, and never signals one that has no token.
- Tests: **143** (114 before).

## [0.14.1] - 2026-11-23

### Fixed
- **Admission control now crosses processes.** Each CLI invocation builds its
  own `SerialQueue`, and `busy()` read only an in-memory flag, so
  `voice-forge down` from a second terminal stopped the host under a render
  started in the first; `voice-forge queue` showed an empty queue for the same
  reason, and the render died with no error line of its own. A new `JobState`
  port with a `FileJobState` adapter keeps `out/active-job.lock` locked with
  `flock` for the whole job and writes `out/active-job.json` (`{job_id, kind,
  pid, started_at}`) atomically; the kernel drops the lock if the process dies,
  so a crash cannot leave a false "busy". `SerialQueue.busy()` and
  `snapshot()["active"]` read that state, and a truly concurrent second job is
  refused with `EngineBusy`. Verified across processes: a ten-line render in one
  terminal, `queue` from another reporting `busy: true` with `active: {kind:
  render, pid: 72528}`, `down` from that second terminal exiting 2 ("a job is
  running; wait for it or use `down --force` to discard it"), the render
  finishing exit 0 in 32.0 s, and the later `down` exiting 0 with
  `out/server.pid` and `out/active-job.json` removed. Tests: 114 (108 before).

## [0.14.0] - 2026-11-23

### Fixed
- **`runtime build` no longer ships a silent CPU binary.** The builder detects a
  local CUDA toolkit prefix (`dist/cuda/usr/{lib64,include}`) and adds
  `CUDAToolkit_ROOT`, `CMAKE_CUDA_COMPILER`, `CMAKE_LIBRARY_PATH`,
  `CMAKE_INCLUDE_PATH` and the two `-I` flags that `FindCUDAToolkit` does not
  export. A full `runtime build --backend cuda --force` now runs unattended
  (~21 min, `action: built`) and `dist/BUILD.json` records the prefix, the
  compiler, arch 89 and all eight flags. `builder-cuda-prefix` is closed.
- **`down` stops only the server it started.** `up` persists
  `out/server.pid` (`{pid, port, started_at}`) and `down` signals that pid
  group, escalating to `SIGKILL` after 15 s; it raises `EngineBusy` while a job
  runs unless `--force`. It no longer matches by process name.
  `server-kill-by-name` is closed.
- **The API no longer freezes the event loop during a render.** Blocking
  handlers are plain `def`, so Starlette runs them in its threadpool and
  `GET /api/queue` answers while work is in flight. `api-blocks-event-loop` is closed.

### Changed
- **CUDA runtime rebuilt by the builder, not by hand.** `audiocpp_cli` (99 MB)
  and `audiocpp_server` (107 MB, stripped) both report `backends: cpu,cuda`.
- **End-to-end check after the rebuild:** `up` → pid 41376 with
  `out/server.pid`, `warm` 0.6 s, `render examples/dialogo.yaml` → 6.4 s for
  2 lines, `down` → `{"status":"down","pid":41376}` with the pid file removed.
- **Tests: 108** (95 before), still with no GPU or models required. The
  concurrency test was verified red against the old `async def` handler.
- **`dist/` pruned to what the runtime needs.** Removed the build tree (9.7 GB),
  the superseded hand-build tree (782 MB) and the downloaded rpms (177 MB);
  `dist/` is down from 12 GB to 1.1 GB. `bin/`, `cuda/` and `src/` stay, and the
  system was exercised end to end afterwards (`up` → 6.4 s render → `down`).
- Docs follow the code: the roadmap's debt schedule is empty, `context.md`,
  `architecture.md`, the README and the P3 proposal/tasks describe the builder
  as the only way the runtime gets built.

## [0.13.3] - 2026-11-23

### Changed
- **Docs reconciled with what the code does.** README, `context.md` and
  `architecture.md` now describe the shipped stack: Ming-3.0-TTS over
  `audio.cpp` as the default adapter pair, the CUDA build under `dist/` as a
  hand build today, and `engines/qwen_host.py` as the optional alternative host
  rather than the main path. Six ports, not five.
- **UI stack decision recorded.** P4 is a pinned Gradio 6.x app mounted at
  `/ui`, not a vendored React client. The change was decided by measurement
  (+221 MB, no torch, no build step) and it reverses the 0.13.0 note that
  rejected Gradio.
- **Tests: 95** (the roadmap snapshot said 93).

### Added
- **P3 expanded with a third silent failure.** HTTP handlers are `async def`
  but call the blocking `queue.wait(...)`, so `GET /api/queue` cannot answer
  while a render runs. Tracked as `api-blocks-event-loop` with a task,
  an acceptance check and a debt-schedule row.
- P3 task list corrected: `up()` does not persist a pid in the default adapter,
  so the targeted `down` starts by writing one.

## [0.13.2] - 2026-11-20

### Changed
- **Roadmap reordered: risk before features.** The two open debts (builder
  CUDA prefix, kill-by-process-name) became **P3**, ahead of the UI. Both fail
  silently, and a console built on top would present their symptoms as UI bugs.
- Phases renumbered and their documents renamed to match: P3 de-risk,
  P4 console, P5 derive-by-timbre, P6 long-form, P7 operational polish. Every
  cross-link (roadmap, proposal index, task index, spec ↔ tasks) updated.


## [0.13.1] - 2026-11-20

### Added
- **`docs/tasks/`**: every pending phase now has a numbered task breakdown with
  the files it touches, a check that decides completion, an estimate and a
  definition of done. The roadmap links spec + tasks for each phase, and each
  proposal links its own list.

### Notes
- P5 is split into four independent slices (chapters, acted lines, versioning,
  duration guard) so it can ship incrementally instead of as one big phase.
- P6 includes removing the `[DEBT]` markers as explicit tasks, so the marker and
  its roadmap row cannot drift apart.


## [0.13.0] - 2026-11-20

### Added
- **`docs/proposals/`**: one spec per roadmap phase (UI console, timbre derive,
  long-form delivery, operational polish) plus an explicit backlog. Each holds
  the design decision, the rejected alternatives and testable acceptance
  criteria; the roadmap links to them instead of carrying the detail.
- P3 (UI) is specified as a **React client served by FastAPI**, with UMD builds
  and `htm` vendored into the repo: no build step, no CDN, no Node. Gradio is
  documented as rejected (dependency weight and framework lock-in) with Preact
  named as the drop-in alternative if `react-dom` ever feels heavy.

### Changed
- **Previews live in three rotating slots** (`slot-0..2.wav`, oldest overwritten)
  with a `slot-N.json` sidecar for provenance. Measured: four previews leave
  exactly 3 files, 356 KB. The `[DEBT] preview-retention` contract is closed.


## [0.12.0] - 2026-11-20

### Added
- **`derive`**: take a catalog voice, modify it, and register the result as a
  new voice. `voice-forge derive alex --slug alex-grave --pitch -3`, plus
  `POST /api/voices/{slug}/derive`.
  - Transform today: pitch/formant shift via ffmpeg (no model, no download),
    bounded to ±6 semitones. `asetrate` moves pitch *and* formants, which is
    what changes perceived age and build; `atempo` restores the duration.
  - Origin `derived`, with `derived_from`, `transform`, `pitch_semitones` and
    the source clip's SHA-256 in the recipe. The source voice is never touched.
  - Neutrality is inherited from the source: a transformation adds no emotion.

### Verified
`alex` (human clone) → `alex-grave` at −3 semitones: registered, previews at
2.1 s vs 2.0 s, both 44.1 kHz, catalog now shows three origins
(`designed`, `imported`, `derived`).


## [0.11.0] - 2026-11-20

### Fixed
- **Pauses played 46 % short.** The assembler generated silence at 24 kHz and
  concatenated it with 44.1 kHz lines; the concat demuxer does not resample, so
  a declared 500 ms gap played 272 ms. Every render so far had truncated pauses.
  Now the target rate is probed from the first segment, every segment is
  normalised to it, and silence is generated at that rate. The two-character
  dialogue went from 11.69 s to 12.35 s — the recovered pause time.
- Covered by tests: pauses keep their length with 44.1 kHz lines, and mixed
  24 kHz / 22.05 kHz segments are normalised before concatenating.


## [0.10.0] - 2026-11-20

### Added
- **Preview / audition** (`voice-forge preview`, `POST /api/voices/{slug}/preview`,
  and a section in the web UI): render a catalog voice with any emotion without
  touching the catalog. Writes to `out/previews/<slug>-<emotion>.wav` and serves
  it at `/previews/`.
- The neutral-reference rule now applies **only to storage**. Auditioning an
  emotional take is the normal way to decide whether to keep a voice, so it is a
  read-only operation: no new slug, no recipe change, no `reference_neutral`
  flip.

### Measured (CUDA, resident server)
`voice-forge preview` on the catalog voice: 1.1 s wall for a 2.5 s emotional
take; the neutral take is 2.0 s.


## [0.9.0] - 2026-11-20

### Added
- **Neutral-reference rule, enforced.** A catalog voice is a neutral identity;
  emotion belongs to each line. `design` and `add` now refuse a description
  whose instruct carries emotion words, and the operator must pass
  `--emotional` (CLI) or `"emotional": true` (API) to accept a non-neutral
  reference. The decision is stored as `reference_neutral` in `voice.json`.
- Matching is on Spanish stems (`enfad`, `aterrad`, `trist`…) plus English
  whole words, so `enfadada` is caught but `pausado` and `contenido` are not.
  Delivery words (`susurrante`, `ritmo lento`) are style and are allowed.


## [0.8.0] - 2026-11-20

### Added
- **CUDA build without touching the system.** Nobara ships CUDA in pieces and
  has no cuFFT, so `libcufft` + `libcufft-devel` were downloaded and extracted
  into `dist/cuda/` (`dnf download` + `rpm2cpio`), and CMake was pointed at that
  prefix. Nothing installed, no `sudo`, nothing in `/usr`.
  - The prefix needs **include flags**, not just `CMAKE_LIBRARY_PATH`:
    `FindCUDAToolkit` finds the library but does not export headers from a
    non-standard root, and `nvcc` fails on `#include <cufft.h>`.
  - `runtime_lib_path` is auto-detected (`dist/cuda/usr/lib64`) and injected as
    `LD_LIBRARY_PATH` into the CLI and the server process.
- `VOICEFORGE_DEVICE` now defaults to `cuda`.

### Measured (same two-line script, Q8_0)
| Path | Wall time | Audio |
|---|---|---|
| CLI, CPU, per call | 40.2 s | 11.5 s |
| Server, CPU, speaker-only | 25.6 s | 6.4 s |
| **Server, CUDA** | **2.5 s** | **6.1 s** |

Per line on CUDA: ~1.9-2.1 s including a cold process; warm server requests
finish in about a second. `up` takes 1.2 s and `warm` 0.6 s.


## [0.7.0] - 2026-11-20

### Added
- **Server transport** (`VOICEFORGE_TRANSPORT=server`, the default): the model
  lives in `audiocpp_server` and answers `/v1/audio/speech`, so narration stops
  paying a model load per line. `AudiocppServerControl` gives a real
  on/warm/use/off cycle again.
- Server request contract verified by hand before implementing: `voice_ref`
  (path string, or `{type,path|base64}`), `options` carrying `language`,
  `template_name`, `instruct`, `seed`.

### Fixed
- **`reference_text` was sabotaging every line.** It enables the acoustic
  prefix (ICL) mode: measured 22 s per line and 5.1 s of audio for a 2.6 s
  sentence — the model continues the reference. Speaker-only conditioning is
  9.5 s with the right length. Both adapters now omit it; identity comes from
  the speaker embedding, performance from the instruction.
- The server control was receiving the CLI binary and failing with
  "missing required --model argument".

### Measured (same two-line script, CPU, Q8_0)
| Path | Wall time | Audio |
|---|---|---|
| CLI, per call | 40.2 s | 11.5 s |
| Server + `reference_text` | 46.4 s | 11.5 s |
| **Server, speaker-only** | **25.6 s** | **6.4 s** |


## [0.6.0] - 2026-11-20

### Added
- **audiocpp adapter** (`adapters/secondary/audiocpp_cli.py`): implements
  `VoiceDesigner` and `SpeechSynthesizer` over `audiocpp_cli`, so the system
  speaks Ming-3.0 GGUF with no Python model stack, no torch and no venv.
  - `vdes` for voice design, one process per candidate.
  - `clon` for every line, with `template_name=freeform` composing emotion and
    pace from the domain's axes into one short Spanish instruction.
  - Language and instruction composition are pure functions with tests.
- Adapter selection: `VOICEFORGE_ADAPTER=audiocpp|qwen`; device backend:
  `VOICEFORGE_DEVICE=cpu|cuda|vulkan`. The Qwen host remains as the other
  adapter, per the hexagonal contract.
- `AudiocppControl`: the lifecycle reports `cli` instead of faking a warm host,
  because in this mode the model loads per call.

### Verified end to end (CPU, Q8_0)
- `voice-forge design "…" --slug narradora-ming --candidates 1` → 9.7 s,
  registered at 44.1 kHz with the full recipe.
- `voice-forge render examples/dialogo.yaml` → 11.5 s of audio for 2 lines in
  40.2 s wall time (RTF ≈ 3.5, two model loads included).

## [0.5.0] - 2026-11-20

### Added
- **Reference-clip integrity.** `voice.json` now records the SHA-256 of
  `ref.wav`, and `voice-forge verify` reports every voice whose clip no longer
  matches what was registered (exit code 1 on mismatch). A voice registered
  before this change reports `unverifiable`, never a false `ok`.
- `voice-forge add` accepts `--instruct`, `--seed`, `--recipe key=value` and
  `--origin designed|imported`, so a generated voice keeps its provenance.
- `add` reads the real sample rate from the file instead of assuming 24 kHz
  (Ming emits 44.1 kHz).

### Changed
- Documented the rule behind all of this: the prompt is a recipe, the clip is
  the voice. Re-running a prompt does not reproduce a voice; cloning its
  reference does.

## [0.4.0] - 2026-11-20

### Added
- The runtime build now strips binaries: `dist/bin` went from **2.2 GB to
  93 MB** without changing behaviour (`audiocpp_cli --version` still reports
  commit `a282e4e`).

### Verified (first end-to-end run, CPU backend)
- `runtime build` compiled audio.cpp `a282e4e` and produced
  `audiocpp_cli` + `audiocpp_server`.
- First Spanish synthesis: "La casa llevaba veinte años vacía…" → 3.9 s of
  44.1 kHz mono, mean −20.4 dB, peak −4.5 dB in ~12 s of session time on CPU
  (RTF ≈ 3.1).
- `template_name=emotion` works and changes the take: `中性` (neutral) vs
  `恐惧` (fear) on the same sentence produced different duration, hashes and
  peak level (−1.4 dB vs −4.8 dB).
- Exact control vocabulary (must be passed verbatim, in Chinese):
  `emotion` = `高兴` `悲伤` `愤怒` `恐惧` `厌恶` `惊讶` `中性`;
  `speed` = `慢速` `中速` `快速`; `pitch` and `volume` = `低` `中` `高`.
  This maps 1:1 onto our `EmotionAxis`, with `MELANCHOLIC → 悲伤`.

## [0.3.1] - 2026-11-20

### Fixed
- Hardware detection reported `cuda` when only `nvcc` was installed. It now
  requires a real toolkit: `nvcc` **and** `libcufft` on disk. On this machine
  that changed the verdict from `cuda` to `cpu`, which is the truth — the first
  build died at CMake's `CUDA::cufft` link target.
- Vulkan is only reported as available when the build can actually use it:
  runtime library **and** `vulkan/vulkan.h` **and** `glslc`/`glslangValidator`.
- CUDA builds now pass `CUDAToolkit_ROOT` and `CMAKE_CUDA_COMPILER` when a
  toolkit root is found, as the runtime's docs require (a distro CUDA earlier
  in `PATH` otherwise wins and links the wrong runtime).

## [0.3.0] - 2026-11-20

### Added
- `voice-forge runtime` — hardware detection and reproducible build of the
  model runtime into `dist/`. `auto` picks CUDA when an NVIDIA GPU *and* a CUDA
  toolkit are present, Vulkan when only Vulkan is available, CPU otherwise.
- `dist/BUILD.json` records backend, reason, detected hardware, cmake flags and
  the resolved git SHA; a matching manifest makes `build` a no-op.
- `GET /api/runtime` and `GET /api/runtime/plan`.
- Tests for the detection matrix, flag mapping, idempotency and failure
  reporting — all without a GPU or a compiler.

## [0.2.0] - 2026-11-20

### Added
- **Admission control.** One host instance only: `up` refuses when a host is
  alive, and the host holds an OS `flock` so two racing CLIs cannot both win.
- **Serial work queue.** Every model job goes through a FIFO with one worker;
  extra requests wait in order instead of contending for the GPU.
- `voice-forge queue` and `GET /api/queue` expose depth and recent jobs; the
  web UI shows the queue state in the header.
- `down --force` to discard work in flight; without it, `down` refuses (409).

### Changed
- Project policy: **Apache-2.0 / MIT only**. IndexTTS-2.5 is excluded by
  license and removed from the roadmap as a target.
- Design and render now return a job id (API) and run through the queue.

## [0.1.0] - 2026-11-20

### Added
- Hexagonal core with five ports (catalog, designer, synthesizer, assembler,
  engine control) and no model dependency in `domain/` or `application/`.
- Voice catalog on disk: one directory per voice with `voice.json` (recipe),
  `ref.wav` (immutable reference) and `GUIDE.md` (human guide).
- Design-then-clone flow: a generated voice is registered through the same
  path as an imported clip, so every later line clones from `ref.wav`.
- Dialogue rendering with per-line emotion (eight graded axes), intensity,
  speed and trailing pause, plus optional loudness mastering to -14 LUFS.
- CLI: `up`, `warm`, `down`, `status`, `design`, `add`, `voices`, `show`,
  `remove`, `render`, `serve`.
- REST API with OpenAPI docs and a single-file web UI (no build step).
- Model host (`engines/qwen_host.py`) over plain JSON/HTTP, stdlib only, so a
  rebuilt model venv cannot break it.
- Tests: domain rules, catalog, dialogue orchestration and the HTTP contract,
  all with fakes — no GPU required.

### Known limitations
- The Qwen3-TTS **Base** speech backend clones but ignores emotion
  instructions; `/health` reports `emotion: unsupported-by-speech-backend`.
  Tracked as roadmap phase P2.
- Single-engine host: one model loaded at a time (8 GB VRAM budget).
