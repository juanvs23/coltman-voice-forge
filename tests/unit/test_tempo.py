"""tempo: the one control that really changes the speaking rate.

The model's ``speed`` is a sentence in the prompt it barely follows (measured:
0.85 changed nothing, 1.15 was slower), so the rate is changed afterwards by
time-stretching the finished line, keeping its pitch.
"""

from __future__ import annotations

import math
import shutil
import struct
import wave
from pathlib import Path

import pytest

from voiceforge.adapters.secondary.ffmpeg_stretcher import FfmpegTimeStretcher
from voiceforge.application.dialogue_service import DialogueService
from voiceforge.domain.errors import ValidationError
from voiceforge.domain.models import Dialogue, Line, VoiceBrief
from voiceforge.domain.script import parse_dialogue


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
def two_lines(catalog_service) -> Dialogue:
    catalog_service.design(VoiceBrief(description="narrador"), slug="narrador", name="Narrador")
    return Dialogue(
        title="t",
        lines=(
            Line(voice="narrador", text="Una frase."),
            Line(voice="narrador", text="Otra frase.", tempo=0.7),
        ),
    )


def test_a_tempo_outside_the_range_is_refused() -> None:
    for bad in (0.4, 1.6):
        with pytest.raises(ValidationError):
            Line(voice="v", text="hola", tempo=bad)
    assert Line(voice="v", text="hola").tempo is None
    assert Line(voice="v", text="hola", tempo=0.8).tempo == 0.8


def test_the_script_reads_a_per_line_tempo() -> None:
    dialogue = parse_dialogue({"lines": [{"voice": "v", "text": "a", "tempo": 0.75}, {"voice": "v", "text": "b"}]})
    assert [line.tempo for line in dialogue.lines] == [0.75, None]


def test_the_default_tempo_reaches_lines_that_set_none_and_a_line_tempo_wins(
    stretching_service, stretcher, assembler, two_lines, tmp_path
) -> None:
    stretching_service.render(two_lines, tmp_path / "o.wav", tempo=0.8)
    assert [call[2] for call in stretcher.calls] == [0.8, 0.7]
    segments = assembler.calls[0][0]
    assert all(path.name.endswith(".tempo.wav") for path, _ in segments)


def test_without_a_tempo_nothing_is_stretched_and_no_stretcher_is_needed(
    dialogue_service, stretching_service, stretcher, assembler, catalog_service, tmp_path
) -> None:
    catalog_service.design(VoiceBrief(description="narrador"), slug="narrador", name="Narrador")
    plain = Dialogue(title="t", lines=(Line(voice="narrador", text="Una frase."),))
    dialogue_service.render(plain, tmp_path / "a.wav")  # the fixture service has no stretcher
    stretching_service.render(plain, tmp_path / "b.wav")
    assert stretcher.calls == []
    assert not any(path.name.endswith(".tempo.wav") for path, _ in assembler.calls[-1][0])


def test_a_tempo_with_no_stretcher_fails_before_the_gpu_is_touched(
    dialogue_service, synthesizer, two_lines, tmp_path
) -> None:
    with pytest.raises(ValidationError, match="no time-stretcher"):
        dialogue_service.render(two_lines, tmp_path / "x.wav")
    assert synthesizer.calls == []


def test_a_default_tempo_out_of_range_is_refused(stretching_service, synthesizer, two_lines, tmp_path) -> None:
    with pytest.raises(ValidationError):
        stretching_service.render(two_lines, tmp_path / "x.wav", tempo=2.0)
    assert synthesizer.calls == []


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_the_ffmpeg_adapter_slows_a_real_wav_and_keeps_its_pitch(tmp_path) -> None:
    rate, seconds, freq = 22_050, 2.0, 440.0
    source = tmp_path / "tone.wav"
    with wave.open(str(source), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(
            struct.pack("<h", int(12_000 * math.sin(2 * math.pi * freq * n / rate)))
            for n in range(int(rate * seconds))
        ))
    out = tmp_path / "slow.wav"
    duration = FfmpegTimeStretcher().stretch(source, out, 0.5)

    assert duration == pytest.approx(seconds / 0.5, rel=0.06)
    with wave.open(str(out), "rb") as handle:
        assert handle.getframerate() == rate
        frames = handle.readframes(handle.getnframes())
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    crossings = sum(1 for a, b in zip(samples, samples[1:]) if a < 0 <= b)
    measured = crossings / (len(samples) / rate)
    assert measured == pytest.approx(freq, rel=0.05), "the pitch must not move"
