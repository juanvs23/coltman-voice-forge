"""Wiring. The only place where concrete adapters meet the use cases."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from .adapters.secondary.audiocpp_cli import AudiocppCli, AudiocppControl
from .adapters.secondary.audiocpp_server import (
    CHATTERBOX_MODEL_ID,
    SPEECH_MODEL_ID,
    AudiocppChatterboxServer,
    AudiocppServer,
    AudiocppServerControl,
)
from .adapters.secondary.audiocpp_timbre import AudiocppTimbre
from .adapters.secondary.engine_http import HttpEngine
from .adapters.secondary.engine_process import EngineSupervisor
from .adapters.secondary.ffmpeg_assembler import FfmpegAssembler
from .adapters.secondary.ffmpeg_stretcher import FfmpegTimeStretcher
from .adapters.secondary.ffmpeg_trimmer import FfmpegSilenceTrimmer
from .adapters.secondary.ffmpeg_transformer import FfmpegTransformer
from .adapters.secondary.fs_catalog import FileCatalog
from .adapters.secondary.index_tts_http import IndexTTSHttpEngine
from .adapters.secondary.fs_job_state import FileJobState
from .adapters.secondary.runtime_builder import RuntimeBuilder
from .application.catalog_service import CatalogService
from .adapters.secondary.whisper_cli import WhisperCliTranscriber
from .application.dialogue_service import DialogueService
from .application.verify_service import VerifyService
from .application.derive_service import DeriveService
from .application.preview_service import PreviewService
from .application.queue import SerialQueue
from .config import Settings


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class Container:
    settings: Settings
    catalog: CatalogService
    dialogue: DialogueService
    engine: object  # EngineControl
    queue: SerialQueue
    runtime: RuntimeBuilder
    preview: PreviewService
    derive: DeriveService
    lines_verify: VerifyService = field(default_factory=lambda: VerifyService(None))


def _runtime_env(settings: Settings) -> dict:
    """A CUDA build linked against a local cuFFT prefix needs its .so at run time."""
    import os

    if not settings.runtime_lib_path:
        return {}
    existing = os.environ.get("LD_LIBRARY_PATH", "")
    value = str(settings.runtime_lib_path)
    return {"LD_LIBRARY_PATH": f"{value}:{existing}" if existing else value}


def build(settings: Settings | None = None) -> Container:
    settings = (settings or Settings()).normalised()

    repository = FileCatalog(settings.catalog_dir)
    # The queue announces its active job on disk before the engine is built, so
    # the engine's `busy` probe already sees cross-process work.
    work_queue = SerialQueue(state=FileJobState(settings.out_dir))
    # One converter for both acted lines and `derive --timbre`: it is a
    # one-shot process, so a shared instance holds no state and no VRAM.
    timbre = AudiocppTimbre(
        settings.runtime_bin,
        settings.timbre_model_path,
        settings.device,
        env=_runtime_env(settings),
    )

    if settings.adapter == "qwen" and settings.narrator_engine == "indextts":
        raise ValueError(
            "conflicting engine selection: VOICEFORGE_ADAPTER=qwen narrates through "
            "the qwen host, but VOICEFORGE_SPEECH_ENGINE selects indextts; unset one"
        )
    if settings.adapter == "indextts" or settings.narrator_engine == "indextts":
        # IndexTTS-2.5 (two-engine end state): Ming creates voices, this host
        # narrates them. Speech only — `design` on this adapter fails loudly.
        supervisor = EngineSupervisor(
            python_exe=settings.indextts_python,
            script=settings.indextts_script,
            base_url=settings.engine_url,
            log_path=settings.out_dir / "indextts-engine.log",
            pid_path=settings.out_dir / "indextts-engine.pid",
            lock_path=settings.out_dir / "indextts-engine.lock",
            busy=lambda: bool(work_queue.snapshot()["busy"]),
            env={"VOICEFORGE_INDEXTTS_MODEL": str(settings.indextts_model_dir)},
        )
        http_engine = IndexTTSHttpEngine(settings.engine_url, supervisor=supervisor)
        designer = synthesizer = http_engine
        engine = supervisor
    elif settings.adapter == "audiocpp" and settings.transport == "server":
        # Resident model: one load, many lines.
        url = f"http://127.0.0.1:{settings.audiocpp_port}"
        chatterbox = settings.narrator_engine == "chatterbox"
        if chatterbox and not settings.chatterbox_model_path.is_file():
            raise ValueError(f"speech engine is chatterbox but its model is missing: {settings.chatterbox_model_path}")
        # Narration may be Chatterbox; the voice is still designed by Ming, so one object
        # carries both ports and only `synthesize` changes.
        designer = synthesizer = (AudiocppChatterboxServer if chatterbox else AudiocppServer)(url)
        engine = AudiocppServerControl(
            settings.server_bin,
            settings.model_path,
            backend=settings.device,
            port=settings.audiocpp_port,
            config_path=settings.out_dir / "server.json",
            log_path=settings.out_dir / "server.log",
            pid_path=settings.out_dir / "server.pid",
            env=_runtime_env(settings),
            busy=lambda: bool(work_queue.snapshot()["busy"]),
            chatterbox_model=settings.chatterbox_model_path if chatterbox else None,
            speech_model_id=CHATTERBOX_MODEL_ID if chatterbox else SPEECH_MODEL_ID,
            warm_reference=lambda: next((v.ref_audio for v in repository.list()), None),
        )
    elif settings.adapter == "audiocpp":
        # GGUF runtime, one process per call: no Python model stack.
        designer = synthesizer = AudiocppCli(
            binary=settings.runtime_bin,
            model=settings.model_path,
            backend=settings.device,
            env=_runtime_env(settings),
        )
        engine = AudiocppControl(settings.runtime_bin, settings.model_path, settings.device)
    elif settings.adapter == "qwen":
        http_engine = HttpEngine(settings.engine_url)
        designer = synthesizer = http_engine
        engine = EngineSupervisor(
            python_exe=settings.engine_python,
            script=settings.engine_script,
            base_url=settings.engine_url,
            log_path=settings.out_dir / "engine.log",
            pid_path=settings.out_dir / "engine.pid",
            lock_path=settings.out_dir / "engine.lock",
            busy=lambda: bool(work_queue.snapshot()["busy"]),
        )
    else:
        raise ValueError(
            f"unknown adapter {settings.adapter!r}; expected audiocpp, qwen or indextts"
        )

    return Container(
        settings=settings,
        catalog=CatalogService(repository, designer, _now),
        dialogue=DialogueService(
            repository,
            synthesizer,
            FfmpegAssembler(),
            settings.work_dir,
            timbre=timbre,
            stretcher=FfmpegTimeStretcher(),
            trimmer=FfmpegSilenceTrimmer(),
        ),
        engine=engine,
        queue=work_queue,
        preview=PreviewService(repository, synthesizer, settings.out_dir),
        # Voice conversion is its own model and its own process: one shot on
        # demand, never sharing VRAM with the resident TTS server.
        derive=DeriveService(
            repository,
            FfmpegTransformer(),
            _now,
            timbre=timbre,
        ),
        lines_verify=VerifyService(
            WhisperCliTranscriber(settings.whisper_bin, settings.whisper_model)
            if settings.whisper_bin and settings.whisper_model
            else None
        ),
        runtime=RuntimeBuilder(
            dist_dir=settings.dist_dir,
            repo_url=settings.runtime_repo,
            revision=settings.runtime_revision,
        ),
    )
