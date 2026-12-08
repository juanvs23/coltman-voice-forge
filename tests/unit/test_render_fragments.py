"""render --fragments: one wav per line and a manifest, nothing joined.

The silence between lines is the montage's decision, so the render keeps each
line as its own file and says how long each one really is.
"""

from __future__ import annotations

import json

import pytest

from voiceforge.domain.models import Dialogue, Line, VoiceBrief


@pytest.fixture
def three_lines(catalog_service) -> Dialogue:
    catalog_service.design(VoiceBrief(description="narrador"), slug="narrador", name="Narrador")
    return Dialogue(
        title="t",
        lines=(
            Line(voice="narrador", text="Una frase.", pause_after_ms=900),
            Line(voice="narrador", text="Otra frase.", pause_after_ms=1500),
            Line(voice="narrador", text="La última."),
        ),
    )


def test_each_line_becomes_its_own_file_and_nothing_is_assembled(
    dialogue_service, assembler, three_lines, tmp_path
) -> None:
    result = dialogue_service.render_fragments(three_lines, tmp_path / "frags")
    assert [f.file for f in result.fragments] == ["line-0000.wav", "line-0001.wav", "line-0002.wav"]
    assert all((tmp_path / "frags" / f.file).exists() for f in result.fragments)
    assert assembler.calls == []


def test_the_manifest_carries_the_text_the_pause_and_the_file(
    dialogue_service, three_lines, tmp_path
) -> None:
    result = dialogue_service.render_fragments(three_lines, tmp_path / "frags")
    data = json.loads(result.manifest.read_text(encoding="utf-8"))
    assert data["title"] == "t"
    assert [f["pause_after_ms"] for f in data["fragments"]] == [900, 1500, 350]
    assert [f["text"] for f in data["fragments"]][0] == "Una frase."
    assert all(f["voice"] == "narrador" for f in data["fragments"])


def test_the_one_file_render_is_unchanged_by_the_shared_loop(
    dialogue_service, assembler, three_lines, tmp_path
) -> None:
    dialogue_service.render(three_lines, tmp_path / "o.wav")
    segments = assembler.calls[0][0]
    assert [pause for _, pause in segments] == [900, 1500, 350]
