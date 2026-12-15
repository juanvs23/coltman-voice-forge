"""``voice-forge doctor``: read-only diagnostics over the engines table.

The table (``engines.yaml`` at the repo root, overridable with
``VOICEFORGE_ENGINES_FILE``) is data; this module turns it into truthful
availability lines. Rules it never breaks:

* **Planned and unwired engines are never reported available**, even when
  their weights happen to be on disk. CosyVoice3 is ``unwired``; IndexTTS-2.5
  became ``available`` only when its HTTP host landed
  (``docs/index-tts-host.md``), and its row now turns on the host script,
  like qwen's — weights alone still prove nothing.
* VRAM floors are **advisory**: host total vs floor is printed as advice,
  never as a pass/fail gate, and an unprobeable GPU is reported as unknown.
* **Read-only**: filesystem existence checks and one ``nvidia-smi`` query.
  No host is started, no model is loaded, nothing is downloaded.
* The would-be narrator comes from the existing ``Settings.narrator_engine``
  selection (plus the adapter), so the doctor can never disagree with what a
  render would actually use. The table is not shared with that selection:
  keeping ``config.py`` env/file based is deliberate (see the table header).
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

import yaml

from ...domain.errors import VoiceForgeError

REQUIRED_FIELDS = (
    "id",
    "role",
    "display_name",
    "model_env",
    "model_default",
    "min_vram_gb",
    "supports_emotion",
    "supports_cloning",
    "isolation",
    "install_hint",
    "setup_snippet",
)

Runner = Callable[[Sequence[str]], tuple[int, str]]


@dataclass(frozen=True)
class EngineEntry:
    id: str
    role: str
    display_name: str
    model_env: str
    model_default: str
    min_vram_gb: float
    supports_emotion: bool
    supports_cloning: bool
    isolation: str
    install_hint: str
    setup_snippet: str
    host_script: str | None = None
    status: str | None = None


@dataclass(frozen=True)
class VramReport:
    total_mib: int
    free_mib: int

    @property
    def total_gb(self) -> float:
        return self.total_mib / 1024


def load_engines(path: Path) -> list[EngineEntry]:
    """Parse and validate the engines table; a malformed table is an error, not a guess."""

    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise VoiceForgeError(f"cannot read the engines table at {path}: {exc}") from exc
    raw = (data or {}).get("engines") if isinstance(data, Mapping) else None
    if not isinstance(raw, list) or not raw:
        raise VoiceForgeError(f"the engines table at {path} has no non-empty 'engines' list")

    entries: list[EngineEntry] = []
    seen: set[str] = set()
    for position, item in enumerate(raw, start=1):
        if not isinstance(item, Mapping):
            raise VoiceForgeError(f"engine entry {position} in {path} must be a mapping")
        missing = [field for field in REQUIRED_FIELDS if field not in item]
        if missing:
            raise VoiceForgeError(
                f"engine entry {position} in {path} is missing: {', '.join(missing)}"
            )
        entry = EngineEntry(
            id=str(item["id"]),
            role=str(item["role"]),
            display_name=str(item["display_name"]),
            model_env=str(item["model_env"]),
            model_default=str(item["model_default"]),
            min_vram_gb=float(item["min_vram_gb"]),
            supports_emotion=bool(item["supports_emotion"]),
            supports_cloning=bool(item["supports_cloning"]),
            isolation=str(item["isolation"]),
            install_hint=str(item["install_hint"]),
            setup_snippet=str(item["setup_snippet"]),
            host_script=None if item.get("host_script") is None else str(item["host_script"]),
            status=None if item.get("status") is None else str(item["status"]),
        )
        if entry.id in seen:
            raise VoiceForgeError(f"duplicate engine id {entry.id!r} in {path}")
        seen.add(entry.id)
        entries.append(entry)
    return entries


def probe_vram(runner: Runner | None = None) -> VramReport | None:
    """Total/free VRAM from one nvidia-smi query; ``None`` when unanswerable."""

    run = runner or _run_nvidia_smi
    code, out = run(
        [
            "nvidia-smi",
            "--query-gpu=memory.total,memory.free",
            "--format=csv,noheader,nounits",
        ]
    )
    if code != 0:
        return None
    try:
        total, free = (int(part) for part in out.strip().splitlines()[0].split(","))
    except (IndexError, ValueError):
        return None
    return VramReport(total_mib=total, free_mib=free)


def _run_nvidia_smi(command: Sequence[str]) -> tuple[int, str]:
    try:
        result = subprocess.run(  # noqa: S603 - fixed local query
            list(command), capture_output=True, text=True, check=False, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def _resolved_model(entry: EngineEntry, project_root: Path, environ: Mapping[str, str]) -> str:
    """Env override wins; a repo-relative default resolves under the project root."""

    override = environ.get(entry.model_env)
    if override:
        return override
    candidate = Path(entry.model_default)
    # A default is a filesystem path only when it lives under models/ or names
    # a weights file; anything else (a Hugging Face repo id like
    # "Qwen/Qwen3-TTS-...") is an identifier the host fetches, shown as-is.
    is_path = (
        not candidate.is_absolute()
        and (candidate.parts[:1] == ("models",) or candidate.suffix == ".gguf")
    )
    return str(Path(project_root) / candidate) if is_path else entry.model_default


def engine_status(
    entry: EngineEntry,
    project_root: Path,
    environ: Mapping[str, str] | None = None,
) -> dict:
    """Availability for one engine: status word, honesty-first reason, hint."""

    environ = os.environ if environ is None else environ
    model = _resolved_model(entry, project_root, environ)
    model_present = Path(model).exists()
    model_note = "weights present on disk" if model_present else "weights not found on disk"

    if entry.isolation == "http-host-planned" or entry.status == "planned":
        status = "planned"
        reason = (
            f"no host implemented yet (spec: docs/index-tts-host.md); {model_note} "
            "does not make it available"
        )
    elif entry.isolation == "none" or entry.status == "unwired":
        status = "unwired"
        reason = f"no adapter wired in voice-forge; {model_note}"
    elif entry.isolation == "http-host":
        script = Path(project_root) / entry.host_script if entry.host_script else None
        if script is not None and script.is_file():
            status = "available"
            reason = (
                f"host script present; {model_note} at {model} "
                "(weights load on first warm, from disk or download); "
                "the torch venv is not probed by doctor"
            )
        else:
            status = "missing"
            reason = f"host script not found: {script}"
    else:  # a file-backed engine (audiocpp-server and friends)
        if model_present:
            status = "available"
            via = f" via ${entry.model_env}" if environ.get(entry.model_env) else ""
            reason = f"model present at {model}{via}"
        else:
            status = "missing"
            reason = f"model not found at {model}"

    return {
        "id": entry.id,
        "role": entry.role,
        "display_name": entry.display_name,
        "status": status,
        "available": status == "available",
        "reason": reason,
        "hint": entry.install_hint,
        "setup_snippet": entry.setup_snippet,
        "model": model,
        "min_vram_gb": entry.min_vram_gb,
        "supports_emotion": entry.supports_emotion,
        "supports_cloning": entry.supports_cloning,
        "isolation": entry.isolation,
    }


def would_be_narrator(settings) -> tuple[str, str]:
    """Who would narrate under the current settings — the existing selection, read aloud."""

    if getattr(settings, "adapter", "audiocpp") == "indextts":
        return (
            "indextts",
            "VOICEFORGE_ADAPTER=indextts: the IndexTTS-2.5 HTTP host narrates "
            "(speech only; Ming designs voices)",
        )
    if getattr(settings, "adapter", "audiocpp") == "qwen":
        return "qwen", "VOICEFORGE_ADAPTER=qwen: the HTTP host both designs and narrates"
    engine = settings.narrator_engine
    if engine == "indextts":
        return (
            "indextts",
            f"VOICEFORGE_SPEECH_ENGINE={settings.speech_engine} (explicit): "
            "narration routes to the IndexTTS-2.5 HTTP host",
        )
    if settings.speech_engine in ("ming", "chatterbox"):
        return engine, f"VOICEFORGE_SPEECH_ENGINE={settings.speech_engine} (explicit)"
    reason = (
        "VOICEFORGE_SPEECH_ENGINE=auto and the chatterbox model is present"
        if engine == "chatterbox"
        else "VOICEFORGE_SPEECH_ENGINE=auto and no chatterbox model is present (ming fallback)"
    )
    return engine, reason


def build_report(
    settings,
    engines: Sequence[EngineEntry],
    vram: VramReport | None,
    project_root: Path,
    environ: Mapping[str, str] | None = None,
) -> dict:
    narrator, narrator_reason = would_be_narrator(settings)
    return {
        "vram": vram,
        "narrator": narrator,
        "narrator_reason": narrator_reason,
        "engines": [engine_status(entry, project_root, environ) for entry in engines],
    }


def _vram_advice(engine: Mapping, vram: VramReport | None) -> str:
    floor = float(engine["min_vram_gb"])
    if vram is None:
        return f"VRAM floor (advisory): >={floor:g} GB — host VRAM unknown (nvidia-smi unavailable)"
    verdict = "advisory ok" if vram.total_gb >= floor else "BELOW the advisory floor"
    return (
        f"VRAM floor (advisory): >={floor:g} GB — host total "
        f"{vram.total_gb:.2f} GiB: {verdict}"
    )


def format_report(report: Mapping) -> str:
    lines: list[str] = ["voice-forge doctor (read-only)"]
    vram: VramReport | None = report["vram"]
    if vram is None:
        lines.append("host VRAM: unknown (nvidia-smi unavailable)")
    else:
        lines.append(
            f"host VRAM: {vram.total_mib} MiB total, {vram.free_mib} MiB free (nvidia-smi)"
        )
    lines.append(f"would-be narrator: {report['narrator']} — {report['narrator_reason']}")
    lines.append("engines:")
    for engine in report["engines"]:
        emotion = "emotion" if engine["supports_emotion"] else "no-emotion-dial"
        cloning = "cloning" if engine["supports_cloning"] else "no-cloning"
        lines.append(
            f"  {engine['id']:<12} {engine['status']:<10} {engine['display_name']} "
            f"[{engine['role']}, {engine['isolation']}, {emotion}, {cloning}]"
        )
        lines.append(f"    model: {engine['model']}")
        lines.append(f"    reason: {engine['reason']}")
        lines.append(f"    {_vram_advice(engine, vram)}")
        if not engine["available"]:
            lines.append(f"    hint: {engine['hint']}")
    return "\n".join(lines)
