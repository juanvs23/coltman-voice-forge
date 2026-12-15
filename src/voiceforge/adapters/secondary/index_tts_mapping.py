"""IndexTTS host mapping: domain direction -> host synthesize fields.

Pure functions, no model and no I/O: this is the client side of the contract
in ``docs/index-tts-host.md``. The future HTTP host consumes exactly the
fields built here and rejects anything else (``validate_synthesize_payload``).

Mapping, measured against the real engine in the channel-studio prototype
(2026-12): the eight domain axes become an ``emo_vector`` in the fixed order
below; ``intensity`` becomes ``emo_alpha``; a free-text ``hint`` becomes
``emo_text`` (the engine's text-emotion path); ``speed`` becomes
``duration_factor = 1/speed`` clamped to 0.5..2.0. IndexTTS-2.5 cloning takes
only the reference wav — there is no transcript argument — so
``ref_transcript`` is carried for payload homogeneity and ignored by the host.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from ...domain.errors import ValidationError
from ...domain.models import Emotion, EmotionAxis

# The host's emo_vector order. It happens to match EmotionAxis declaration
# order, but it is pinned here: if the enum ever grows, this contract does not
# silently move.
AXIS_ORDER = (
    "happy",
    "angry",
    "sad",
    "afraid",
    "disgusted",
    "melancholic",
    "surprised",
    "calm",
)

SYNTHESIZE_FIELDS = frozenset(
    {
        "text",
        "ref_audio",
        "ref_transcript",
        "language",
        "emo_vector",
        "emo_alpha",
        "emo_text",
        "duration_factor",
    }
)

_REQUIRED_FIELDS = ("text", "ref_audio")


def _axis_name(axis: object) -> str:
    if isinstance(axis, EmotionAxis):
        return axis.value
    return str(axis)


def emo_vector(axes: Mapping[EmotionAxis | str, float] | None) -> list[float]:
    """The eight axes as a fixed-order vector; missing axes are 0, values clamp to 0..1."""

    vector = [0.0] * len(AXIS_ORDER)
    for axis, value in (axes or {}).items():
        name = _axis_name(axis)
        if name not in AXIS_ORDER:
            raise ValidationError(
                f"unknown emotion axis {name!r}; allowed: {', '.join(AXIS_ORDER)}"
            )
        vector[AXIS_ORDER.index(name)] = max(0.0, min(1.0, float(value)))
    return vector


def emo_alpha(intensity: float) -> float:
    """Global strength for the host, clamped to its 0..1 range."""

    return max(0.0, min(1.0, float(intensity)))


def duration_factor(speed: float) -> float:
    """``1/speed`` clamped to the host's 0.5..2.0 range (2.0 is twice as slow)."""

    speed = float(speed)
    if speed <= 0:
        raise ValidationError("speed must be positive to map to a duration_factor")
    return max(0.5, min(2.0, 1.0 / speed))


def build_synthesize_fields(
    *,
    text: str,
    ref_audio: str,
    ref_transcript: str | None = None,
    emotion: Emotion | None = None,
    speed: float = 1.0,
    language: str | None = None,
) -> dict:
    """The exact ``/synthesize`` payload for one line. Nothing else is sent."""

    if not text or not text.strip():
        raise ValidationError("a synthesize payload needs text")
    if not ref_audio or not str(ref_audio).strip():
        raise ValidationError("a synthesize payload needs a reference audio path")
    emotion = emotion or Emotion()
    payload: dict = {
        "text": text,
        "ref_audio": str(ref_audio),
        "emo_vector": emo_vector(emotion.axes),
        "emo_alpha": emo_alpha(emotion.intensity),
        "duration_factor": duration_factor(speed),
    }
    if emotion.hint:
        payload["emo_text"] = emotion.hint
    if ref_transcript:
        payload["ref_transcript"] = ref_transcript
    if language:
        payload["language"] = language
    return payload


def validate_synthesize_payload(payload: Mapping[str, object]) -> dict:
    """The host's boundary check: unknown keys and out-of-range values are refused.

    Returns a plain ``dict`` copy of a valid payload. The client-side mapping
    above clamps; at the host boundary a value outside the contract is a bug
    in the caller and is rejected loudly instead of being silently repaired.
    """

    unknown = sorted(set(payload) - SYNTHESIZE_FIELDS)
    if unknown:
        allowed = ", ".join(sorted(SYNTHESIZE_FIELDS))
        raise ValidationError(
            f"unknown synthesize field(s): {', '.join(unknown)}; allowed: {allowed}"
        )
    for field in _REQUIRED_FIELDS:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"synthesize field {field!r} is required and must be a string")

    checked = dict(payload)
    if "emo_vector" in checked:
        vector = checked["emo_vector"]
        if not isinstance(vector, Sequence) or isinstance(vector, (str, bytes)):
            raise ValidationError("emo_vector must be a sequence of 8 numbers")
        values = [float(v) for v in vector]
        if len(values) != len(AXIS_ORDER) or any(not 0.0 <= v <= 1.0 for v in values):
            raise ValidationError(
                f"emo_vector must be {len(AXIS_ORDER)} numbers within 0..1 "
                f"(order: {', '.join(AXIS_ORDER)})"
            )
        checked["emo_vector"] = values
    if "emo_alpha" in checked and not 0.0 <= float(checked["emo_alpha"]) <= 1.0:  # type: ignore[arg-type]
        raise ValidationError("emo_alpha must be within 0..1")
    if "duration_factor" in checked and not 0.5 <= float(checked["duration_factor"]) <= 2.0:  # type: ignore[arg-type]
        raise ValidationError("duration_factor must be within 0.5..2.0")
    return checked
