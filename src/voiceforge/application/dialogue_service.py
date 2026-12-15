"""Use case: render a dialogue into a single mastered file."""

from __future__ import annotations

import json
import shutil
import tempfile
import wave
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from ..domain.errors import RenderFailed, ValidationError
from ..domain.models import (
    Chapter,
    ChapterResult,
    Dialogue,
    Fragment,
    FragmentsResult,
    RenderResult,
)
from ..domain.script import has_pause_marker, parse_pause_spans
from .ports import (
    AudioAssembler,
    CatalogRepository,
    SilenceTrimmer,
    SpeechSynthesizer,
    TimbreTransformer,
    TimeStretcher,
)


class DialogueService:
    def __init__(
        self,
        catalog: CatalogRepository,
        synthesizer: SpeechSynthesizer,
        assembler: AudioAssembler,
        workdir: Path,
        *,
        timbre: TimbreTransformer | None = None,
        stretcher: TimeStretcher | None = None,
        trimmer: SilenceTrimmer | None = None,
    ) -> None:
        self._catalog = catalog
        self._synth = synthesizer
        self._assembler = assembler
        self._workdir = Path(workdir)
        # Optional so a deployment without the conversion model still renders
        # synthetic scripts; an acted line without it is a clear error.
        self._timbre = timbre
        # Optional for the same reason: a line asking for a tempo without it is
        # a clear error, and a script that never asks needs nothing.
        self._stretcher = stretcher
        # Optional like the stretcher: only a fragment render that asks to trim needs it.
        self._trimmer = trimmer

    def render(
        self,
        dialogue: Dialogue,
        out_path: Path,
        *,
        target_lufs: float | None = -18.0,
        tempo: float = 1.0,
    ) -> RenderResult:
        """Render every line and join them into one file.

        ``tempo`` is the speaking rate of every synthesised line that does not
        set its own: the rendered audio is time-stretched, pitch kept.

        A line with ``text`` is synthesised with its ``emotion`` and ``speed``.
        ``[pause]`` markers inside ``text`` (see ``domain.script``) split the
        line into spans that are synthesised — and tempo-stretched — one by
        one and stitched with the authored silences exact: a stretch never
        touches an authored silence, and an authored silence stacks ON TOP of
        whatever pause the engine itself makes at punctuation inside a span.
        A trailing marker adds to the line's ``pause_after_ms``. There is no
        whole-line duration target in the synthesizer port, and none is
        invented here: combining markers with a whole-line duration would
        stretch the silences too, so the port is honoured per span only.
        A line with ``source`` is **acted**: the take is converted to the line's
        voice with the timbre converter, and its ``emotion``/``speed`` are
        ignored because the performance already lives in the recording. The
        converted segment's duration is read from the produced wav, not from a
        return value, so it matches the file the assembler joins.
        """
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        self._workdir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self._workdir, prefix="render-") as tmp:
            pieces = self._render_lines(dialogue, Path(tmp), tempo)
            segments = [(path, pause) for path, _, pause in pieces]
            produced, duration = self._assembler.assemble(
                segments, out_path, target_lufs
            )

        if not produced.exists():
            raise RenderFailed("the assembler reported success but wrote no file")

        return RenderResult(
            path=produced,
            duration_s=duration,
            lines=len(dialogue.lines),
            speakers=dialogue.speakers,
        )

    def _render_lines(
        self, dialogue: Dialogue, tmp_dir: Path, tempo: float
    ) -> list[tuple[Path, float, int]]:
        """Synthesise (or act) every line into ``tmp_dir``.

        Returns ``(wav, seconds, pause_after_ms)`` per line. Shared by the
        one-file render and the fragment render, so a fix reaches both.
        """
        # Fail before spending GPU time on an unknown voice.
        voices = {}
        for slug in dialogue.speakers:
            try:
                voices[slug] = self._catalog.get(slug)
            except Exception as exc:  # noqa: BLE001 - re-raise with context
                raise ValidationError(
                    f"line references an unknown voice: {slug}"
                ) from exc

        if not 0.5 <= tempo <= 1.5:
            raise ValidationError("tempo must be within 0.5..1.5")
        wanted = {
            index: (tempo if line.tempo is None else line.tempo)
            for index, line in enumerate(dialogue.lines)
            if line.source is None
        }
        if any(abs(value - 1.0) > 1e-6 for value in wanted.values()) and self._stretcher is None:
            raise ValidationError(
                "a tempo other than 1.0 was asked for but no time-stretcher is configured"
            )
        acted = [line for line in dialogue.lines if line.source is not None]
        if acted and self._timbre is None:
            raise ValidationError(
                "this render has acted lines but no converter is configured"
            )
        # Resolve every take before the first model call, so a missing file
        # fails now instead of after half the audio is already rendered.
        resolved: dict[int, Path] = {
            index: self._resolve_source(dialogue.base_dir, line.source)
            for index, line in enumerate(dialogue.lines)
            if line.source is not None
        }

        pieces: list[tuple[Path, float, int]] = []
        for index, line in enumerate(dialogue.lines):
            line_path = tmp_dir / f"line-{index:04d}.wav"
            pause_after_ms = line.pause_after_ms
            if line.source is not None:
                assert self._timbre is not None  # guarded above
                self._timbre.timbre(
                    resolved[index],
                    voices[line.voice].ref_audio,
                    line_path,
                )
                duration = _wav_duration(line_path)
            else:
                assert line.text is not None  # guaranteed by Line validation
                if has_pause_marker(line.text):
                    line_path, duration, pause_after_ms = self._render_spans(
                        line, voices[line.voice], line_path, tmp_dir, index, wanted[index]
                    )
                else:
                    duration = self._synth.synthesize(
                        text=line.text,
                        voice=voices[line.voice],
                        emotion=line.emotion,
                        speed=line.speed,
                        out_path=line_path,
                    )
                    if abs(wanted[index] - 1.0) > 1e-6:
                        assert self._stretcher is not None  # guarded above
                        stretched = tmp_dir / f"line-{index:04d}.tempo.wav"
                        duration = self._stretcher.stretch(line_path, stretched, wanted[index])
                        line_path = stretched
            if not line_path.exists() or duration <= 0:
                raise RenderFailed(
                    f"line {index} produced no audio for voice {line.voice}"
                )
            pieces.append((line_path, duration, pause_after_ms))

        return pieces

    def _render_spans(
        self, line, voice, line_path: Path, tmp_dir: Path, index: int, tempo: float
    ) -> tuple[Path, float, int]:
        """Synthesise one marked line span by span and stitch it into ``line_path``.

        Each non-empty span goes through the synthesizer (and the stretcher,
        when a tempo applies) exactly as an unmarked line would; the authored
        silence after it travels as the segment's ``pause_ms``, so tempo is
        applied BEFORE stitching and a stretch can never eat a silence. An
        empty span (a leading marker, or a line that is only a marker) becomes
        a silent wav of exactly its pause. The last span's trailing marker is
        not baked into the line — the assembler would drop a final pause — so
        it stacks onto the line's own ``pause_after_ms`` instead.
        """

        spans = parse_pause_spans(line.text or "")
        segments: list[tuple[Path, int]] = []
        for span_index, span in enumerate(spans):
            span_path = tmp_dir / f"line-{index:04d}-span-{span_index:02d}.wav"
            if span.text:
                duration = self._synth.synthesize(
                    text=span.text,
                    voice=voice,
                    emotion=line.emotion,
                    speed=line.speed,
                    out_path=span_path,
                )
                if abs(tempo - 1.0) > 1e-6:
                    assert self._stretcher is not None  # guarded in _render_lines
                    stretched = tmp_dir / f"line-{index:04d}-span-{span_index:02d}.tempo.wav"
                    duration = self._stretcher.stretch(span_path, stretched, tempo)
                    span_path = stretched
                if not span_path.exists() or duration <= 0:
                    raise RenderFailed(
                        f"line {index} produced no audio for voice {line.voice}"
                    )
                segments.append((span_path, span.pause_after_ms))
            else:
                _write_silence(span_path, span.pause_after_ms)
                segments.append((span_path, 0))

        trailing_ms = segments[-1][1] if spans[-1].text else 0
        if trailing_ms:
            segments[-1] = (segments[-1][0], 0)
        _, duration = self._assembler.assemble(segments, line_path, None)
        return line_path, duration, line.pause_after_ms + trailing_ms

    def render_fragments(
        self,
        dialogue: Dialogue,
        out_dir: Path,
        *,
        tempo: float = 1.0,
        trim_db: float | None = None,
    ) -> FragmentsResult:
        """Render every line to its own wav and write ``manifest.json`` beside them.

        Nothing is joined and nothing is mastered: the silence between lines is
        the montage's decision, and a defective line can be rendered again alone.
        The manifest carries each file's real duration (read from the wav) and the
        script's ``pause_after_ms``, so a montage tool can place every line.

        ``trim_db`` cuts the silence off both ends of every line below that level
        (for example -50), so the silence a montage adds is the only one: the
        milliseconds removed are recorded as ``trimmed_ms``.
        """
        if trim_db is not None and self._trimmer is None:
            raise ValidationError("trimming was asked for but no trimmer is configured")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        self._workdir.mkdir(parents=True, exist_ok=True)
        fragments: list[Fragment] = []
        with tempfile.TemporaryDirectory(dir=self._workdir, prefix="render-") as tmp:
            pieces = self._render_lines(dialogue, Path(tmp), tempo)
            for index, (path, duration, pause) in enumerate(pieces):
                line = dialogue.lines[index]
                target = out_dir / f"line-{index:04d}.wav"
                removed = 0
                if trim_db is not None:
                    assert self._trimmer is not None  # guarded above
                    duration, removed = self._trimmer.trim(path, target, trim_db)
                else:
                    shutil.copyfile(path, target)
                fragments.append(
                    Fragment(
                        index=index,
                        voice=line.voice,
                        text=line.text,
                        file=target.name,
                        duration_s=round(_wav_duration(target) or duration, 3),
                        pause_after_ms=pause,
                        trimmed_ms=removed,
                    )
                )
        manifest = out_dir / "manifest.json"
        manifest.write_text(
            json.dumps(
                {"title": dialogue.title, "fragments": [asdict(f) for f in fragments]},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return FragmentsResult(
            directory=out_dir,
            manifest=manifest,
            fragments=tuple(fragments),
            speakers=dialogue.speakers,
        )

    def join_fragments(
        self,
        manifest: Path,
        out_path: Path,
        *,
        target_lufs: float | None = -18.0,
        gap_ms: int | None = None,
        out_rate: int | None = None,
    ) -> RenderResult:
        """Join the fragments a ``render --fragments`` wrote, with the silences chosen now.

        ``gap_ms`` replaces every line's ``pause_after_ms`` (the montage decides
        the spacing); without it each line keeps the pause its script gave. The
        whole is mastered once, never line by line, so the levels do not jump.
        """
        manifest = Path(manifest)
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            fragments = data["fragments"]
        except (OSError, ValueError, KeyError) as exc:
            raise ValidationError(f"not a fragments manifest: {manifest}") from exc
        if not fragments:
            raise ValidationError("the manifest has no fragments")
        if gap_ms is not None and not 0 <= gap_ms <= 10_000:
            raise ValidationError("gap_ms must be within 0..10000")
        if out_rate is not None and not 44_100 <= out_rate <= 96_000:
            raise ValidationError("out_rate must be within 44100..96000: a voice is never taken below 44.1 kHz")
        segments: list[tuple[Path, int]] = []
        for item in fragments:
            path = manifest.parent / item["file"]
            if not path.is_file():
                raise ValidationError(f"a fragment is missing: {path}")
            segments.append((path, int(item["pause_after_ms"]) if gap_ms is None else gap_ms))
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        produced, duration = self._assembler.assemble(
            segments, out_path, target_lufs, out_rate=out_rate
        )
        if not produced.exists():
            raise RenderFailed("the assembler reported success but wrote no file")
        speakers = tuple(dict.fromkeys(item["voice"] for item in fragments))
        return RenderResult(path=produced, duration_s=duration, lines=len(fragments), speakers=speakers)

    def _resolve_source(self, base_dir: Path | None, source: str) -> Path:
        """Resolve a take against the script's folder, or the cwd for API text."""
        path = Path(source).expanduser()
        if not path.is_absolute():
            path = (base_dir or Path.cwd()) / path
        path = path.resolve()
        if not path.is_file():
            raise ValidationError(f"acted line source does not exist: {path}")
        return path

    def render_chapters(
        self,
        chapters: Sequence[Chapter],
        out_dir: Path,
        stem: str,
        *,
        target_lufs: float | None = -18.0,
        tempo: float = 1.0,
    ) -> list[ChapterResult]:
        """Render each chapter to ``<stem>-01.wav``, ``-02.wav``… and measure it.

        Chaptering reuses :meth:`render` per chapter: synthesis and assembly
        stay in one place, so a fix or a new feature reaches both paths. The
        loudness is measured after mastering, so the report says what the file
        actually is instead of what was requested.
        """

        if not chapters:
            raise ValidationError("there are no chapters to render")

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        results: list[ChapterResult] = []
        for index, chapter in enumerate(chapters, start=1):
            out_path = out_dir / f"{stem}-{index:02d}.wav"
            rendered = self.render(
                chapter.dialogue, out_path, target_lufs=target_lufs, tempo=tempo
            )
            lufs = None if target_lufs is None else self._assembler.measure_lufs(out_path)
            results.append(
                ChapterResult(
                    name=chapter.name,
                    path=rendered.path,
                    duration_s=rendered.duration_s,
                    lufs=lufs,
                    lines=rendered.lines,
                    speakers=rendered.speakers,
                )
            )
        return results


def _write_silence(path: Path, pause_ms: int, sample_rate: int = 44_100) -> None:
    """A silent wav of (at least) ``pause_ms``: the leading-marker segment.

    The assembler inserts a pause only *after* a segment, so a silence that
    must precede the first word has to be a segment of its own.
    """

    frames = max(1, round(sample_rate * pause_ms / 1000))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * frames)


def _wav_duration(path: Path) -> float:
    """Duration of a produced wav, read from the file, never from a return value."""
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            if rate <= 0:
                return 0.0
            return handle.getnframes() / float(rate)
    except (wave.Error, OSError, EOFError):
        return 0.0
