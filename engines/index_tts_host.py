#!/usr/bin/env python3
"""HTTP host for IndexTTS-2.5 narration (speech only).

Runs *inside the IndexTTS venv* (torch lives there, never in the core env),
following the qwen precedent (`engines/qwen_host.py`): stdlib-only HTTP side,
one process and one model behind the supervisor's flock, explicit
up -> warm -> render -> down lifecycle with **no auto-reap default** — an
idle host stays up until the operator says `down` (or the supervisor kills a
wedged host through its pidfd+token path and respawns once per job).

Contract (all JSON), from `docs/index-tts-host.md`:

    GET  /health      -> capability block (sample_rate 22050, emotion,
                         cloning, advisory min VRAM, languages, self-reported
                         free VRAM, low-VRAM mode)
    POST /warm        -> {"loaded": ["speech"]}   (loads weights once)
    POST /synthesize  -> {"duration": <s>, "sample_rate": 22050}
    POST /design      -> 405 (voice design is Ming's job; two-engine split)
    POST /shutdown    -> {"status": "stopping"}

`/synthesize` is an **allowlist**: the eight fields of
`index_tts_mapping.SYNTHESIZE_FIELDS` plus `out_path` (qwen-host rule: the
host writes the wav where the vetted client says). Unknown keys, missing
required fields and out-of-range values are a loud 400 naming the offender —
never silently ignored or repaired. This validation is duplicated here on
purpose: the host must run in the model venv, which does not have the
voice-forge package installed. Unit tests pin the two copies to the same
contract.

Engine translation (measured in the channel-studio prototype, 2026-12):

* cloning takes ONLY the reference wav (`spk_audio_prompt`); there is no
  transcript argument in v2.5, so `ref_transcript` is accepted for payload
  homogeneity and ignored.
* a non-zero `emo_vector` (order: happy, angry, sad, afraid, disgusted,
  melancholic, surprised, calm) is passed with `emo_alpha`; an all-zero
  vector means neutral and is *omitted* — upstream turns a zero vector into
  a zero emotion embedding, which is not the neutral path the prototype
  measured.
* `emo_text` takes the engine's text-emotion path (`use_emo_text=True`) and
  takes precedence over the vector; it requires the QwenEmotion model.
  That model is **off by default** (`VF_INDEXTTS_USE_QWEN_EMO=1` to load
  it): the prototype measured 6.3 GiB without it, and the first wired host
  run (2026-12-14) OOM'd at inference on this 8 GB card with it loaded.
  With it off, an `emo_text` request is a loud 400, never a silent drop.
* `duration_factor` is passed through (0.5..2.0): upstream resizes the
  mel uniformly after GPT — a uniform stretch, not a pace model.
* low-VRAM mode (total VRAM < 10 GB, upstream's own rule) splits text
  longer than 40 chars at punctuation and joins segments with 200 ms
  silences; that segmentation is observable in pause structure, so
  `/health` reports it. Measured on this 8 GB card (2026-12-15,
  channel-studio `music-voice-fixes-v4` T1/T2): the v3 episode takes
  carried 21 such joins — every segment rendered and prosody-reset
  independently, its tail pad plus the inserted 200 ms inflating
  mid-sentence pauses to 0.4-1.9 s (the operator's "voice sounds cut"),
  while full-line inference of the longest line (146 chars) peaked at
  6982 MiB sampled total. So for texts up to `FULL_LINE_MAX_CHARS` the
  host renders the line in one inference (`low_vram` cleared for the
  call, restored after); longer texts keep upstream segmentation.
  Upstream's own 120-token segment budget still guards very long
  inputs on the non-low-VRAM path.
* there is no seed argument in the API; like the prototype, the caller sets
  the torch seed (1986) before each inference for reproducibility.

Device: bf16 on CUDA (`cuda:0`) when available; CPU fallback is allowed and
reported honestly in `/health` (slow, `low_vram` false). Weights default to
`<repo>/models/IndexTTS-2.5` (absolute, derived from this file's location —
never cwd-dependent), overridable with `VOICEFORGE_INDEXTTS_MODEL`. The
upstream clone defaults to `<repo>/engines/index-tts/index-tts`,
overridable with `VF_INDEXTTS_SRC`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL_DIR = REPO_ROOT / "models" / "IndexTTS-2.5"
DEFAULT_SRC_DIR = REPO_ROOT / "engines" / "index-tts" / "index-tts"

SAMPLE_RATE = 22050
# Advisory floor, honestly stated: the prototype sampled 6603 MiB used total
# on the 8 GB RTX 4060 Laptop (≈6.3 GiB for the engine over the desktop
# baseline). 6.0 is a floor for advice, not a guarantee of headroom.
MIN_VRAM_GB = 6.0
LANGUAGES = ["es", "en", "zh", "ja", "yue", "ko"]
SEED = 1986
# Lines up to this many characters render in ONE inference even on a
# low-VRAM card (see module docstring): measured peak 6982 MiB sampled
# total for a 146-char line on the 8 GB RTX 4060 Laptop, and a 285-char
# synthetic line still fit — but that length re-enters upstream's
# 120-token segmentation, so the threshold stays at roughly twice the
# longest measured episode line, well below token-split territory.
FULL_LINE_MAX_CHARS = 240

AXIS_ORDER = (
    "happy", "angry", "sad", "afraid",
    "disgusted", "melancholic", "surprised", "calm",
)

# The spec allowlist (mirrors index_tts_mapping.SYNTHESIZE_FIELDS) plus the
# qwen-host `out_path` rule.
SYNTHESIZE_FIELDS = frozenset(
    {
        "text", "ref_audio", "ref_transcript", "language",
        "emo_vector", "emo_alpha", "emo_text", "duration_factor",
        "out_path",
    }
)
_REQUIRED_FIELDS = ("text", "ref_audio", "out_path")

_LANGUAGE_CODES = {
    "spanish": "ES", "español": "ES", "espanol": "ES", "castilian": "ES", "es": "ES",
    "english": "EN", "en": "EN",
    "chinese": "ZH", "mandarin": "ZH", "zh": "ZH",
    "japanese": "JA", "ja": "JA",
    "korean": "KO", "ko": "KO",
    "cantonese": "YUE", "yue": "YUE",
}
DEFAULT_LANGUAGE = "ES"


class ContractError(ValueError):
    """A caller contract violation: the HTTP layer answers 400, never 500."""


def redact(text: object) -> str:
    """Strip boot-token values and bound error text before it leaves the host."""
    out = str(text)
    for var in ("VOICEFORGE_SERVER_TOKEN", "VF_BOOT_TOKEN"):
        value = os.environ.get(var)
        if value:
            out = out.replace(value, "***")
    return out[:500]


def _number(field: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError(f"{field} must be a number")
    return float(value)


def validate_synthesize_payload(payload: dict) -> dict:
    """Host boundary check. Mirrors the client mapping's validator, plus out_path."""
    if not isinstance(payload, dict):
        raise ContractError("synthesize payload must be a JSON object")
    unknown = sorted(set(payload) - SYNTHESIZE_FIELDS)
    if unknown:
        allowed = ", ".join(sorted(SYNTHESIZE_FIELDS))
        raise ContractError(
            f"unknown synthesize field(s): {', '.join(unknown)}; allowed: {allowed}"
        )
    for field in _REQUIRED_FIELDS:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ContractError(f"synthesize field {field!r} is required and must be a string")

    checked = dict(payload)
    # ref_transcript is accepted for homogeneity and ignored (no such
    # argument exists upstream); a null is dropped, a non-string refused.
    transcript = checked.pop("ref_transcript", None)
    if transcript is not None and not isinstance(transcript, str):
        raise ContractError("ref_transcript must be a string when present")
    for field in ("language", "emo_text"):
        if field in checked and checked[field] is not None and not isinstance(checked[field], str):
            raise ContractError(f"{field} must be a string when present")
        if checked.get(field) is None:
            checked.pop(field, None)
    if "emo_vector" in checked:
        vector = checked["emo_vector"]
        if isinstance(vector, (str, bytes)) or not isinstance(vector, (list, tuple)):
            raise ContractError("emo_vector must be a sequence of 8 numbers")
        values = [_number("emo_vector", v) for v in vector]
        if len(values) != len(AXIS_ORDER) or any(not 0.0 <= v <= 1.0 for v in values):
            raise ContractError(
                f"emo_vector must be {len(AXIS_ORDER)} numbers within 0..1 "
                f"(order: {', '.join(AXIS_ORDER)})"
            )
        checked["emo_vector"] = values
    if "emo_alpha" in checked:
        alpha = _number("emo_alpha", checked["emo_alpha"])
        if not 0.0 <= alpha <= 1.0:
            raise ContractError("emo_alpha must be within 0..1")
        checked["emo_alpha"] = alpha
    if "duration_factor" in checked:
        factor = _number("duration_factor", checked["duration_factor"])
        if not 0.5 <= factor <= 2.0:
            raise ContractError("duration_factor must be within 0.5..2.0")
        checked["duration_factor"] = factor
    return checked


def language_code(label: str | None) -> str:
    if not label:
        return DEFAULT_LANGUAGE
    code = _LANGUAGE_CODES.get(str(label).strip().lower())
    if code is None:
        raise ContractError(
            f"unsupported language {label!r}; supported: {', '.join(LANGUAGES)}"
        )
    return code


def build_infer_kwargs(payload: dict, *, use_qwen_emo: bool = False) -> dict:
    """Checked payload -> upstream `IndexTTS2.infer` kwargs (pure, testable)."""
    kwargs = {
        "spk_audio_prompt": payload["ref_audio"],
        "text": payload["text"],
        "output_path": payload["out_path"],
        "lang": language_code(payload.get("language")),
        "duration_factor": float(payload.get("duration_factor", 1.0)),
    }
    emo_text = payload.get("emo_text")
    if emo_text:
        if not use_qwen_emo:
            raise ContractError(
                "emo_text needs the text-emotion model, which this host was "
                "started without (VF_INDEXTTS_USE_QWEN_EMO=0); drop the hint "
                "or restart with it enabled"
            )
        kwargs["use_emo_text"] = True
        kwargs["emo_text"] = emo_text
        kwargs["emo_alpha"] = float(payload.get("emo_alpha", 0.6))
        return kwargs
    vector = payload.get("emo_vector")
    if vector and any(float(v) != 0.0 for v in vector):
        kwargs["emo_vector"] = [float(v) for v in vector]
        kwargs["emo_alpha"] = float(payload.get("emo_alpha", 0.6))
    # All-zero/absent vector: neutral. Omit both kwargs so upstream takes
    # the prototype's measured neutral path (see module docstring).
    return kwargs


def _wav_info(path: Path) -> tuple[float, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        seconds = handle.getnframes() / float(rate) if rate else 0.0
    return seconds, int(rate)


def _seed_everything() -> None:
    """The API has no seed knob; the prototype sets torch's seed per call."""
    try:
        import torch
    except Exception:  # noqa: BLE001 - a fake/minimal env must not fail a render
        return
    torch.manual_seed(SEED)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(SEED)


class Host:
    def __init__(
        self,
        *,
        model_dir: Path | None = None,
        src_dir: Path | None = None,
        loader=None,
        device: str | None = None,
        use_qwen_emo: bool | None = None,
    ) -> None:
        self._model_dir = Path(
            model_dir
            or os.getenv("VOICEFORGE_INDEXTTS_MODEL")
            or os.getenv("VF_INDEXTTS_MODEL_DIR")
            or DEFAULT_MODEL_DIR
        )
        self._src_dir = Path(src_dir or os.getenv("VF_INDEXTTS_SRC") or DEFAULT_SRC_DIR)
        self._loader = loader
        self._device_override = device
        if use_qwen_emo is None:
            raw = os.getenv("VF_INDEXTTS_USE_QWEN_EMO", "0").strip().lower()
            use_qwen_emo = raw in ("1", "true", "yes", "on")
        self._use_qwen_emo = use_qwen_emo
        self._model = None
        self._device: str | None = device
        self._lock = threading.Lock()

    # ── model loading (lazy: /health never loads; /warm or first use does)
    def _real_load(self):
        if not (self._model_dir / "config.yaml").is_file():
            raise RuntimeError(
                f"IndexTTS-2.5 weights not found at {self._model_dir} "
                "(config.yaml missing); set VOICEFORGE_INDEXTTS_MODEL"
            )
        if not self._src_dir.is_dir():
            raise RuntimeError(
                f"upstream IndexTTS clone not found at {self._src_dir}; "
                "set VF_INDEXTTS_SRC"
            )
        os.environ.setdefault("USE_MODELSCOPE", "false")
        sys.path.insert(0, str(self._src_dir))

        import torch
        from indextts.infer_v2_5 import IndexTTS2

        device = self._device or ("cuda:0" if torch.cuda.is_available() else "cpu")
        self._device = device
        return IndexTTS2(
            cfg_path=str(self._model_dir / "config.yaml"),
            model_dir=str(self._model_dir),
            use_bf16=device.startswith("cuda"),
            device=device,
            use_qwen_emo=self._use_qwen_emo,
        )

    def _load(self):
        if self._model is None:
            self._model = self._loader() if self._loader is not None else self._real_load()
        return self._model

    # ── operations ──────────────────────────────────────────────────────
    def warm(self, modes: list[str]) -> dict:
        if not isinstance(modes, list) or not all(isinstance(m, str) for m in modes):
            raise ContractError("warm modes must be a list of strings")
        unknown = sorted(set(modes) - {"speech", "design"})
        if unknown:
            raise ContractError(f"unknown warm mode(s): {', '.join(unknown)}")
        with self._lock:
            self._load()
        result: dict = {"loaded": ["speech"]}
        if "design" in modes:
            result["ignored_modes"] = ["design"]
        return result

    def synthesize(self, payload: dict) -> dict:
        checked = validate_synthesize_payload(payload)
        kwargs = build_infer_kwargs(checked, use_qwen_emo=self._use_qwen_emo)
        out_path = Path(checked["out_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            model = self._load()
            _seed_everything()
            # Full-line rendering for ordinary narration lines (see the
            # measured note at FULL_LINE_MAX_CHARS): clearing low_vram
            # for this call only keeps upstream's >40-char punctuation
            # segmentation — and its prosody resets — out of the take.
            restore_low_vram = bool(
                getattr(model, "low_vram", False)
                and len(checked["text"]) <= FULL_LINE_MAX_CHARS
            )
            if restore_low_vram:
                model.low_vram = False
            try:
                model.infer(**kwargs)
            finally:
                if restore_low_vram:
                    model.low_vram = True
        if not out_path.is_file():
            raise RuntimeError(f"the engine produced no audio at {out_path}")
        duration, rate = _wav_info(out_path)
        return {"duration": duration, "sample_rate": rate}

    def status(self) -> dict:
        device = self._device_override or self._device
        vram_free_gb: float | None = None
        total_gb: float | None = None
        if device is None or device.startswith("cuda"):
            try:
                import torch

                if torch.cuda.is_available():
                    device = device or "cuda:0"
                    free, total = torch.cuda.mem_get_info(0)
                    vram_free_gb = free / 2**30
                    total_gb = total / 2**30
            except Exception:  # noqa: BLE001 - health must never fail on a probe
                pass
        device = device or "cpu"
        loaded_low_vram = getattr(self._model, "low_vram", None) if self._model else None
        if loaded_low_vram is not None:
            low_vram = bool(loaded_low_vram)
        elif device.startswith("cuda") and total_gb is not None:
            low_vram = total_gb < 10.0
        else:
            low_vram = False
        return {
            "status": "up",
            "engine": "indextts",
            "models": {"speech": self._model is not None},
            "device": "cuda" if device.startswith("cuda") else device,
            "sample_rate": SAMPLE_RATE,
            "supports_emotion": True,
            "supports_cloning": True,
            "min_vram_gb": MIN_VRAM_GB,
            "languages": list(LANGUAGES),
            "low_vram": low_vram,
            "full_line_max_chars": FULL_LINE_MAX_CHARS,
            "vram_free_gb": vram_free_gb,
        }


HOST = Host()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:  # keep the log readable; never log payloads
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, HOST.status())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid json"})
            return
        if not isinstance(payload, dict):
            self._send(400, {"error": "request body must be a JSON object"})
            return

        try:
            if self.path == "/warm":
                unknown = sorted(set(payload) - {"modes"})
                if unknown:
                    raise ContractError(f"unknown warm field(s): {', '.join(unknown)}")
                self._send(200, HOST.warm(payload.get("modes") or ["speech"]))
            elif self.path == "/design":
                self._send(405, {
                    "error": "speech only: voice design is Ming's job "
                             "(two-engine split); this host does not design voices"
                })
            elif self.path == "/synthesize":
                self._send(200, HOST.synthesize(payload))
            elif self.path == "/shutdown":
                self._send(200, {"status": "stopping"})
                threading.Thread(target=lambda: (time.sleep(0.2), os._exit(0)), daemon=True).start()
            else:
                self._send(404, {"error": "not found"})
        except ContractError as exc:
            self._send(400, {"error": redact(exc)})
        except Exception as exc:  # noqa: BLE001 - the client needs the reason, redacted
            self._send(500, {"error": redact(f"{type(exc).__name__}: {exc}")})


def _acquire_singleton() -> object:
    """Take the OS lock that makes a second host impossible (exit 3 = taken)."""
    import fcntl

    path = Path(os.environ.get("VF_LOCK_PATH", "out/engine.lock"))
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another voice-forge host already holds the lock; refusing to start", file=sys.stderr, flush=True)
        raise SystemExit(3)
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8710)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    _lock = _acquire_singleton()  # noqa: F841 - held for the process lifetime
    print(f"voice-forge IndexTTS host on http://{args.host}:{args.port}", flush=True)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
