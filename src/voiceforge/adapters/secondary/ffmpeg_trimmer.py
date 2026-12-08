"""ffmpeg adapter: cut the silence off both ends of a rendered line.

A line from the model carries its own breathing: a leading and a trailing
silence of a few tenths of a second. When a montage places the silence between
lines, that tail is added to the gap and the spacing stops being exact, so the
tail is measured and removed. A short margin stays, and a 10 ms fade at each end
keeps the join from clicking.
"""

from __future__ import annotations

import subprocess
import wave
from pathlib import Path

from ...domain.errors import RenderFailed

_MARGIN_S = 0.03
_FADE_S = 0.01


def _seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / float(handle.getframerate())


class FfmpegSilenceTrimmer:
    def __init__(self, ffmpeg: str = "ffmpeg") -> None:
        self._ffmpeg = ffmpeg

    def trim(self, source: Path, out_path: Path, threshold_db: float) -> tuple[float, int]:
        """Write ``out_path`` without the end silences; return (seconds kept, ms removed in total)."""
        source, out_path = Path(source), Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cut = (
            f"silenceremove=start_periods=1:start_threshold={threshold_db}dB:start_silence={_MARGIN_S}"
        )
        # The trailing silence is the leading one of the reversed file.
        chain = f"{cut},areverse,{cut},areverse"
        fades = f"afade=t=in:d={_FADE_S},areverse,afade=t=in:d={_FADE_S},areverse"
        command = [
            self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source), "-af", f"{chain},{fades}",
            "-c:a", "pcm_s16le", str(out_path),
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
        except FileNotFoundError as exc:
            raise RenderFailed(f"ffmpeg not found: {self._ffmpeg}") from exc
        if result.returncode != 0 or not out_path.exists():
            raise RenderFailed(f"could not trim a line: {result.stderr.strip()[-300:]}")
        before, after = _seconds(source), _seconds(out_path)
        if after <= 0:
            raise RenderFailed(f"trimming {source.name} left nothing: the threshold is too high")
        return after, round(max(before - after, 0.0) * 1000)
