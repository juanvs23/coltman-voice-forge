"""Real ffmpeg run: proves the audio side without touching a model.

Evidence lives in this folder (`tests/integration/ffmpeg/evidence/`) and is
gitignored, per the shared E2E rule.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from voiceforge.adapters.secondary.ffmpeg_assembler import FfmpegAssembler

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _tone(path: Path, seconds: float, frequency: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration={seconds}",
            "-ar", "24000", "-ac", "1", str(path),
        ],
        check=True,
    )
    return path


def test_assemble_two_lines_with_a_pause(tmp_path):
    first = _tone(tmp_path / "line-0.wav", 0.5, 440)
    second = _tone(tmp_path / "line-1.wav", 0.5, 660)
    out = tmp_path / "mix.wav"

    produced, duration = FfmpegAssembler().assemble(
        [(first, 300), (second, 0)], out, target_lufs=None
    )

    assert produced == out
    assert out.exists()
    assert 0.5 + 0.3 + 0.5 - 0.05 <= duration <= 0.5 + 0.3 + 0.5 + 0.15
    assert not (tmp_path / ".mix.parts").exists()


def test_assemble_with_loudness_mastering(tmp_path):
    first = _tone(tmp_path / "a.wav", 0.4, 500)
    out = tmp_path / "mastered.wav"

    _, duration = FfmpegAssembler().assemble([(first, 0)], out, target_lufs=-14.0)

    assert out.exists()
    assert duration >= 0.4


def test_pauses_keep_their_length_across_sample_rates(tmp_path):
    """A 24 kHz gap next to a 44.1 kHz line used to play 46 % short."""
    first = _tone(tmp_path / "a.wav", 1.0, 440)          # 24 kHz from _tone
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(first),
         "-ar", "44100", str(tmp_path / "hi.wav")], check=True
    )
    second = _tone(tmp_path / "b.wav", 1.0, 660)
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(second),
         "-ar", "44100", str(tmp_path / "hi2.wav")], check=True
    )

    out = tmp_path / "mix.wav"
    _, duration = FfmpegAssembler().assemble(
        [(tmp_path / "hi.wav", 500), (tmp_path / "hi2.wav", 0)], out, target_lufs=None
    )

    assert 2.45 <= duration <= 2.55, f"pause was truncated: {duration}s"


def test_mixed_rates_are_normalised_before_concatenating(tmp_path):
    a = _tone(tmp_path / "a.wav", 1.0, 440)              # 24 kHz
    b = tmp_path / "b.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(a),
         "-ar", "22050", str(b)], check=True
    )

    out = tmp_path / "mix.wav"
    _, duration = FfmpegAssembler().assemble([(a, 300), (b, 0)], out, target_lufs=None)

    assert 2.25 <= duration <= 2.40, f"mixed rates mishandled: {duration}s"


def _tone_at(path: Path, seconds: float, rate: int) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-ar", str(rate), "-ac", "1", str(path),
        ],
        check=True,
    )
    return path


def _rate_of(path: Path) -> int:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=sample_rate", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return int(out.stdout.strip())


def test_a_low_rate_first_line_does_not_bring_the_whole_piece_down(tmp_path):
    # A timbre conversion comes out at 22.05 kHz; the synthesised lines at 44.1.
    # The piece takes the highest rate, whichever line comes first.
    low = _tone_at(tmp_path / "low.wav", 0.5, 22_050)
    high = _tone_at(tmp_path / "high.wav", 0.5, 44_100)
    out = tmp_path / "mix.wav"

    FfmpegAssembler().assemble([(low, 200), (high, 0)], out, target_lufs=None)

    assert _rate_of(out) == 44_100


def test_out_rate_resamples_the_joined_file_and_a_mastered_one_defaults_to_48k(tmp_path):
    a = _tone_at(tmp_path / "a.wav", 0.5, 44_100)
    out = tmp_path / "r.wav"
    FfmpegAssembler().assemble([(a, 0)], out, target_lufs=None, out_rate=48_000)
    assert _rate_of(out) == 48_000

    plain = tmp_path / "p.wav"
    FfmpegAssembler().assemble([(a, 0)], plain, target_lufs=None)
    assert _rate_of(plain) == 44_100

    mastered = tmp_path / "m.wav"
    FfmpegAssembler().assemble([(a, 0)], mastered, target_lufs=-14.0)
    assert _rate_of(mastered) == 48_000


# ── the master: a constant gain and a true-peak limiter, never a dynamic normaliser ──
import math
import struct
import wave


def _wav(path: Path, samples, rate: int = 48_000) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(struct.pack("<h", max(-32768, min(32767, int(v)))) for v in samples))
    return path


def _read(path: Path):
    with wave.open(str(path), "rb") as handle:
        raw = handle.readframes(handle.getnframes())
    return struct.unpack(f"<{len(raw) // 2}h", raw)


def _rms_db(samples) -> float:
    return 20 * math.log10(math.sqrt(sum(v * v for v in samples) / len(samples)) / 32768 + 1e-12)


def _speechlike(seconds_loud: float, seconds_quiet: float, rate: int = 48_000):
    """Syllable-like phrases, the second 15 dB under the first: a loudness range above loudnorm's
    11 LU target and inside its -20 LU gate, held for seconds, so its dynamic mode acts (measured:
    2.9 dB more gain on the quiet phrase) and a constant gain does not."""
    import random

    rng = random.Random(1)

    def phrase(seconds: float, amp: float):
        out = []
        for n in range(int(rate * seconds)):
            t = n / rate
            env = (0.5 + 0.5 * math.sin(2 * math.pi * 3.5 * t)) ** 2
            out.append(32768 * amp * env * (math.sin(2 * math.pi * 180 * t)
                                           + 0.4 * math.sin(2 * math.pi * 540 * t)
                                           + 0.05 * rng.gauss(0, 1)))
        return out

    return phrase(seconds_loud, 0.25) + phrase(seconds_quiet, 0.045)


def test_the_master_reaches_the_target_loudness_with_one_constant_gain(tmp_path):
    src = _wav(tmp_path / "a.wav", _speechlike(5.0, 5.0))
    out = tmp_path / "m.wav"
    assembler = FfmpegAssembler()
    assembler.assemble([(src, 0)], out, target_lufs=-18.0)

    assert assembler.measure_lufs(out) == pytest.approx(-18.0, abs=0.7)
    before, after = _read(src), _read(out)
    n = len(before) // 2
    gain_loud = _rms_db(after[2000: n - 2000]) - _rms_db(before[2000: n - 2000])
    gain_quiet = _rms_db(after[n + 2000: -2000]) - _rms_db(before[n + 2000: -2000])
    # A dynamic normaliser lifts the quiet half more than the loud one. A constant gain does not.
    assert gain_loud == pytest.approx(gain_quiet, abs=0.4)


def test_the_limiter_holds_the_true_peak_ceiling_when_the_voice_is_peaky(tmp_path):
    # Quiet body with a few sharp peaks: reaching the target would push them past the ceiling.
    samples = [200 * math.sin(2 * math.pi * 220 * n / 48_000) for n in range(48_000 * 4)]
    for k in range(5):
        samples[24_000 + k * 30_000 // 2] = 12_000
    src = _wav(tmp_path / "p.wav", samples)
    out = tmp_path / "m.wav"
    FfmpegAssembler().assemble([(src, 0)], out, target_lufs=-14.0)

    peak_db = 20 * math.log10(max(abs(v) for v in _read(out)) / 32768)
    assert peak_db <= -1.3, "the peaks must stay under the -1.5 dBFS ceiling (sample peak)"


def test_a_silent_piece_is_not_amplified_into_noise(tmp_path):
    src = _wav(tmp_path / "s.wav", [0] * 48_000)
    out = tmp_path / "m.wav"
    FfmpegAssembler().assemble([(src, 0)], out, target_lufs=-18.0)
    assert max(abs(v) for v in _read(out)) == 0
