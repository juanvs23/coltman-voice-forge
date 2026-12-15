"""IndexTTS HTTP host (`engines/index_tts_host.py`): boundary + translation.

The host module is loaded from its file (it runs in the model venv, which
the core test env deliberately does not share) and exercised with a fake
model: no torch, no weights, no GPU. What is pinned here is the host's side
of the contract in `docs/index-tts-host.md`: the `/synthesize` allowlist
(unknown keys are a loud 400-class refusal, never ignored), the
payload -> `infer` translation measured in the prototype, and the
`/health` capability block.
"""

from __future__ import annotations

import importlib.util
import json
import wave
from pathlib import Path

import pytest

from voiceforge.config import PROJECT_ROOT

_spec = importlib.util.spec_from_file_location(
    "index_tts_host", PROJECT_ROOT / "engines" / "index_tts_host.py"
)
host_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(host_mod)


class FakeModel:
    low_vram = True

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def infer(self, **kwargs):
        self.calls.append(kwargs)
        path = Path(kwargs["output_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(22050)
            handle.writeframes(b"\x00\x10" * 11025)  # 0.5 s at 22050 Hz


def _host(tmp_path, model=None):
    model = model or FakeModel()
    return host_mod.Host(loader=lambda: model, device="cpu"), model


def _payload(tmp_path, **overrides):
    payload = {
        "text": "Hola, mundo.",
        "ref_audio": "/catalog/x/ref.wav",
        "out_path": str(tmp_path / "line.wav"),
    }
    payload.update(overrides)
    return payload


# ── allowlist ────────────────────────────────────────────────────────────

def test_unknown_fields_are_refused_by_name(tmp_path) -> None:
    for bad in ({"seed": 1986}, {"speed": 0.8}, {"emotion": {}}):
        with pytest.raises(host_mod.ContractError, match="unknown synthesize field"):
            host_mod.validate_synthesize_payload(_payload(tmp_path, **bad))


def test_missing_required_fields_are_refused(tmp_path) -> None:
    for field in ("text", "ref_audio", "out_path"):
        payload = _payload(tmp_path)
        del payload[field]
        with pytest.raises(host_mod.ContractError, match=field):
            host_mod.validate_synthesize_payload(payload)


def test_out_of_range_values_are_refused_not_repaired(tmp_path) -> None:
    base = _payload(tmp_path)
    with pytest.raises(host_mod.ContractError, match="emo_vector"):
        host_mod.validate_synthesize_payload({**base, "emo_vector": [0.0] * 7})
    with pytest.raises(host_mod.ContractError, match="emo_alpha"):
        host_mod.validate_synthesize_payload({**base, "emo_alpha": 1.5})
    with pytest.raises(host_mod.ContractError, match="duration_factor"):
        host_mod.validate_synthesize_payload({**base, "duration_factor": 3.0})


def test_ref_transcript_is_accepted_and_dropped(tmp_path) -> None:
    checked = host_mod.validate_synthesize_payload(
        _payload(tmp_path, ref_transcript="Hola, soy yo.")
    )
    assert "ref_transcript" not in checked, "no transcript argument exists upstream"
    checked_null = host_mod.validate_synthesize_payload(
        _payload(tmp_path, ref_transcript=None)
    )
    assert "ref_transcript" not in checked_null


# ── payload -> infer translation ─────────────────────────────────────────

def test_neutral_payload_omits_the_emotion_kwargs(tmp_path) -> None:
    kwargs = host_mod.build_infer_kwargs(_payload(tmp_path, emo_vector=[0.0] * 8, emo_alpha=0.6))
    assert "emo_vector" not in kwargs and "emo_alpha" not in kwargs
    assert "use_emo_text" not in kwargs
    assert kwargs["lang"] == "ES", "Spanish is the measured default label mapping"
    assert kwargs["duration_factor"] == 1.0


def test_a_nonzero_vector_passes_with_alpha_and_language(tmp_path) -> None:
    # sad=0.8 at alpha 0.3, speed mapped client-side to duration_factor 1.25.
    kwargs = host_mod.build_infer_kwargs(
        _payload(
            tmp_path,
            emo_vector=[0.0, 0.0, 0.8, 0.0, 0.0, 0.0, 0.0, 0.0],
            emo_alpha=0.3,
            duration_factor=1.25,
            language="Spanish",
        )
    )
    assert kwargs["emo_vector"] == [0.0, 0.0, 0.8, 0.0, 0.0, 0.0, 0.0, 0.0]
    assert kwargs["emo_alpha"] == 0.3
    assert kwargs["duration_factor"] == 1.25
    assert kwargs["spk_audio_prompt"] == "/catalog/x/ref.wav"
    assert "ref_transcript" not in kwargs and "speed" not in kwargs


def test_emo_text_takes_the_text_path_and_precedes_the_vector(tmp_path) -> None:
    kwargs = host_mod.build_infer_kwargs(
        _payload(tmp_path, emo_text="con miedo", emo_vector=[0.0] * 8, emo_alpha=0.9),
        use_qwen_emo=True,
    )
    assert kwargs["use_emo_text"] is True
    assert kwargs["emo_text"] == "con miedo"
    assert kwargs["emo_alpha"] == 0.9
    assert "emo_vector" not in kwargs


def test_emo_text_without_the_text_model_is_a_loud_refusal(tmp_path) -> None:
    with pytest.raises(host_mod.ContractError, match="emo_text needs"):
        host_mod.build_infer_kwargs(
            _payload(tmp_path, emo_text="con miedo"), use_qwen_emo=False
        )


def test_an_unknown_language_is_refused_by_name(tmp_path) -> None:
    with pytest.raises(host_mod.ContractError, match="unsupported language"):
        host_mod.build_infer_kwargs(_payload(tmp_path, language="Klingon"))


# ── Host behaviour with a fake model ─────────────────────────────────────

def test_synthesize_writes_and_reports_the_wav(tmp_path) -> None:
    host, model = _host(tmp_path)
    result = host.synthesize(_payload(tmp_path))
    assert result == {"duration": 0.5, "sample_rate": 22050}
    assert model.calls and model.calls[0]["text"] == "Hola, mundo."


def test_health_is_the_spec_capability_block_and_loads_nothing(tmp_path) -> None:
    host, _model = _host(tmp_path)
    block = host.status()
    assert block["status"] == "up"
    assert block["engine"] == "indextts"
    assert block["models"] == {"speech": False}, "health must not load the model"
    assert block["sample_rate"] == 22050
    assert block["supports_emotion"] is True
    assert block["supports_cloning"] is True
    assert block["min_vram_gb"] == 6.0
    assert "es" in block["languages"]
    assert block["device"] == "cpu"
    assert block["vram_free_gb"] is None


def test_warm_loads_once_and_reports_design_as_ignored(tmp_path) -> None:
    loads = []
    model = FakeModel()

    def loader():
        loads.append(1)
        return model

    host = host_mod.Host(loader=loader, device="cpu")
    assert host.warm(["speech"]) == {"loaded": ["speech"]}
    host.warm(["speech"])
    assert len(loads) == 1
    assert host.warm(["design", "speech"]) == {
        "loaded": ["speech"], "ignored_modes": ["design"]
    }
    with pytest.raises(host_mod.ContractError, match="unknown warm mode"):
        host.warm(["sing"])


def test_low_vram_follows_the_loaded_model(tmp_path) -> None:
    host, _model = _host(tmp_path)
    host.warm(["speech"])
    assert host.status()["low_vram"] is True
    assert host.status()["models"] == {"speech": True}
    assert host.status()["full_line_max_chars"] == host_mod.FULL_LINE_MAX_CHARS


class RecordingModel(FakeModel):
    """Records the low_vram flag as seen DURING infer (the upstream
    >40-char segmentation switch), then restores the class default."""

    def __init__(self) -> None:
        super().__init__()
        self.low_vram_seen: list[bool] = []

    def infer(self, **kwargs):
        self.low_vram_seen.append(bool(self.low_vram))
        super().infer(**kwargs)


def test_short_line_renders_full_line_and_restores_low_vram(tmp_path) -> None:
    # >40 chars (upstream would segment) but <= FULL_LINE_MAX_CHARS:
    # one full-line inference, flag restored for the next caller.
    model = RecordingModel()
    host = host_mod.Host(loader=lambda: model, device="cpu")
    text = "Escuchen bien: en lo alto de la torre colgaba una campana. Y aun así, sonaba cada noche sobre el valle."
    assert 40 < len(text) <= host_mod.FULL_LINE_MAX_CHARS
    host.synthesize(_payload(tmp_path, text=text))
    assert model.low_vram_seen == [False], "the line must render without the segment split"
    assert model.low_vram is True, "low_vram is restored after the call"


def test_long_line_keeps_upstream_low_vram_segmentation(tmp_path) -> None:
    # Beyond the measured full-line budget the upstream segmentation
    # stays in force — the host never silently risks the OOM it guards.
    model = RecordingModel()
    host = host_mod.Host(loader=lambda: model, device="cpu")
    text = "Escuchen bien: " + "en lo alto de la torre colgaba una campana antigua. " * 6
    assert len(text) > host_mod.FULL_LINE_MAX_CHARS
    host.synthesize(_payload(tmp_path, text=text))
    assert model.low_vram_seen == [True]
    assert model.low_vram is True


# ── HTTP layer ───────────────────────────────────────────────────────────

def test_http_design_is_405_and_unknown_key_is_400(tmp_path, monkeypatch) -> None:
    import threading
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer

    host, _model = _host(tmp_path)
    monkeypatch.setattr(host_mod, "HOST", host)
    server = ThreadingHTTPServer(("127.0.0.1", 0), host_mod.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        def call(method, path, body=None):
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"content-type": "application/json"})
            response = conn.getresponse()
            data = json.loads(response.read())
            conn.close()
            return response.status, data

        assert call("POST", "/design", {})[0] == 405
        status, body = call("POST", "/synthesize", _payload(tmp_path, seed=1))
        assert status == 400 and "seed" in body["error"]
        status, body = call("GET", "/health")
        assert status == 200 and body["engine"] == "indextts"
        status, body = call("POST", "/synthesize", _payload(tmp_path))
        assert status == 200 and body["sample_rate"] == 22050
    finally:
        server.shutdown()
