"""Use case: did the engine say what the line says?

An engine can drop words without failing: Zonos3 stopped a 33-word line after 8 words
(measured 2026-12-08, a seed-dependent defect), and nothing in the audio file says so.
This transcribes every fragment of a ``render --fragments`` and compares it with the
text that was sent, so a cut line is found by a number instead of by listening to the
whole piece. It reports; it never re-renders (that is a decision, and the operator has
the seed).
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from ..domain.errors import ValidationError
from .ports import Transcriber

_WORD = re.compile(r"[a-z0-9ñ]+")


def _words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFD", text.lower())
    plain = "".join(c for c in plain if unicodedata.category(c) != "Mn" or c == "̃")
    return _WORD.findall(unicodedata.normalize("NFC", plain))


def word_coverage(expected: str, heard: str) -> tuple[float, float]:
    """(share of the expected words heard in order, share of the LAST five that were).

    The second number is the truncation detector: an engine that stops early loses
    the end of the line, and the end is where it shows.
    """
    want, got = _words(expected), _words(heard)
    if not want:
        return 1.0, 1.0
    blocks = difflib.SequenceMatcher(None, want, got, autojunk=False).get_matching_blocks()
    matched = [False] * len(want)
    for block in blocks:
        for i in range(block.a, block.a + block.size):
            matched[i] = True
    tail = matched[-5:]
    return sum(matched) / len(want), sum(tail) / len(tail)


@dataclass(frozen=True)
class LineCheck:
    index: int
    coverage: float
    tail: float
    ok: bool
    heard: str


class VerifyService:
    def __init__(self, transcriber: Transcriber | None) -> None:
        self._transcriber = transcriber

    def verify(
        self, manifest: Path, *, min_coverage: float = 0.85, min_tail: float = 0.6, language: str = "es"
    ) -> list[LineCheck]:
        if self._transcriber is None:
            raise ValidationError(
                "no transcriber is configured: set VOICEFORGE_WHISPER_BIN and VOICEFORGE_WHISPER_MODEL (see `voice-forge verify-lines`)"
            )
        manifest = Path(manifest)
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            fragments = data["fragments"]
        except (OSError, ValueError, KeyError) as exc:
            raise ValidationError(f"not a fragments manifest: {manifest}") from exc
        checks: list[LineCheck] = []
        for item in fragments:
            wav = manifest.parent / item["file"]
            if not wav.is_file():
                raise ValidationError(f"a fragment is missing: {wav}")
            text = item.get("text")
            if not text:
                continue  # an acted line has no text to compare with
            heard = self._transcriber.transcribe(wav, language)
            coverage, tail = word_coverage(text, heard)
            item["coverage"] = round(coverage, 3)
            item["tail"] = round(tail, 3)
            checks.append(
                LineCheck(item["index"], coverage, tail, coverage >= min_coverage and tail >= min_tail, heard)
            )
        manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return checks
