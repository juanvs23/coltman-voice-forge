"""Chatterbox as the narrating engine, and the check that a line was said in full.

Chosen on 2026-12-08 by the operator's ear (clean with the operator's own recording as
the clone reference); Ming stays the designer. Zonos3 was tried and dropped: a 33-word
line came out with 8 words, which is why `verify-lines` exists.
"""

from __future__ import annotations

import io
import json
import os
import stat
import wave
from pathlib import Path

import httpx
import pytest

from voiceforge.adapters.secondary.audiocpp_server import (
    CHATTERBOX_MODEL_ID,
    AudiocppChatterboxServer,
    exaggeration_for,
    server_config,
)
from voiceforge.adapters.secondary.whisper_cli import WhisperCliTranscriber
from voiceforge.application.verify_service import VerifyService, word_coverage
from voiceforge.config import Settings
from voiceforge.domain.errors import EngineUnavailable, ValidationError
from voiceforge.domain.models import Emotion, EmotionAxis, Voice


def wav_bytes(seconds: float = 0.5, rate: int = 24_000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


def voice(tmp_path: Path, recipe: dict | None = None) -> Voice:
    ref = tmp_path / "ref.wav"
    ref.write_bytes(wav_bytes(1.0, 44_100))
    return Voice(slug="narrador", name="Narrador", ref_audio=ref, language="Spanish", sample_rate=44_100,
                 recipe=recipe or {}, created_at="2026-12-08T00:00:00+00:00", ref_transcript=None)


class TestEngine:
    def test_the_config_lists_chatterbox_only_when_it_is_given(self, tmp_path) -> None:
        plain = server_config(tmp_path / "ming.gguf")
        assert [m["id"] for m in plain["models"]] == ["ming-tts", "ming-vdes"]
        both = server_config(tmp_path / "ming.gguf", chatterbox=tmp_path / "cb.gguf")
        entry = both["models"][-1]
        assert entry == {"id": CHATTERBOX_MODEL_ID, "task": "tts", "family": "chatterbox",
                         "mode": "offline", "path": str(tmp_path / "cb.gguf")}

    def test_narration_goes_to_the_chatterbox_model_with_its_own_options(self, tmp_path) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, content=wav_bytes(0.5))

        engine = AudiocppChatterboxServer(client=httpx.Client(transport=httpx.MockTransport(handler)))
        out = tmp_path / "o.wav"
        seconds = engine.synthesize(text="Hola.", voice=voice(tmp_path), emotion=Emotion(), speed=1.0, out_path=out)
        body = seen[0]
        assert body["model"] == "chatterbox" and body["input"] == "Hola."
        assert body["language"] == "es", "the server reads the language from the body, not from options"
        assert body["options"] == {"exaggeration": 0.5, "seed": 1895}
        assert "instruct" not in body["options"] and "template_name" not in body["options"]
        assert body["voice_ref"] == str(tmp_path / "ref.wav")
        assert out.exists() and seconds == pytest.approx(0.5, abs=0.01)

    def test_a_catalog_seed_wins_and_the_free_text_hint_is_ignored(self, tmp_path) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, content=wav_bytes())

        engine = AudiocppChatterboxServer(client=httpx.Client(transport=httpx.MockTransport(handler)))
        engine.synthesize(text="x", voice=voice(tmp_path, {"seed": 7}), emotion=Emotion(hint="con rabia contenida"),
                          speed=1.0, out_path=tmp_path / "o.wav")
        assert seen[0]["options"]["seed"] == 7
        assert "rabia" not in json.dumps(seen[0])


class TestExaggeration:
    def test_neutral_is_the_models_own_default(self) -> None:
        assert exaggeration_for(Emotion()) == 0.5

    def test_lively_axes_raise_it_and_quiet_ones_lower_it(self) -> None:
        angry = exaggeration_for(Emotion(axes={EmotionAxis.ANGRY: 1.0}, intensity=1.0))
        calm = exaggeration_for(Emotion(axes={EmotionAxis.CALM: 1.0}, intensity=1.0))
        assert angry == 1.0 and calm == 0.25 and calm < 0.5 < angry

    def test_it_never_leaves_the_range(self) -> None:
        for axis in EmotionAxis:
            value = exaggeration_for(Emotion(axes={axis: 1.0}, intensity=1.0))
            assert 0.25 <= value <= 1.0


class TestSettings:
    def test_auto_picks_chatterbox_when_its_model_is_on_disk(self, tmp_path) -> None:
        model = tmp_path / "cb.gguf"
        model.write_bytes(b"x")
        assert Settings(chatterbox_model_path=model, speech_engine="auto").narrator_engine == "chatterbox"
        assert Settings(chatterbox_model_path=tmp_path / "none.gguf", speech_engine="auto").narrator_engine == "ming"

    def test_an_explicit_engine_is_respected(self, tmp_path) -> None:
        model = tmp_path / "cb.gguf"
        model.write_bytes(b"x")
        assert Settings(chatterbox_model_path=model, speech_engine="ming").narrator_engine == "ming"
        assert Settings(chatterbox_model_path=tmp_path / "none.gguf", speech_engine="chatterbox").narrator_engine == "chatterbox"


class TestCoverage:
    TEXT = "Al hombre lo llamaron a declarar en mil seiscientos diez, y entró en la sala con el sombrero en el puño."

    def test_a_line_said_in_full_scores_one(self) -> None:
        assert word_coverage(self.TEXT, self.TEXT) == (1.0, 1.0)

    def test_accents_case_and_punctuation_do_not_count(self) -> None:
        assert word_coverage("Entró en la sala.", "ENTRO, en la sala") == (1.0, 1.0)

    def test_a_truncated_line_is_caught_by_its_tail(self) -> None:
        heard = "Al hombre lo llamaron a declarar en mil seiscientos diez"
        coverage, tail = word_coverage(self.TEXT, heard)
        assert coverage < 0.6 and tail == 0.0

    def test_an_empty_text_is_trivially_complete(self) -> None:
        assert word_coverage("", "anything") == (1.0, 1.0)


class FakeTranscriber:
    def __init__(self, said: dict[str, str]) -> None:
        self.said = said
        self.calls: list[str] = []

    def transcribe(self, audio: Path, language: str = "es") -> str:
        self.calls.append(audio.name)
        return self.said[audio.name]


def manifest(tmp_path: Path, lines: list[dict]) -> Path:
    fragments = []
    for i, line in enumerate(lines):
        (tmp_path / f"line-{i:04d}.wav").write_bytes(wav_bytes())
        fragments.append({"index": i, "voice": "v", "file": f"line-{i:04d}.wav", "duration_s": 1.0,
                          "pause_after_ms": 500, **line})
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"title": "t", "fragments": fragments}), encoding="utf-8")
    return path


class TestVerify:
    def test_a_cut_line_is_flagged_and_the_numbers_land_in_the_manifest(self, tmp_path) -> None:
        path = manifest(tmp_path, [{"text": "La silla estaba vacía junto a la mesa de piedra."},
                                   {"text": "La sala era de piedra y guardaba el frío de la noche."}])
        said = {"line-0000.wav": "La silla estaba vacía junto a la mesa de piedra.",
                "line-0001.wav": "La sala era de piedra"}
        checks = VerifyService(FakeTranscriber(said)).verify(path)
        assert [c.ok for c in checks] == [True, False]
        data = json.loads(path.read_text(encoding="utf-8"))["fragments"]
        assert data[0]["coverage"] == 1.0 and data[1]["coverage"] < 0.85 and data[1]["tail"] == 0.0

    def test_an_acted_line_without_text_is_skipped(self, tmp_path) -> None:
        path = manifest(tmp_path, [{"text": None}])
        assert VerifyService(FakeTranscriber({})).verify(path) == []

    def test_no_transcriber_is_a_clear_error(self, tmp_path) -> None:
        with pytest.raises(ValidationError, match="VOICEFORGE_WHISPER_BIN"):
            VerifyService(None).verify(manifest(tmp_path, [{"text": "x"}]))

    def test_a_missing_fragment_and_a_bad_manifest_are_refused(self, tmp_path) -> None:
        path = manifest(tmp_path, [{"text": "x"}])
        (tmp_path / "line-0000.wav").unlink()
        with pytest.raises(ValidationError, match="missing"):
            VerifyService(FakeTranscriber({})).verify(path)
        (tmp_path / "bad.json").write_text("{}", encoding="utf-8")
        with pytest.raises(ValidationError, match="not a fragments manifest"):
            VerifyService(FakeTranscriber({})).verify(tmp_path / "bad.json")


class TestWhisperAdapter:
    def _stub(self, tmp_path: Path, text: str, code: int = 0) -> Path:
        script = tmp_path / "whisper-stub"
        script.write_text(f"#!/bin/sh\necho '  {text}  '\nexit {code}\n", encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return script

    def test_it_returns_the_text_the_binary_prints(self, tmp_path) -> None:
        wav = tmp_path / "a.wav"
        wav.write_bytes(wav_bytes())
        model = tmp_path / "m.bin"
        model.write_bytes(b"x")
        said = WhisperCliTranscriber(self._stub(tmp_path, "hola   mundo"), model).transcribe(wav)
        assert said == "hola mundo"

    def test_a_missing_binary_or_model_is_unavailable(self, tmp_path) -> None:
        wav = tmp_path / "a.wav"
        wav.write_bytes(wav_bytes())
        with pytest.raises(EngineUnavailable, match="binary"):
            WhisperCliTranscriber(tmp_path / "none", tmp_path / "m.bin").transcribe(wav)
        with pytest.raises(EngineUnavailable, match="model"):
            WhisperCliTranscriber(self._stub(tmp_path, "x"), tmp_path / "none.bin").transcribe(wav)

    def test_a_failing_binary_is_unavailable(self, tmp_path) -> None:
        wav = tmp_path / "a.wav"
        wav.write_bytes(wav_bytes())
        model = tmp_path / "m.bin"
        model.write_bytes(b"x")
        with pytest.raises(EngineUnavailable, match="whisper failed"):
            WhisperCliTranscriber(self._stub(tmp_path, "x", code=2), model).transcribe(wav)


class TestWarmAndConfig:
    def _control(self, tmp_path, reference):
        from voiceforge.adapters.secondary.audiocpp_server import AudiocppServerControl

        control = AudiocppServerControl(
            tmp_path / "bin", tmp_path / "ming.gguf",
            config_path=tmp_path / "server.json", log_path=tmp_path / "s.log", pid_path=tmp_path / "s.pid",
            chatterbox_model=tmp_path / "cb.gguf", speech_model_id=CHATTERBOX_MODEL_ID,
            warm_reference=lambda: reference,
        )
        control._healthy = lambda: True
        return control

    def test_warm_borrows_a_catalog_reference_and_sends_the_language_in_the_body(self, tmp_path, monkeypatch) -> None:
        from voiceforge.adapters.secondary import audiocpp_server as mod

        sent: list[dict] = []

        class Client:
            def __init__(self, *a, **k) -> None: ...
            def post(self, url, json=None):
                sent.append(json)
                return httpx.Response(200)
            def close(self) -> None: ...

        monkeypatch.setattr(mod.httpx, "Client", Client)
        ref = tmp_path / "ref.wav"
        result = self._control(tmp_path, ref).warm()
        assert result["warmed"] is True
        assert sent[0]["model"] == "chatterbox" and sent[0]["voice_ref"] == str(ref) and sent[0]["language"] == "es"

    def test_warm_without_any_catalog_voice_says_so_and_does_not_call_the_server(self, tmp_path, monkeypatch) -> None:
        from voiceforge.adapters.secondary import audiocpp_server as mod

        monkeypatch.setattr(mod.httpx, "Client", lambda *a, **k: pytest.fail("no request expected"))
        result = self._control(tmp_path, None).warm()
        assert result["warmed"] is False and "first line" in result["reason"]

    def test_up_writes_a_config_that_carries_chatterbox(self, tmp_path, monkeypatch) -> None:
        from voiceforge.adapters.secondary import audiocpp_server as mod

        control = self._control(tmp_path, None)
        control._healthy = lambda: False
        (tmp_path / "bin").write_bytes(b"x")

        class Process:
            pid = 1
            returncode = None
            def poll(self): return None

        monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: Process())
        monkeypatch.setattr(mod, "identity_matches", lambda *a, **k: True)
        monkeypatch.setattr(mod.time, "sleep", lambda s: None)
        ticks = iter([0.0, 0.0, 1.0, 400.0, 400.0])
        monkeypatch.setattr(mod.time, "monotonic", lambda: next(ticks))
        with pytest.raises(EngineUnavailable):
            control.up()
        written = json.loads((tmp_path / "server.json").read_text(encoding="utf-8"))
        assert [m["id"] for m in written["models"]] == ["ming-tts", "ming-vdes", "chatterbox"]
