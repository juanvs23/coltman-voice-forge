"""IndexTTS HTTP adapter: mapping application, wedge respawn, selection.

Fake HTTP only (httpx MockTransport, the suite's existing style): what is
pinned is that domain emotion/speed reach the host exclusively through
`index_tts_mapping`, that a 400 is never respawned, that a wedged host gets
exactly one supervisor respawn per job, that design is refused, and that
the env selection (`VOICEFORGE_ADAPTER=indextts` /
`VOICEFORGE_SPEECH_ENGINE=indextts`) wires this adapter.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from voiceforge.adapters.secondary.engine_process import EngineSupervisor
from voiceforge.adapters.secondary.index_tts_http import IndexTTSHttpEngine
from voiceforge.config import Settings
from voiceforge.container import build
from voiceforge.domain.errors import EngineUnavailable
from voiceforge.domain.models import Emotion, EmotionAxis, Voice, VoiceBrief


def _voice(tmp_path) -> Voice:
    return Voice(
        slug="storyteller-grave",
        name="Storyteller grave",
        ref_audio=tmp_path / "ref.wav",
        language="Spanish",
        sample_rate=24000,
        recipe={},
        created_at="2026-12-14T00:00:00+00:00",
    )


class Recorder:
    """Answers HTTP from a script and keeps every request it saw."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request, len(self.requests))

    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.content]

    def timeouts(self) -> list[dict]:
        return [r.extensions["timeout"] for r in self.requests]


class FakeSupervisor:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def down(self, *, force: bool = False):
        self.calls.append(("down", force))
        return {"status": "down"}

    def up(self):
        self.calls.append(("up",))
        return {"status": "up"}

    def warm(self, modes=None):
        self.calls.append(("warm", list(modes or [])))
        return {"loaded": ["speech"]}


def _engine(tmp_path, handler, supervisor=None):
    recorder = Recorder(handler)
    engine = IndexTTSHttpEngine(
        "http://127.0.0.1:8710",
        transport=httpx.MockTransport(recorder),
        supervisor=supervisor,
    )
    return engine, recorder


def test_synthesize_sends_only_mapped_fields(tmp_path) -> None:
    def handler(request, _n):
        return httpx.Response(200, json={"duration": 1.25, "sample_rate": 22050})

    engine, recorder = _engine(tmp_path, handler)
    duration = engine.synthesize(
        text="Hola.",
        voice=_voice(tmp_path),
        emotion=Emotion(axes={EmotionAxis.SAD: 0.8}, intensity=0.3, hint=None),
        speed=0.8,
        out_path=tmp_path / "line.wav",
    )
    assert duration == 1.25
    (body,) = recorder.bodies()
    assert body["emo_vector"] == [0.0, 0.0, 0.8, 0.0, 0.0, 0.0, 0.0, 0.0]
    assert body["emo_alpha"] == 0.3
    assert body["duration_factor"] == 1.25, "speed 0.8 -> 1/0.8, never sent as speed"
    assert "speed" not in body and "emotion" not in body
    assert body["out_path"].endswith("line.wav")
    assert body["language"] == "Spanish"
    assert recorder.timeouts()[0]["read"] == 900.0


def test_design_is_refused_loudly(tmp_path) -> None:
    engine, recorder = _engine(tmp_path, lambda req, n: httpx.Response(200, json={}))
    with pytest.raises(EngineUnavailable, match="speech-only"):
        engine.design(VoiceBrief(description="una voz grave"))
    assert recorder.requests == []


def test_a_400_is_never_respawned(tmp_path) -> None:
    supervisor = FakeSupervisor()
    engine, _rec = _engine(
        tmp_path,
        lambda req, n: httpx.Response(400, json={"error": "unknown synthesize field(s): seed"}),
        supervisor=supervisor,
    )
    with pytest.raises(EngineUnavailable, match="400"):
        engine.synthesize(
            text="Hola.", voice=_voice(tmp_path), emotion=Emotion(),
            speed=1.0, out_path=tmp_path / "line.wav",
        )
    assert supervisor.calls == []


def test_a_wedge_gets_exactly_one_respawn_then_the_job_fails(tmp_path) -> None:
    supervisor = FakeSupervisor()

    def handler(request, _n):
        raise httpx.ConnectError("connection refused", request=request)

    engine, recorder = _engine(tmp_path, handler, supervisor=supervisor)
    with pytest.raises(EngineUnavailable, match="single respawn failed"):
        engine.synthesize(
            text="Hola.", voice=_voice(tmp_path), emotion=Emotion(),
            speed=1.0, out_path=tmp_path / "line.wav",
        )
    assert supervisor.calls == [("down", True), ("up",), ("warm", ["speech"])]
    assert len(recorder.requests) == 2, "first attempt + one retry, never a loop"


def test_a_successful_respawn_retries_the_line_and_resets_the_latch(tmp_path) -> None:
    supervisor = FakeSupervisor()
    state = {"down": True}

    def handler(request, _n):
        if state["down"]:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json={"duration": 2.0, "sample_rate": 22050})

    engine, _rec = _engine(tmp_path, handler, supervisor=supervisor)
    args = dict(
        text="Hola.", voice=_voice(tmp_path), emotion=Emotion(),
        speed=1.0, out_path=tmp_path / "line.wav",
    )
    with pytest.raises(EngineUnavailable):
        # Supervisor "respawns", but the host is still down this job.
        engine.synthesize(**args)
    state["down"] = False
    assert engine.synthesize(**args) == 2.0
    assert supervisor.calls.count(("up",)) == 1


def test_per_operation_timeouts_match_the_spec(tmp_path) -> None:
    def handler(request, _n):
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "up"})
        return httpx.Response(200, json={"loaded": ["speech"]})

    engine, recorder = _engine(tmp_path, handler)
    engine.health()
    engine.warm()
    assert recorder.timeouts()[0]["read"] == 5.0
    assert recorder.timeouts()[1]["read"] == 180.0
    assert recorder.bodies() == [{"modes": ["speech"]}]


# ── selection ────────────────────────────────────────────────────────────

def test_speech_engine_token_selects_indextts(tmp_path) -> None:
    assert Settings(speech_engine="indextts").narrator_engine == "indextts"
    assert Settings(speech_engine="index-tts").narrator_engine == "indextts"


def test_container_wires_the_indextts_adapter_and_supervisor(tmp_path) -> None:
    settings = Settings(
        adapter="indextts",
        catalog_dir=tmp_path / "catalog",
        out_dir=tmp_path / "out",
        work_dir=tmp_path / "out" / ".work",
    )
    container = build(settings)
    assert isinstance(container.dialogue._synth, IndexTTSHttpEngine)
    assert isinstance(container.engine, EngineSupervisor)
    assert container.settings.indextts_model_dir.name == "IndexTTS-2.5"
    assert container.settings.indextts_script.name == "index_tts_host.py"


def test_container_refuses_qwen_adapter_with_indextts_speech_engine(tmp_path) -> None:
    settings = Settings(
        adapter="qwen",
        speech_engine="indextts",
        catalog_dir=tmp_path / "catalog",
        out_dir=tmp_path / "out",
        work_dir=tmp_path / "out" / ".work",
    )
    with pytest.raises(ValueError, match="conflicting engine selection"):
        build(settings)


def test_auto_selection_is_unchanged(tmp_path) -> None:
    missing = tmp_path / "nope.gguf"
    assert Settings(speech_engine="auto", chatterbox_model_path=missing).narrator_engine == "ming"
    present = tmp_path / "chatterbox.gguf"
    present.write_bytes(b"GGUF")
    assert Settings(speech_engine="auto", chatterbox_model_path=present).narrator_engine == "chatterbox"


def test_the_indextts_defaults_point_at_the_shipped_host(tmp_path) -> None:
    settings = Settings().normalised()
    assert settings.indextts_script.is_file()
    assert settings.indextts_model_dir.is_absolute()
    assert settings.indextts_python.endswith("venv/bin/python") or settings.indextts_python == "python3"
    assert Path(settings.indextts_model_dir).name == "IndexTTS-2.5"
