"""``voice-forge doctor``: the engines table read honestly.

The pinned truths: unwired engines are never "available" (weights on disk
change nothing), an HTTP host's availability turns on its host script
(IndexTTS since its host landed — weights alone still prove nothing), VRAM
floors are advisory, a missing model says where and how to get it, and the
would-be narrator is the existing ``narrator_engine`` selection read aloud —
never a second selection logic.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from voiceforge.adapters.primary.cli import main
from voiceforge.adapters.secondary.engine_doctor import (
    VramReport,
    build_report,
    engine_status,
    format_report,
    load_engines,
    probe_vram,
    would_be_narrator,
)
from voiceforge.config import PROJECT_ROOT, Settings
from voiceforge.domain.errors import VoiceForgeError

SHIPPED = PROJECT_ROOT / "engines.yaml"


def _by_id(report: dict) -> dict[str, dict]:
    return {engine["id"]: engine for engine in report["engines"]}


def test_the_shipped_table_covers_the_five_engines() -> None:
    assert [e.id for e in load_engines(SHIPPED)] == [
        "ming", "chatterbox", "qwen", "cosyvoice3", "indextts",
    ]


def test_the_table_mirrors_the_settings_defaults(monkeypatch) -> None:
    """The table is a mirror, not a second source: pin the two defaults it shares."""
    for var in ("VOICEFORGE_MODEL", "VOICEFORGE_CHATTERBOX_MODEL"):
        monkeypatch.delenv(var, raising=False)
    settings = Settings()
    entries = {e.id: e for e in load_engines(SHIPPED)}
    assert entries["ming"].model_default == str(settings.model_path.relative_to(PROJECT_ROOT))
    assert entries["chatterbox"].model_default == str(
        settings.chatterbox_model_path.relative_to(PROJECT_ROOT)
    )


def test_a_present_gguf_is_available_and_a_missing_one_names_the_path(tmp_path) -> None:
    entries = {e.id: e for e in load_engines(SHIPPED)}
    model = tmp_path / "models" / "ming3" / "ming.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"GGUF")

    # Point the shipped ming entry at the tmp tree by resolving under tmp_path.
    ming = entries["ming"]
    present = engine_status(ming, tmp_path, environ={})
    # tmp tree lacks the exact default filename, so still missing — with the path named.
    assert present["status"] == "missing"
    assert "models/ming3/ming-3.0-tts-0.5b-q8_0.gguf" in present["reason"]

    model.rename(model.parent / "ming-3.0-tts-0.5b-q8_0.gguf")
    available = engine_status(ming, tmp_path, environ={})
    assert available["status"] == "available" and available["available"]


def test_an_env_override_wins_over_the_default(tmp_path) -> None:
    ming = {e.id: e for e in load_engines(SHIPPED)}["ming"]
    elsewhere = tmp_path / "elsewhere.gguf"
    elsewhere.write_bytes(b"GGUF")
    status = engine_status(ming, tmp_path, environ={"VOICEFORGE_MODEL": str(elsewhere)})
    assert status["available"]
    assert "via $VOICEFORGE_MODEL" in status["reason"]


def test_indextts_availability_is_the_host_script_not_the_weights(tmp_path) -> None:
    indextts = {e.id: e for e in load_engines(SHIPPED)}["indextts"]
    weights = tmp_path / "models" / "IndexTTS-2.5"
    weights.mkdir(parents=True)

    # Weights on disk alone fake nothing: without the host script it is missing.
    missing = engine_status(indextts, tmp_path, environ={})
    assert missing["status"] == "missing" and not missing["available"]

    script = tmp_path / "engines" / "index_tts_host.py"
    script.parent.mkdir(parents=True)
    script.write_text("# host\n")
    status = engine_status(indextts, tmp_path, environ={})
    assert status["status"] == "available" and status["available"]
    assert status["isolation"] == "http-host"
    assert "weights present on disk" in status["reason"]


def test_cosyvoice3_is_unwired_even_with_its_gguf_present(tmp_path) -> None:
    cosy = {e.id: e for e in load_engines(SHIPPED)}["cosyvoice3"]
    gguf = tmp_path / "models" / "CosyVoice3-GGUF" / "cosyvoice3-q8_0.gguf"
    gguf.parent.mkdir(parents=True)
    gguf.write_bytes(b"GGUF")

    status = engine_status(cosy, tmp_path, environ={})
    assert status["status"] == "unwired" and not status["available"]


def test_qwen_availability_is_the_host_script_not_a_model_path(tmp_path) -> None:
    qwen = {e.id: e for e in load_engines(SHIPPED)}["qwen"]
    script = tmp_path / "engines" / "qwen_host.py"
    script.parent.mkdir(parents=True)

    assert engine_status(qwen, tmp_path, environ={})["status"] == "missing"
    script.write_text("# host\n")
    status = engine_status(qwen, tmp_path, environ={})
    assert status["status"] == "available"
    assert status["model"] == "Qwen/Qwen3-TTS-12Hz-1.7B-Base", "a repo id stays an identifier"


def test_the_vram_floor_is_advisory_against_host_total() -> None:
    def fake_runner(command):
        return 0, "8188, 7537\n"

    vram = probe_vram(fake_runner)
    assert vram == VramReport(total_mib=8188, free_mib=7537)

    ming = {e.id: e for e in load_engines(SHIPPED)}["ming"]
    report = build_report(Settings(), [ming], vram, PROJECT_ROOT, environ={})
    assert "advisory ok" in format_report(report)

    tiny = VramReport(total_mib=1024, free_mib=512)
    report = build_report(Settings(), [ming], tiny, PROJECT_ROOT, environ={})
    assert "BELOW the advisory floor" in format_report(report)


def test_an_unprobeable_gpu_is_unknown_not_zero() -> None:
    assert probe_vram(lambda command: (9, "boom")) is None
    report = build_report(
        Settings(), load_engines(SHIPPED)[:1], None, PROJECT_ROOT, environ={}
    )
    assert "host VRAM: unknown" in format_report(report)


def test_the_would_be_narrator_is_the_existing_selection(tmp_path) -> None:
    weights = tmp_path / "chatterbox.gguf"
    weights.write_bytes(b"GGUF")

    auto_present = Settings(speech_engine="auto", chatterbox_model_path=weights)
    assert would_be_narrator(auto_present)[0] == "chatterbox"
    auto_absent = Settings(speech_engine="auto", chatterbox_model_path=tmp_path / "nope.gguf")
    assert would_be_narrator(auto_absent)[0] == "ming"
    explicit = Settings(speech_engine="ming", chatterbox_model_path=weights)
    assert would_be_narrator(explicit) == ("ming", "VOICEFORGE_SPEECH_ENGINE=ming (explicit)")
    hosted = Settings(adapter="qwen")
    assert would_be_narrator(hosted)[0] == "qwen"
    hosted_index = Settings(adapter="indextts")
    assert would_be_narrator(hosted_index)[0] == "indextts"
    spoken_index = Settings(speech_engine="indextts")
    assert would_be_narrator(spoken_index)[0] == "indextts"


def test_a_malformed_table_is_refused(tmp_path) -> None:
    broken = tmp_path / "engines.yaml"
    broken.write_text(yaml.safe_dump({"engines": [{"id": "ming"}]}), encoding="utf-8")
    with pytest.raises(VoiceForgeError, match="missing"):
        load_engines(broken)


def test_doctor_cli_runs_without_a_container(tmp_path, capsys) -> None:
    table = tmp_path / "engines.yaml"
    table.write_text(SHIPPED.read_text(encoding="utf-8"), encoding="utf-8")

    code = main(["doctor", "--engines", str(table)])
    out = capsys.readouterr().out

    assert code == 0
    assert "would-be narrator:" in out
    assert "indextts     available" in out
    assert "cosyvoice3   unwired" in out
