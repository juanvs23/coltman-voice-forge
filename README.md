# voice-forge

Local-first voice factory. Design a voice from a text prompt, clone it from
any reference clip, and narrate scripts with graded emotional direction —
all on your own GPU, with a CLI, an HTTP API and an operator console.

The core is hexagonal: the domain does not know which model speaks. Swapping
Ming-3.0-TTS for ZONOS3 or anything else is an adapter change, not a rewrite.

Two rules are enforced by the code, not by convention: **one instance only**
(a second `up` fails, the host holds an OS lock) and **one job at a time**
(every model call goes through a FIFO; extra requests wait in order).

The code is **Apache-2.0** and the default runtime models are **MIT**. One documented
exception: IndexTTS-2.5 (bilibili licence) is adopted for narration, HTTP host
wired — see [Which model does it use?](#which-model-does-it-use) and
[`docs/models-tested.md`](docs/models-tested.md) for the full record.

## Why this exists

The workflow that actually produces good narration is:

1. **Design** the voice once from a description (`Ming-3.0-TTS` VoiceDesign
   over `audio.cpp`).
2. **Register** the resulting clip as a catalog voice — the same path an
   imported/third-party clip takes.
3. **Narrate** any number of lines with emotional direction, reusing the same
   reference for every sentence.

A voice is created once and used a thousand times. The catalog stores the
*recipe* (prompt, seed, model) next to the clip, so a voice is reproducible.

## Quick start

```bash
uv sync --extra dev

uv run voice-forge up          # start the model host
uv run voice-forge warm        # load weights + canary synthesis

# One shot: design and register in a single call.
uv run voice-forge design "hombre de 60, voz grave y rasposa, susurrante, español neutro" \
    --slug narrador-terror --candidates 4

# Or audition first: listen to the candidates, then register the one you pick.
uv run voice-forge audition "narrador grave y pausado" --candidates 4
#   token: 4b91daa3596b
#     0  /…/out/candidates/4b91daa3596b-0.wav  44100 Hz  instruct=narrador grave y pausado
#     ...
uv run voice-forge register-candidate 4b91daa3596b --pick 1 --slug narrador-pausado

uv run voice-forge voices
uv run voice-forge queue        # what is running and what is waiting

# Modify a voice: shift it, or borrow another voice's timbre.
uv run voice-forge derive narrador-terror --pitch -2 --slug narrador-mas-grave
uv run voice-forge derive alex --timbre narrador-terror --slug alex-hibrido

uv run voice-forge render examples/dialogo.yaml --out out/demo.wav
uv run voice-forge render examples/guion-3-capitulos.yaml --out out/narracion.wav --chapter
#   01  out/narracion-01.wav  6.0s  -14.9 LUFS  2 lines  la casa vacía
#   02  out/narracion-02.wav  5.0s  -13.8 LUFS  2 lines  la luz del pasillo
#   ...
# Mix your own acted performance with synthesised lines in one script.
uv run voice-forge render examples/guion-mixto.yaml --out out/mixto.wav
uv run voice-forge down
```

`--chapter` splits the script on `## chapter: name` lines and writes
`out/narracion-01.wav`, `-02.wav`… Each chapter is mastered at `--lufs`
(default −14) on its own and **measured** afterwards, so the report shows what
the file actually is. Without the flag the script is still one file.

**Pace.** The model speaks at about 190 words per minute whatever it is asked, and
`speed` (a sentence in its prompt) barely moves it. `tempo` is the control that
works: the rendered line is time-stretched afterwards, pitch kept. `--tempo 0.72`
on `render` slows every line (about 190 to 140 words per minute), and a line can
carry its own `tempo: 0.8`. The silences you wrote (`pause_after_ms`) are never
stretched. Range 0.5 to 1.5, default 1.0 (nothing is stretched). It needs ffmpeg,
with `rubberband` when it has it.

The model also answers to **punctuation**: each comma or full stop in the text is a
pause of roughly 0.2 to 0.4 s, so punctuating at every breath group slows and
shapes the read; a text with no punctuation runs about 10% faster, and a new line
adds no pause.

**Authored silences inside a line.** `[pause]` markers in a line's `text` place an
exact silence where you write it: `[pause]` alone is 350 ms, `[pause 500]` and
`[pause 500ms]` are 500 ms, `[pause 0.5s]` is half a second (clamped at 10 000 ms;
adjacent markers sum; a leading marker silences before the first word; any other
`[...]` text is spoken as written). Each stretch between markers is synthesised —
and stretched, when a `tempo` applies — on its own, so an authored silence keeps
its exact length whatever the tempo; and it stacks **on top of** the engine's own
punctuation pause inside a stretch. A trailing marker adds to the line's
`pause_after_ms`. There is no whole-line duration target to combine with markers:
the synthesizer port cannot mean one, and invented semantics would stretch the
silences you authored.

```yaml
  - voice: narrador-terror
    text: "La puerta se abrió sola [pause 500ms] y nadie respiraba."
```

A line carries `text:` to be synthesised, or `source:` to be **acted**: the
recording is converted to the line's voice and keeps its own performance
(`emotion`/`speed` are ignored there). One script can mix both:

```yaml
lines:
  - voice: narrador-terror
    text: "La puerta se abrió sola."
    emotion: { afraid: 0.6 }
  - voice: narrador-terror
    source: ../catalog/alex/ref.wav   # converted, timing preserved
```

A relative `source` resolves against the script's folder; a script sent as text
through the API resolves it against the server's working directory.

`design` is the fast path when the description is already trusted; `audition` +
`register-candidate` is the path when the take matters — the candidates stay in
`out/candidates/` until you register one, and only one audition is live at a
time (a new one replaces the files of the previous one).

Console and OpenAPI: `uv run voice-forge serve` → http://127.0.0.1:8720/ui
(API docs at http://127.0.0.1:8720/docs; `GET /` redirects to the console).
The console opens on the essentials — voice cards, an emotion preset, a render
button — and keeps per-axis control, derive and remove one click away. Narrate
is a line builder by default: add rows, pick a voice and write the text; the raw
YAML editor stays under *Advanced* for chapters and acted lines.

## Use it from another agent (MCP)

`voice-forge mcp` serves the catalog as **MCP tools** over stdio, so an agent in
another project can list voices, audition them, render scripts and create voices
without the CLI. It is a client of the running API, so all model work still goes
through the one serial queue — **start `serve` first**.

```json
{
  "mcpServers": {
    "voice-forge": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/path/to/voice-forge",
        "voice-forge",
        "mcp"
      ]
    }
  }
}
```

Twelve tools (`list_voices`, `preview_voice`, `render_dialogue`,
`design_candidates`, `register_candidate`, `clone_voice`, `derive_voice`,
`engine_status`, …) and deliberately no `remove_voice`. Setup for OpenCode, the
full tool table and the limits: [`docs/mcp.md`](docs/mcp.md).

## Which model does it use?

Two GGUF models, both **MIT**, run by one compiled runtime. No cloud, no torch.

| Job | Model | Licence | Size | Output |
|---|---|---|---|---|
| Design a voice from a prompt, clone a clip, narrate | **Ming-3.0-TTS-0.5B** (Q8_0) | MIT | 1.7 GB | 44.1 kHz mono · zh, en, ja, ko, de, fr, **es** |
| Move a voice's timbre (`derive --timbre`) | **tone-color-vc-f16** (OpenVoiceV2) | MIT | 63 MB | 22.05 kHz mono |

Both run on **audio.cpp**, a C++ GGUF runtime built from a pinned revision into
`dist/` by `uv run voice-forge runtime build` — CUDA when the machine has the
toolkit, otherwise Vulkan or CPU. `dist/BUILD.json` records the revision, the
backend and the flags; nothing is built by hand.

Download the weights to the paths the defaults expect:

```bash
mkdir -p models/ming3 models/tone-color-vc

curl -L -o models/ming3/ming-3.0-tts-0.5b-q8_0.gguf \
  https://huggingface.co/audio-cpp/Ming-3.0-TTS-0.5B-GGUF/resolve/main/ming-3.0-tts-0.5b-q8_0.gguf

curl -L -o models/tone-color-vc/tone-color-vc-f16.gguf \
  https://huggingface.co/audio-cpp/audio.cpp-gguf/resolve/main/Tone-Color-VC-GGUF/tone-color-vc-f16.gguf
```

**Narration engine.** Voices are still *designed* by Ming, but the narration can be
performed by **Chatterbox** (MIT, 24 kHz native, clones the catalog voice's reference):

```bash
curl -L -o models/Chatterbox-GGUF/chatterbox-q8_0.gguf \
  https://huggingface.co/audio-cpp/audio.cpp-gguf/resolve/main/Chatterbox-GGUF/chatterbox-q8_0.gguf
```

`VOICEFORGE_SPEECH_ENGINE` is `auto` (Chatterbox when that file exists, Ming otherwise),
`chatterbox`, `ming` or `indextts` (the IndexTTS-2.5 HTTP host; `index-tts` alias).
`VOICEFORGE_ADAPTER=indextts` selects the same host. IndexTTS output is 22,050 Hz,
clones the catalog reference and takes the numeric emotion dial (`emo_vector`/
`emo_alpha`, `speed` -> `duration_factor`); it is speech only — voice design stays
Ming, and the host answers 405 to `/design`. It needs the local
`engines/index-tts/venv` + upstream clone and `models/IndexTTS-2.5/` weights
(`VOICEFORGE_INDEXTTS_PYTHON`/`_SCRIPT`/`_MODEL` override). Chatterbox has one expressive control, so the eight emotion axes
are folded into its `exaggeration`; a free-text hint and `speed` are ignored. It misreads
digits: hand it numbers as words. A longer, clean reference clones better (a 118 s one gave
a pitch spread of 1.8 semitones between lines, a 3 s derived one 7.2).

**Which engines could speak here?** `uv run voice-forge doctor` prints, read-only, per
engine in [`engines.yaml`](engines.yaml): whether it is available/wired/planned (an HTTP
host row turns on its host script, never on weights alone), why, the
install hint, the host VRAM against each engine's advisory floor, and who would narrate
under the current settings. It starts no host and loads no model.

**Check that a line was said in full.** An engine can drop words without failing.
`voice-forge verify-lines <manifest.json>` transcribes each fragment of a `render
--fragments` with whisper.cpp and reports the share of the text heard (exit code 3 if a line
falls below `--min`, default 0.85, or loses the end, `--min-tail`). It needs
`VOICEFORGE_WHISPER_BIN` and `VOICEFORGE_WHISPER_MODEL`.

Override any of it with `VOICEFORGE_MODEL`, `VOICEFORGE_CHATTERBOX_MODEL`,
`VOICEFORGE_TIMBRE_MODEL`, `VOICEFORGE_RUNTIME_BIN`, `VOICEFORGE_SERVER_BIN` and
`VOICEFORGE_INDEXTTS_MODEL`/`VOICEFORGE_INDEXTTS_PYTHON`/`VOICEFORGE_INDEXTTS_SCRIPT`.

Every `voice.json` records the model, the task and the recipe (seed, instruct)
that produced the reference clip, so a voice's provenance never depends on
memory.

**Why these and not others.** The operator's two-engine decision — Ming creates
voices, **IndexTTS-2.5 narrates** — supersedes the earlier Apache/MIT-only admission
rule for that one model: its bilibili licence is free below 100M MAU / RMB 1B revenue
(thresholds inapplicable at operator scale, LICENSE retained with the weights in
`models/IndexTTS-2.5/`). Its HTTP host is wired
([`docs/index-tts-host.md`](docs/index-tts-host.md); adapter
`index_tts_http.py`, smoke in `tests/e2e/index-tts-smoke/`), selected with
`VOICEFORGE_ADAPTER=indextts` or `VOICEFORGE_SPEECH_ENGINE=indextts`;
`voice-forge doctor` reports it `available`. Chatterbox remains the `auto`
default narrator until selection flips. `seed_vc` (GPL-3.0) and `vevo2` (CC-BY-NC-ND) remain
excluded. The optional `qwen` adapter speaks to Qwen3-TTS through a Python host — the
precedent the IndexTTS host follows — but it needs torch and is not the default.
The honest per-model record (including Ming narration rejected by ear, CosyVoice3 and
the deleted Zonos3/F5) is [`docs/models-tested.md`](docs/models-tested.md).

## Requirements

- Python ≥ 3.12 (`uv` recommended).
- `ffmpeg` in `PATH`.
- The compiled runtime in `dist/bin` (`audiocpp_cli` / `audiocpp_server`), built
  with `uv run voice-forge runtime build`. The built binaries report their
  backends (`cpu`, `cuda` or `vulkan`), and the manifest keeps the record.
- The weights: see [Which model does it use?](#which-model-does-it-use).
- For `derive --timbre` you also need `tone-color-vc-f16.gguf`; pitch-only
  `derive` does not.
- Only for the alternative `qwen` adapter (`VOICEFORGE_ADAPTER=qwen`): the
  `qwen-tts` virtualenv with torch and `qwen_tts`. Point elsewhere with
  `VOICEFORGE_ENGINE_PYTHON`.
- Only for `indextts`: `engines/index-tts/venv` (torch 2.8.0+cu128) plus the upstream
  clone in `engines/index-tts/index-tts/` and weights in `models/IndexTTS-2.5/`
  (all gitignored, provisioned locally; see `docs/index-tts-host.md`).

The core environment has **no torch**. That is deliberate: a 200 MB install
must not become a 9 GB one.

## Project layout

```
src/voiceforge/
├── domain/          entities and rules (pure Python)
├── application/     ports + use cases
├── adapters/
│   ├── primary/     CLI, HTTP API, Gradio console (webui/)
│   └── secondary/   catalog on disk, engine HTTP client, ffmpeg assembler
├── config.py        settings from environment
└── container.py     wiring
engines/qwen_host.py model host (optional qwen adapter)
engines/index_tts_host.py model host (indextts adapter, speech only)
```

Docs: [`docs/context.md`](docs/context.md) ·
[`docs/architecture.md`](docs/architecture.md) ·
[`docs/roadmap.md`](docs/roadmap.md)

## License

The code is **Apache-2.0** (see [`LICENSE`](LICENSE)). The models keep their own
licenses — Ming-3.0 and tone-color-vc are MIT; IndexTTS-2.5 (adopted for narration,
host wired) is under the bilibili Model Use License, whose text is retained at
`models/IndexTTS-2.5/LICENSE` with the weights (see
[`docs/models-tested.md`](docs/models-tested.md)) — and the catalog records which
model produced each voice, so provenance is never lost. Your voices are yours:
the catalog is operator data, never part of this repository.
