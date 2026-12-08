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


# ── trim and join ───────────────────────────────────────────────────────
import math
import shutil
import struct
import wave
from pathlib import Path

from voiceforge.adapters.secondary.ffmpeg_trimmer import FfmpegSilenceTrimmer
from voiceforge.application.dialogue_service import DialogueService
from voiceforge.domain.errors import ValidationError


class FakeTrimmer:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def trim(self, source, out_path, threshold_db):
        self.calls.append(threshold_db)
        Path(out_path).write_bytes(b"RIFF-fake-trimmed")
        return 0.5, 410


def test_trimming_records_what_it_removed_and_asks_the_trimmer(
    repository, synthesizer, assembler, three_lines, tmp_path
) -> None:
    trimmer = FakeTrimmer()
    service = DialogueService(repository, synthesizer, assembler, tmp_path / "work", trimmer=trimmer)
    result = service.render_fragments(three_lines, tmp_path / "frags", trim_db=-45.0)
    assert trimmer.calls == [-45.0, -45.0, -45.0]
    assert [f.trimmed_ms for f in result.fragments] == [410, 410, 410]
    data = json.loads(result.manifest.read_text(encoding="utf-8"))
    assert data["fragments"][0]["trimmed_ms"] == 410


def test_trimming_without_a_trimmer_fails_before_the_gpu_is_touched(
    dialogue_service, synthesizer, three_lines, tmp_path
) -> None:
    with pytest.raises(ValidationError, match="no trimmer"):
        dialogue_service.render_fragments(three_lines, tmp_path / "f", trim_db=-50.0)
    assert synthesizer.calls == []


def test_join_uses_the_scripts_pauses_or_the_one_the_montage_chose(
    dialogue_service, assembler, three_lines, tmp_path
) -> None:
    frags = dialogue_service.render_fragments(three_lines, tmp_path / "frags")
    dialogue_service.join_fragments(frags.manifest, tmp_path / "a.wav")
    assert [pause for _, pause in assembler.calls[-1][0]] == [900, 1500, 350]
    dialogue_service.join_fragments(frags.manifest, tmp_path / "b.wav", gap_ms=1200)
    assert [pause for _, pause in assembler.calls[-1][0]] == [1200, 1200, 1200]


def test_join_refuses_a_missing_fragment_and_a_bad_manifest(
    dialogue_service, three_lines, tmp_path
) -> None:
    frags = dialogue_service.render_fragments(three_lines, tmp_path / "frags")
    (tmp_path / "frags" / "line-0001.wav").unlink()
    with pytest.raises(ValidationError, match="missing"):
        dialogue_service.join_fragments(frags.manifest, tmp_path / "o.wav")
    (tmp_path / "bad.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValidationError, match="not a fragments manifest"):
        dialogue_service.join_fragments(tmp_path / "bad.json", tmp_path / "o.wav")
    with pytest.raises(ValidationError, match="gap_ms"):
        dialogue_service.join_fragments(frags.manifest, tmp_path / "o.wav", gap_ms=99999)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_the_ffmpeg_trimmer_cuts_real_silence_off_both_ends(tmp_path) -> None:
    rate = 22_050

    def tone(seconds: float) -> bytes:
        return b"".join(
            struct.pack("<h", int(12_000 * math.sin(2 * math.pi * 440 * n / rate)))
            for n in range(int(rate * seconds))
        )

    silence = lambda seconds: b"\x00\x00" * int(rate * seconds)  # noqa: E731
    source = tmp_path / "line.wav"
    with wave.open(str(source), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(silence(0.5) + tone(1.0) + silence(0.7))
    kept, removed_ms = FfmpegSilenceTrimmer().trim(source, tmp_path / "t.wav", -50.0)
    assert kept == pytest.approx(1.0 + 2 * 0.03, abs=0.06)
    assert removed_ms == pytest.approx((0.5 + 0.7 - 2 * 0.03) * 1000, abs=80)


def test_join_passes_the_output_rate_and_refuses_one_below_44k(
    dialogue_service, assembler, three_lines, tmp_path
) -> None:
    frags = dialogue_service.render_fragments(three_lines, tmp_path / "frags")
    dialogue_service.join_fragments(frags.manifest, tmp_path / "a.wav", out_rate=48_000)
    assert assembler.rates[-1] == 48_000
    with pytest.raises(ValidationError, match="44.1 kHz"):
        dialogue_service.join_fragments(frags.manifest, tmp_path / "b.wav", out_rate=22_050)
