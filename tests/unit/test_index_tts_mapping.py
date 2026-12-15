"""IndexTTS mapping: domain emotion/speed -> host synthesize fields.

Pure functions only — no model load, no weights touched (the host itself is
spec-only, see ``docs/index-tts-host.md``). The expected values are the
contract: axis order, clamps, and unknown-field rejection.
"""

from __future__ import annotations

import pytest

from voiceforge.adapters.secondary.index_tts_mapping import (
    AXIS_ORDER,
    build_synthesize_fields,
    duration_factor,
    emo_alpha,
    emo_vector,
    validate_synthesize_payload,
)
from voiceforge.domain.errors import ValidationError
from voiceforge.domain.models import Emotion, EmotionAxis


def test_the_vector_order_is_the_pinned_eight() -> None:
    assert AXIS_ORDER == (
        "happy", "angry", "sad", "afraid",
        "disgusted", "melancholic", "surprised", "calm",
    )


def test_axes_map_to_vector_positions_and_missing_axes_are_zero() -> None:
    vector = emo_vector({"angry": 0.7, EmotionAxis.CALM: 0.2})
    assert vector == [0.0, 0.7, 0.0, 0.0, 0.0, 0.0, 0.0, 0.2]


def test_axis_values_clamp_to_the_unit_range() -> None:
    assert emo_vector({"happy": 1.7, "sad": -0.5}) == [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


def test_an_unknown_axis_is_refused_by_name() -> None:
    with pytest.raises(ValidationError, match="unknown emotion axis 'furious'"):
        emo_vector({"furious": 0.5})


def test_intensity_maps_to_a_clamped_alpha() -> None:
    assert emo_alpha(0.6) == 0.6
    assert emo_alpha(1.7) == 1.0
    assert emo_alpha(-1.0) == 0.0


def test_speed_maps_to_an_inverse_duration_factor_clamped() -> None:
    assert duration_factor(1.0) == 1.0
    assert duration_factor(2.0) == 0.5
    assert duration_factor(0.5) == 2.0
    assert duration_factor(4.0) == 0.5, "clamped, not 0.25"
    assert duration_factor(0.25) == 2.0, "clamped, not 4.0"


def test_a_non_positive_speed_has_no_duration_factor() -> None:
    with pytest.raises(ValidationError, match="speed must be positive"):
        duration_factor(0)


def test_build_payload_carries_vector_alpha_and_hint() -> None:
    payload = build_synthesize_fields(
        text="Hola.",
        ref_audio="catalog/x/ref.wav",
        emotion=Emotion(axes={EmotionAxis.AFRAID: 0.8}, intensity=0.9, hint="con miedo"),
        speed=0.8,
    )

    assert payload["emo_vector"][3] == 0.8
    assert payload["emo_alpha"] == 0.9
    assert payload["emo_text"] == "con miedo"
    assert payload["duration_factor"] == 1.25
    assert "speed" not in payload, "speed is mapped client-side, never sent"


def test_build_payload_omits_absent_optionals() -> None:
    payload = build_synthesize_fields(text="Hola.", ref_audio="ref.wav")
    assert "emo_text" not in payload
    assert "ref_transcript" not in payload
    assert "language" not in payload
    assert payload["emo_vector"] == [0.0] * 8
    assert payload["duration_factor"] == 1.0


def test_build_payload_refuses_empty_text_or_reference() -> None:
    with pytest.raises(ValidationError):
        build_synthesize_fields(text="  ", ref_audio="ref.wav")
    with pytest.raises(ValidationError):
        build_synthesize_fields(text="Hola.", ref_audio="")


def test_the_host_boundary_rejects_unknown_keys_loudly() -> None:
    payload = build_synthesize_fields(text="Hola.", ref_audio="ref.wav")
    payload["seed"] = 42
    with pytest.raises(ValidationError, match=r"unknown synthesize field\(s\): seed"):
        validate_synthesize_payload(payload)


def test_the_host_boundary_rejects_out_of_contract_values() -> None:
    base = {"text": "Hola.", "ref_audio": "ref.wav"}
    with pytest.raises(ValidationError, match="emo_vector must be 8 numbers"):
        validate_synthesize_payload({**base, "emo_vector": [0.0] * 7})
    with pytest.raises(ValidationError, match="emo_alpha"):
        validate_synthesize_payload({**base, "emo_alpha": 1.5})
    with pytest.raises(ValidationError, match="duration_factor"):
        validate_synthesize_payload({**base, "duration_factor": 3.0})
    with pytest.raises(ValidationError, match="ref_audio"):
        validate_synthesize_payload({"text": "Hola."})


def test_a_built_payload_passes_the_boundary_unchanged() -> None:
    payload = build_synthesize_fields(
        text="Hola.",
        ref_audio="ref.wav",
        ref_transcript="Hola, soy yo.",
        emotion=Emotion(axes={EmotionAxis.HAPPY: 0.5}, intensity=0.4, hint="alegre"),
        speed=1.2,
        language="Spanish",
    )
    assert validate_synthesize_payload(payload) == payload
