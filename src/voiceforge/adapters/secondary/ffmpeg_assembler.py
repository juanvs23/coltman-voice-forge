"""ffmpeg adapter: join rendered lines and optionally master for delivery.

The master is one constant gain plus a true-peak limiter (see `_master`). YouTube is
reported (third-party sources, not its own page) to turn louder videos down and never to
turn quiet ones up, so a quieter, cleaner file is not penalised; -14 LUFS would need the
limiter to take 8 dB off the peaks of a peaky voice.
"""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Sequence

from ...domain.errors import RenderFailed

_CEILING_DBFS = -1.5  # true-peak ceiling of the mastered file


class FfmpegAssembler:
    def __init__(self, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe

    def assemble(
        self,
        segments: Sequence[tuple[Path, int]],
        out_path: Path,
        target_lufs: float | None,
        *,
        out_rate: int | None = None,
    ) -> tuple[Path, float]:
        """Join the segments. ``out_rate`` resamples the result (a mastered file is 48 kHz)."""
        if not segments:
            raise RenderFailed("nothing to assemble")

        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        workdir = out_path.parent / f".{out_path.stem}.parts"
        workdir.mkdir(parents=True, exist_ok=True)

        # Every segment must share one sample rate before concatenating: the
        # demuxer does not resample, so a 24 kHz gap next to a 44.1 kHz line
        # played 46 % short, silently. Different engines (44.1k TTS, 22.05k
        # voice conversion) make this mandatory, not defensive.
        # The highest rate wins: taking the first segment's would silently bring a
        # whole piece down to 22.05 kHz because one line (a timbre conversion) is.
        target_rate = max((self._rate(Path(path)) for path, _ in segments), default=0) or 44_100

        parts: list[Path] = []
        for index, (line_path, pause_ms) in enumerate(segments):
            parts.append(self._normalise(Path(line_path), target_rate, workdir, index))
            if pause_ms > 0 and index < len(segments) - 1:
                silence = workdir / f"gap-{index:04d}.wav"
                if not silence.exists():
                    self._run(
                        [
                            self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i",
                            f"anullsrc=channel_layout=mono:sample_rate={target_rate}",
                            "-t", f"{pause_ms / 1000:.3f}", str(silence),
                        ],
                        "could not synthesise a pause",
                    )
                parts.append(silence)

        list_file = workdir / "concat.txt"
        list_file.write_text(
            "\n".join(f"file '{part.resolve().as_posix()}'" for part in parts) + "\n",
            encoding="utf-8",
        )

        command = [
            self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(list_file),
        ]
        if target_lufs is None:
            if out_rate is not None:
                command += ["-af", f"aresample={out_rate}:resampler=soxr", "-ar", str(out_rate)]
            command.append(str(out_path))
            self._run(command, "could not assemble the dialogue")
        else:
            # Joined in float first, so the measurement and the gain see the exact signal.
            joined = workdir / "joined.f32.wav"
            self._run(command + ["-c:a", "pcm_f32le", str(joined)], "could not assemble the dialogue")
            self._master(joined, out_path, target_lufs, out_rate or 48_000)

        duration = self._duration(out_path)
        parts_dir_cleanup(workdir)
        return out_path, duration

    def _master(self, source: Path, out_path: Path, target_lufs: float, rate: int) -> None:
        """One constant gain to the target loudness, then a true-peak limiter.

        Not ``loudnorm``: in its single-pass mode (the default, FFmpeg documents a dynamic
        and a linear mode) it rides the gain with the signal and compresses. This voice
        is quiet and peaky (-33 LUFS, 22 dB crest, measured 2026-12-08): reaching -15 LUFS
        with it squashed 8 dB of peaks and the operator heard it as dirt. A constant gain
        keeps the waveform; the limiter (4x oversampled, as FFmpeg recommends, to catch
        inter-sample peaks) only acts on the peaks that would pass the ceiling, so the
        result can be quieter than the target when the voice is peaky. Measured at -18
        LUFS: the waveform differs from a pure gain by -20.4 dB, loudnorm by -17.7 dB.
        """
        measured = self.measure_lufs(source)
        gain = 0.0 if measured is None else target_lufs - measured
        ceiling = 10 ** (_CEILING_DBFS / 20)
        chain = (
            f"volume={gain:.3f}dB,aresample=192000:resampler=soxr,"
            f"alimiter=limit={ceiling:.4f}:attack=5:release=80:level=disabled,"
            f"aresample={rate}:resampler=soxr"
        )
        self._run(
            [self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
             "-af", chain, "-ar", str(rate), "-c:a", "pcm_s16le", str(out_path)],
            "could not master the dialogue",
        )

    def measure_lufs(self, path: Path) -> float | None:
        """Integrated loudness (LUFS) from ``loudnorm``.

        ``ffmpeg`` prints the measurement as JSON on stderr. A failed run, a
        missing binary or ``-inf`` (silence) all resolve to ``None``: measuring
        is reporting, not a second way for a render to fail.
        """

        try:
            result = subprocess.run(  # noqa: S603 - fixed local command
                [
                    self._ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
                    "-af", "loudnorm=print_format=json", "-f", "null", "-",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return None
        if result.returncode != 0:
            return None
        payload = _loudnorm_payload(result.stderr)
        if payload is None:
            return None
        try:
            value = float(payload["input_i"])
        except (KeyError, TypeError, ValueError):
            return None
        # Silence measures as "-inf": that is no reading, and a gain computed from it is infinite.
        return value if math.isfinite(value) else None

    # ── internals ──────────────────────────────────────────────────────
    def _normalise(self, path: Path, rate: int, workdir: Path, index: int) -> Path:
        if self._rate(path) == rate:
            return path
        out = workdir / f"norm-{index:04d}.wav"
        self._run(
            [
                self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(path), "-ac", "1", "-ar", str(rate), str(out),
            ],
            f"could not normalise {path.name} to {rate} Hz",
        )
        return out

    def _rate(self, path: Path) -> int:
        result = subprocess.run(  # noqa: S603
            [
                self._ffprobe, "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=sample_rate", "-of", "csv=p=0", str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            return int(result.stdout.strip().splitlines()[0])
        except (ValueError, IndexError):
            return 0

    def _run(self, command: list[str], message: str) -> None:
        result = subprocess.run(  # noqa: S603 - fixed local command
            command, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            raise RenderFailed(f"{message}: {result.stderr.strip()[:400]}")

    def _duration(self, path: Path) -> float:
        result = subprocess.run(  # noqa: S603
            [
                self._ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return 0.0
        try:
            return float(json.loads(result.stdout)["format"]["duration"])
        except (KeyError, ValueError, json.JSONDecodeError):
            return 0.0


def _loudnorm_payload(stderr: str) -> dict | None:
    """Extract the flat JSON object ``loudnorm`` writes after ``input_i``."""

    marker = stderr.rfind('"input_i"')
    if marker == -1:
        return None
    start = stderr.rfind("{", 0, marker)
    end = stderr.find("}", marker)
    if start == -1 or end == -1:
        return None
    try:
        payload = json.loads(stderr[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def parts_dir_cleanup(directory: Path) -> None:
    for child in directory.glob("*"):
        child.unlink(missing_ok=True)
    directory.rmdir()
