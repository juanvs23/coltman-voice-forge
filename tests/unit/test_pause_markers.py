"""``[pause]`` intra-line markers: pure span parsing and per-span stitching.

Behaviour spec (clean-room, from the feature doc): bare ``[pause]`` is
350 ms; a bare number is milliseconds; ``ms``/``s`` units are honoured;
values clamp at 10 000 ms; adjacent markers sum; a leading marker yields an
empty first span; unknown brackets pass through as text. The service
synthesises span by span, stretches each span before stitching, never
stretches an authored silence, and stacks a trailing marker onto the line's
``pause_after_ms``.
"""

from __future__ import annotations

import wave
from pathlib import Path

import pytest

from voiceforge.application.dialogue_service import (
    DialogueService,
    _wav_duration,
    _write_silence,
)
from voiceforge.domain.models import Dialogue, Line, VoiceBrief
from voiceforge.domain.script import PauseSpan, has_pause_marker, parse_pause_spans


class FakeStretcher:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, Path, float]] = []

    def stretch(self, source, out_path, tempo) -> float:
        self.calls.append((Path(source), Path(out_path), tempo))
        Path(out_path).write_bytes(b"RIFF-fake-stretched")
        return 1.0 / tempo


@pytest.fixture
def stretcher() -> FakeStretcher:
    return FakeStretcher()


@pytest.fixture
def stretching_service(repository, synthesizer, assembler, tmp_path, stretcher) -> DialogueService:
    return DialogueService(repository, synthesizer, assembler, tmp_path / "work", stretcher=stretcher)


@pytest.fixture
def narrador(catalog_service) -> None:
    catalog_service.design(VoiceBrief(description="narrador"), slug="narrador", name="Narrador")


def dialogue_with(text: str, **kwargs) -> Dialogue:
    return Dialogue(title="t", lines=(Line(voice="narrador", text=text, **kwargs),))


# ── parser ────────────────────────────────────────────────────────────────


def test_no_marker_is_one_span_with_no_pause() -> None:
    assert parse_pause_spans("La casa estaba vacía.") == (
        PauseSpan("La casa estaba vacía.", 0),
    )
    assert not has_pause_marker("La casa estaba vacía.")


def test_bare_marker_is_350_ms() -> None:
    assert parse_pause_spans("Antes [pause] después") == (
        PauseSpan("Antes", 350),
        PauseSpan("después", 0),
    )


def test_units_and_bare_numbers_are_milliseconds_or_seconds() -> None:
    assert parse_pause_spans("a [pause 500] b")[0].pause_after_ms == 500
    assert parse_pause_spans("a [pause 500ms] b")[0].pause_after_ms == 500
    assert parse_pause_spans("a [pause 0.5s] b")[0].pause_after_ms == 500
    assert parse_pause_spans("a [pause 2s] b")[0].pause_after_ms == 2_000
    assert parse_pause_spans("a [PAUSE 250 MS] b")[0].pause_after_ms == 250


def test_values_clamp_at_10000_ms() -> None:
    assert parse_pause_spans("a [pause 99999ms] b")[0].pause_after_ms == 10_000
    assert parse_pause_spans("a [pause 99s] b")[0].pause_after_ms == 10_000


def test_adjacent_markers_sum() -> None:
    assert parse_pause_spans("a[pause][pause 100ms]b") == (
        PauseSpan("a", 450),
        PauseSpan("b", 0),
    )
    assert parse_pause_spans("a [pause] [pause 50ms] b")[0].pause_after_ms == 400


def test_a_leading_marker_yields_an_empty_first_span() -> None:
    assert parse_pause_spans("[pause 200ms]Hola.") == (
        PauseSpan("", 200),
        PauseSpan("Hola.", 0),
    )


def test_a_trailing_marker_attaches_to_the_last_text() -> None:
    assert parse_pause_spans("Hola [pause 300ms]") == (PauseSpan("Hola", 300),)


def test_unknown_brackets_pass_through_as_text() -> None:
    text = "dijo [susurro] y siguió [pause soon] así"
    assert parse_pause_spans(text) == (PauseSpan(text, 0),)
    assert not has_pause_marker(text)


def test_several_markers_split_several_times() -> None:
    assert parse_pause_spans("uno [pause 100ms] dos [pause] tres") == (
        PauseSpan("uno", 100),
        PauseSpan("dos", 350),
        PauseSpan("tres", 0),
    )


# ── service stitching ─────────────────────────────────────────────────────


def test_each_span_is_synthesised_and_stitched_with_its_pause(
    dialogue_service, synthesizer, assembler, narrador, tmp_path
) -> None:
    dialogue_service.render(
        dialogue_with("Antes. [pause 500ms] Después.", pause_after_ms=250),
        tmp_path / "o.wav",
    )

    assert [call[0] for call in synthesizer.calls] == ["Antes.", "Después."]
    stitched, _, lufs = assembler.calls[0]
    assert lufs is None, "a line is stitched unmastered; the whole file is mastered once"
    assert [pause for _, pause in stitched] == [500, 0]
    final, _, _ = assembler.calls[1]
    assert [pause for _, pause in final] == [250]


def test_a_leading_marker_becomes_a_silent_first_segment(
    dialogue_service, synthesizer, assembler, narrador, tmp_path
) -> None:
    dialogue_service.render(dialogue_with("[pause 200ms]Hola."), tmp_path / "o.wav")

    assert [call[0] for call in synthesizer.calls] == ["Hola."]
    stitched, _, _ = assembler.calls[0]
    assert [pause for _, pause in stitched] == [0, 0]
    # The span wav lived in the render's temp dir (deleted by now); its shape
    # is the assertion, and _write_silence itself is checked below.
    assert stitched[0][0].name.endswith("span-00.wav")


def test_the_silent_segment_is_exactly_the_authored_pause(tmp_path) -> None:
    target = tmp_path / "silence.wav"
    _write_silence(target, 200)
    assert _wav_duration(target) == pytest.approx(0.2, abs=0.01)
    with wave.open(str(target), "rb") as handle:
        assert handle.readframes(1) == b"\x00\x00"


def test_a_trailing_marker_stacks_on_the_lines_pause(
    dialogue_service, assembler, narrador, tmp_path
) -> None:
    dialogue_service.render(
        dialogue_with("Hola [pause 300ms]", pause_after_ms=400), tmp_path / "o.wav"
    )
    assert [pause for _, pause in assembler.calls[0][0]] == [0], "not baked into the line"
    assert [pause for _, pause in assembler.calls[1][0]] == [700]


def test_tempo_stretches_each_span_before_stitch_and_never_the_silence(
    stretching_service, stretcher, assembler, narrador, tmp_path
) -> None:
    stretching_service.render(
        dialogue_with("Antes. [pause 500ms] Después."), tmp_path / "o.wav", tempo=0.8
    )

    assert [call[2] for call in stretcher.calls] == [0.8, 0.8]
    stitched, _, _ = assembler.calls[0]
    assert all(path.name.endswith(".tempo.wav") for path, _ in stitched)
    assert [pause for _, pause in stitched] == [500, 0], "the authored silence keeps its length"


def test_an_unmarked_line_never_touches_the_stitcher(
    dialogue_service, synthesizer, assembler, narrador, tmp_path
) -> None:
    dialogue_service.render(dialogue_with("Sin marcas."), tmp_path / "o.wav")

    assert [call[0] for call in synthesizer.calls] == ["Sin marcas."]
    assert len(assembler.calls) == 1


def test_a_marked_line_is_one_fragment_with_the_silence_inside(
    dialogue_service, assembler, narrador, tmp_path
) -> None:
    result = dialogue_service.render_fragments(
        dialogue_with("Antes. [pause 500ms] Después."), tmp_path / "frags"
    )

    assert len(result.fragments) == 1
    assert result.fragments[0].file == "line-0000.wav"
    assert (tmp_path / "frags" / "line-0000.wav").exists()
    assert [pause for _, pause in assembler.calls[0][0]] == [500, 0]
