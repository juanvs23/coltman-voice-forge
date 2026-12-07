"""ffmpeg adapter: change the speaking rate of a rendered line, keeping its pitch.

The TTS model speaks at about 190 words per minute whatever it is asked: its
``speed`` control is a sentence in the prompt and barely moves it. A time-stretch
of the finished audio is the control that works, so it is its own port.

``rubberband`` (formant preserved) is used when this ffmpeg has it, ``atempo``
otherwise. Both keep the pitch; ``rubberband`` keeps the voice's timbre better.
"""

from __future__ import annotations

import subprocess
import wave
from functools import lru_cache
from pathlib import Path

from ...domain.errors import RenderFailed


@lru_cache(maxsize=4)
def _has_rubberband(ffmpeg: str) -> bool:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        return False
    return " rubberband " in result.stdout


class FfmpegTimeStretcher:
    def __init__(self, ffmpeg: str = "ffmpeg") -> None:
        self._ffmpeg = ffmpeg

    def _filter(self, tempo: float) -> str:
        if _has_rubberband(self._ffmpeg):
            return f"rubberband=tempo={tempo:.4f}:pitch=1:formant=preserved"
        return f"atempo={tempo:.4f}"

    def stretch(self, source: Path, out_path: Path, tempo: float) -> float:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source), "-af", self._filter(tempo),
            "-c:a", "pcm_s16le", str(out_path),
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise RenderFailed(f"ffmpeg not found: {self._ffmpeg}") from exc
        if result.returncode != 0 or not out_path.exists():
            raise RenderFailed(f"could not time-stretch a line: {result.stderr.strip()[-300:]}")
        with wave.open(str(out_path), "rb") as handle:
            return handle.getnframes() / float(handle.getframerate())
