# Models tested — status and why

The record of every speech model honestly tried, adopted, rejected or merely
researched for this stack, and the evidence behind each verdict. "Rejected by
ear" means the operator listened and said no; a measurement alone never
adopts or rejects a voice here.

**Licence rule, as amended 2026-12-14.** The code is Apache-2.0 and the
default runtime models are MIT. The earlier blanket rule — Apache/MIT only,
custom-licensed weights out of scope — is **superseded for one named
exception**: IndexTTS-2.5, adopted for narration, HTTP host wired
2026-12-14 ([`index-tts-host.md`](index-tts-host.md)), under the bilibili
Model Use License documented below. Every other custom licence (CC-BY-NC,
GPL, research-only) remains out of scope.

End state (operator decision): **two engines — Ming creates a voice,
IndexTTS-2.5 narrates it.** The IndexTTS host is wired; Chatterbox remains
the `auto` default narrator until the operator flips selection.

| Model | Status | Role here |
|---|---|---|
| Ming-3.0-TTS 0.5B (GGUF) | in use | voice creation (design); narration fallback |
| Chatterbox (GGUF) | current `auto` default narrator, to be superseded | narration until selection flips to indextts |
| IndexTTS-2.5 | adopted, **wired** (HTTP host + adapter, smoke 2026-12-14) | narration (the end state) |
| Qwen3-TTS | optional adapter, host precedent | alternative pair; not the default |
| CosyVoice3-GGUF | rejected locally, unwired | — |
| Zonos3 | rejected locally, deleted | — |
| F5-Spanish | rejected locally, deleted | — |
| VoxCPM2 · OmniVoice · MOSS-TTS-v1.5 · dots.tts | researched, not tested | — |

## Ming-3.0-TTS 0.5B GGUF — MIT — in use for voice creation

Designs voices (`vdes`) and clones; still the only voice-creation engine.
Narration through Ming was **rejected by ear** (metallic/boxy colour,
operator listening test 2026-12-08) and remains only the fallback when no
Chatterbox model is present (`VOICEFORGE_SPEECH_ENGINE=auto` else-branch).
Measured Q8 VRAM 1.9 GB. Kept for creation because its voice-design output
is what every catalog voice starts from.

## Chatterbox GGUF — MIT — current default narrator, to be superseded

Narrates through the resident audio.cpp server, cloning each catalog
reference; chosen by ear 2026-12-08 (clean with a long human reference).
Its pace is effectively fixed at **~192–198 words per minute** whatever it
is asked, and upstream development on it has **retired**, so it is a
caretaker, not the end state: superseded by IndexTTS-2.5
for narration now that its host is wired (selection still defaults to
Chatterbox under `auto`). One expressive control only — the eight axes fold into
`exaggeration`, a heuristic no ear has fully judged. It misreads digits
(numbers are spelled for it upstream of the socket).

## IndexTTS-2.5 — bilibili Model Use License — adopted for narration, host wired

The end-state narrator: the best measured Spanish cloning of the candidates
and the only one with a **numeric emotion dial** — the channel-studio
prototype measured the dial moving pitch (F0 median rose with `emo_alpha`
on the same line), i.e. a control that verifiably does something. Output
22,050 Hz mono; sampled peak ≈6.3 GiB for the engine on the 8 GB card
(fits alone, little headroom; upstream claims ~6 GB).

Licence exception, documented rather than waved away: the bilibili Model
Use License grants royalty-free use below its thresholds — a separate
licence is required only above **100 million monthly active users** or
**RMB 1 billion annual revenue** (Agreement §2.2), thresholds inapplicable
at operator scale — and requires retaining all copyright notices **and a
copy of the Agreement in every copy of the Model** (§3.4b). The LICENSE
text is retained at `models/IndexTTS-2.5/LICENSE`, alongside the weights it
covers, and must travel with any copy of them.

Status inside voice-forge: **wired** (2026-12-14). HTTP host
`engines/index_tts_host.py` + adapter `index_tts_http.py` (mapping in
`index_tts_mapping.py`); select with `VOICEFORGE_ADAPTER=indextts` or
`VOICEFORGE_SPEECH_ENGINE=indextts`. `voice-forge doctor` reports it
`available` from the host script — weights on disk never fake availability.
Real-line smoke (`tests/e2e/index-tts-smoke/`): one Spanish line through
`render --fragments` cloning `storyteller-grave` — 22050 Hz mono, 9.63 s,
non-silent (peak 21275, RMS 2981), faster-whisper coverage 92 % token-exact
(only miss: `aun` heard as `aún`), VRAM peak 6980 MiB used total.
Two measured limits travel with it: the QwenEmotion text path
(`emo_text`) is opt-in — with it loaded, inference OOM'd on the 8 GB card —
and low-VRAM mode segments lines over 40 chars at punctuation with 200 ms
joins. Not an ear verdict: the operator's listen is still the ear column.

## Qwen3-TTS — optional adapter, host precedent

The alternative adapter pair (`engines/qwen_host.py`): the worked example
of an HTTP model host, and the precedent the IndexTTS host follows. Not the
default path. Two recorded limits: its Base speech backend clones but
ignores emotion instructions (`/health` reports
`unsupported-by-speech-backend`), and its speed control is an `atempo`
post-process in the host — the **excluded mechanism** for pace here (the
operator heard stretchers as robotic; pace is set by `tempo` sparingly and
by spacing, never by atempo as a default).

## CosyVoice3-GGUF — rejected locally, unwired

Present on disk, no adapter wired, not recommended: measured behaviour was
a mel-resize "speed" change only and **L3 seed truncation** (long inputs
come back cut). `doctor` reports it `unwired` however present the file is.

## Zonos3 — rejected locally, deleted

Rain-like noise and clipped/dropped word endings, rejected by ear
(2026-12-08). Weights deleted; not a candidate for later re-testing.

## F5-Spanish — rejected locally, deleted

Weak Spanish and a speed dial that amounted to padding silence, under
**CC-BY-NC** terms. Rejected on quality and licence both; deleted.

## Still excluded by licence

`seed_vc` (GPL-3.0) and `vevo2` (CC-BY-NC-ND) stay out regardless of
quality. The bilibili exception above names IndexTTS-2.5 only.

## Researched, not tested

One honest line each — no local render, no ear verdict, no claim:

- **VoxCPM2** — Apache-2.0 per the roadmap's untried list; never rendered here.
- **OmniVoice** — CC-BY-NC; out of scope by licence unless that changes.
- **MOSS-TTS-v1.5** — researched only; licence and quality unverified locally.
- **dots.tts** — Apache-2.0 per the roadmap's untried list; never rendered here.
