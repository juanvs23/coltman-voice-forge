"""HTTP client for the IndexTTS-2.5 host (`engines/index_tts_host.py`).

Speech only, by the two-engine decision: this adapter narrates catalog
voices and refuses voice design loudly (the host answers 405 to `/design`;
voice creation stays Ming's job). Domain emotion and speed become host
fields through the pure `index_tts_mapping` — axes -> `emo_vector`,
intensity -> `emo_alpha`, hint -> `emo_text`, speed -> `duration_factor` —
and are validated at this boundary before anything is sent, so a contract
bug fails here with the mapping's message instead of reaching the GPU.

Wedge handling (spec: at most one respawn per render job): a synthesize
that fails on transport — connect refused, timeout, host died mid-job — is
retried exactly once after the supervisor kills *its own* wedged host
(pidfd+boot-token path in `EngineSupervisor.down(force=True)`) and brings a
fresh one up through the normal `up` (which refuses a second instance, so a
missed kill fails loudly instead of doubling VRAM pressure). A 400 contract
answer is never respawned: resending nonsense to a fresh host is nonsense.
The once-only latch resets on the next successful synthesis, so a later
render job gets its own single respawn.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence

import httpx

from ...domain.errors import EngineUnavailable
from ...domain.models import DesignCandidate, Emotion, Voice, VoiceBrief
from .index_tts_mapping import build_synthesize_fields, validate_synthesize_payload

# Per-operation client timeouts from docs/index-tts-host.md.
HEALTH_TIMEOUT_S = 5.0
WARM_TIMEOUT_S = 180.0
SYNTHESIZE_TIMEOUT_S = 900.0
SHUTDOWN_TIMEOUT_S = 5.0


class _HostHttpError(EngineUnavailable):
    """EngineUnavailable carrying the host's HTTP status, when it answered."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class IndexTTSHttpEngine:
    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        supervisor=None,
        respawn: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._supervisor = supervisor
        self._respawn_enabled = respawn
        self._respawn_used = False

    # ── ports ───────────────────────────────────────────────────────────
    def design(self, brief: VoiceBrief) -> Sequence[DesignCandidate]:
        raise EngineUnavailable(
            "the IndexTTS-2.5 host is speech-only and does not design voices "
            "(405 on /design); voice creation is Ming's job — select the "
            "audiocpp or qwen adapter to design"
        )

    def synthesize(
        self,
        *,
        text: str,
        voice: Voice,
        emotion: Emotion,
        speed: float,
        out_path: Path,
    ) -> float:
        payload = build_synthesize_fields(
            text=text,
            ref_audio=str(voice.ref_audio),
            ref_transcript=voice.ref_transcript,
            emotion=emotion,
            speed=speed,
            language=voice.language,
        )
        validate_synthesize_payload(payload)
        payload["out_path"] = str(out_path)
        try:
            data = self._post("/synthesize", payload, timeout=SYNTHESIZE_TIMEOUT_S)
        except EngineUnavailable as exc:
            # A wedge is a transport failure (no status); a 400 contract
            # answer carries its status and is never respawned.
            if getattr(exc, "status_code", None) == 400 or self._respawn_used or not self._respawn_enabled or self._supervisor is None:
                raise
            self._respawn_used = True
            try:
                self._supervisor.down(force=True)
                self._supervisor.up()
                self._supervisor.warm(["speech"])
                data = self._post("/synthesize", payload, timeout=SYNTHESIZE_TIMEOUT_S)
            except EngineUnavailable as respawn_exc:
                raise EngineUnavailable(
                    f"IndexTTS host wedged mid-job and the single respawn "
                    f"failed: {respawn_exc}"
                ) from respawn_exc
        self._respawn_used = False
        return float(data.get("duration", 0.0))

    # ── diagnostics ─────────────────────────────────────────────────────
    def health(self) -> Mapping[str, object]:
        return self._request("GET", "/health", timeout=HEALTH_TIMEOUT_S)

    def warm(self, modes: Sequence[str] | None = None) -> Mapping[str, object]:
        return self._post("/warm", {"modes": list(modes or ["speech"])}, timeout=WARM_TIMEOUT_S)

    def shutdown(self) -> Mapping[str, object]:
        return self._post("/shutdown", {}, timeout=SHUTDOWN_TIMEOUT_S)

    # ── internals ───────────────────────────────────────────────────────
    def _post(self, path: str, payload: Mapping[str, object], *, timeout: float) -> Mapping[str, object]:
        return self._request("POST", path, json=dict(payload), timeout=timeout)

    def _request(self, method: str, path: str, **kwargs) -> Mapping[str, object]:
        timeout = kwargs.pop("timeout", SYNTHESIZE_TIMEOUT_S)
        try:
            with httpx.Client(
                base_url=self.base_url, timeout=timeout, transport=self._transport
            ) as client:
                response = client.request(method, path, **kwargs)
                if response.is_success:
                    return response.json()
                raise _HostHttpError(
                    f"IndexTTS host at {self.base_url} answered {path} with "
                    f"{response.status_code}: {response.text[:300].strip()}",
                    status_code=response.status_code,
                )
        except httpx.HTTPError as exc:
            raise _HostHttpError(
                f"IndexTTS host at {self.base_url} did not answer {path}: {exc}"
            ) from exc
