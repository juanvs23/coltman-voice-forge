"""whisper.cpp adapter: what an audio file says, as text.

Used only to check the engine, never to produce audio. whisper.cpp wants 16 kHz mono,
so the fragment is converted first (ffmpeg, already a dependency of the assembler).
The binary's own folder is put on the library path because a build keeps its shared
libraries next to it.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from ...domain.errors import EngineUnavailable


class WhisperCliTranscriber:
    def __init__(self, binary: Path, model: Path, ffmpeg: str = "ffmpeg") -> None:
        self._binary = Path(binary)
        self._model = Path(model)
        self._ffmpeg = ffmpeg

    def transcribe(self, audio: Path, language: str = "es") -> str:
        if not self._binary.is_file():
            raise EngineUnavailable(f"whisper binary not found: {self._binary}")
        if not self._model.is_file():
            raise EngineUnavailable(f"whisper model not found: {self._model}")
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "in16k.wav"
            subprocess.run(  # noqa: S603 - fixed local command
                [self._ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(audio),
                 "-ar", "16000", "-ac", "1", str(wav)],
                check=True, capture_output=True,
            )
            env = {**os.environ, "LD_LIBRARY_PATH": f"{self._binary.parent}:{os.environ.get('LD_LIBRARY_PATH', '')}"}
            result = subprocess.run(  # noqa: S603
                [str(self._binary), "-m", str(self._model), "-l", language, "-f", str(wav), "-nt", "-np"],
                capture_output=True, text=True, env=env, check=False,
            )
        if result.returncode != 0:
            raise EngineUnavailable(f"whisper failed: {result.stderr.strip()[-200:]}")
        return " ".join(result.stdout.split())
