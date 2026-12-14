"""Configuration loading.

Everything lives in one TOML file (default ~/.config/scribe/config.toml, override
with $SCRIBE_CONFIG). No hardcoded paths anywhere else — a new Mac is likely and
the stack must come back from a bootstrap script.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = "~/.config/scribe/config.toml"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    jobs_root: Path
    archive: Path
    vault: Path
    glossary: Path
    state_dir: Path

    tool_transcribe: str
    tool_cal: str
    tool_ffmpeg: str
    tool_ffprobe: str

    default_language: str

    # Which engine stage 3 shells out to: "whisper" | "apple" (D-21).
    transcribe_engine: str = "whisper"
    whisper_binary: str = "whisper-cli"
    whisper_model: Path = Path("~/whisper-models/ggml-large-v3-turbo.bin").expanduser()
    whisper_vad_model: Path = Path("~/whisper-models/ggml-silero-v5.1.2.bin").expanduser()
    whisper_threads: int = 8
    # D-21: pinned to 0. whisper.cpp's default carries decoded text across
    # windows, which is the mechanism behind its repetition loops.
    whisper_max_context: int = 0

    # Where raw transcripts land inside the vault. Deliberately "buried"
    # (D-19): the visible vault layer is the LLM-treated notes; the verbatim
    # transcript remains the faithful record underneath.
    vault_transcripts_subdir: str = "_scribe/transcripts"

    locales: dict[str, str] = field(default_factory=dict)

    min_duration_s: float = 30.0
    done_keep_days: int = 3
    recording_state_ttl_s: int = 300
    calendar_slack_s: int = 300

    # Acoustic crosstalk suppression (D-25). Thresholds measured on the
    # 2026-09-22 Teams call; see echo.py for why two signals are required.
    echo_enabled: bool = True
    echo_similarity: float = 0.60      # text: SequenceMatcher ratio to a sys line
    echo_window_s: float = 10.0        # text: how far apart the two may be reported
    echo_min_chars: int = 20           # never judge a short interjection
    echo_solo_ratio: float = 0.30      # audio veto: mic energy while the tap is quiet
    diarize_enabled: bool = True
    diarize_num_speakers: int = 2
    diarize_models_dir: Path = Path("~/.local/share/scribe/models").expanduser()
    # titanet separates phone room-audio voices; the eres2net alternative
    # collapsed to one cluster on the same recordings. Measured, not assumed.
    diarize_embedding_model: str = "nemo_en_titanet_small.onnx"

    opus_bitrate: str = "32k"
    retention_audio_days: int = 90

    def __post_init__(self) -> None:
        # The vault can sync to other devices. It must contain only notes.
        # macOS usually treats case variants as the same directory, including
        # when one of the directories has not been created yet.
        vault = Path(str(self.vault.resolve()).casefold())
        for directory in [*self.job_dirs(), self.archive, self.state_dir]:
            private = Path(str(directory.resolve()).casefold())
            if private.is_relative_to(vault) or vault.is_relative_to(private):
                raise ConfigError("Keep the vault separate from job, archive and state folders.")
        self.transcript_directory()

    def transcript_directory(self, year: str = "") -> Path:
        subdir = Path(self.vault_transcripts_subdir)
        target = self.vault / subdir / year
        if (subdir.is_absolute() or ".." in subdir.parts
                or not target.resolve().is_relative_to(self.vault.resolve())):
            raise ConfigError("Use a relative transcript folder inside the vault.")
        return target

    @property
    def inbox(self) -> Path:
        return self.jobs_root / "inbox"

    @property
    def processing(self) -> Path:
        return self.jobs_root / "processing"

    @property
    def done(self) -> Path:
        return self.jobs_root / "done"

    @property
    def failed(self) -> Path:
        return self.jobs_root / "failed"

    @property
    def tmp(self) -> Path:
        # Same filesystem as inbox/ so rename() into it is atomic.
        return self.jobs_root / ".tmp"

    @property
    def worker_lock(self) -> Path:
        return self.state_dir / "worker.lock"

    @property
    def recording_state(self) -> Path:
        return self.state_dir / "recording.json"

    @property
    def worker_log(self) -> Path:
        return self.state_dir / "worker.log"

    @property
    def engine_name(self) -> str:
        """What lands in transcript.json's `engine` field for forensics (D-17)."""
        if self.transcribe_engine == "whisper":
            return f"whisper.cpp/{self.whisper_model.stem}"
        return "apple-speechanalyzer"

    def locale_for(self, language: str) -> str:
        try:
            return self.locales[language]
        except KeyError:
            raise ConfigError(
                f"no locale mapping for language '{language}' in [transcribe.locales]; "
                f"the language is pinned per job and must map to a SpeechTranscriber locale"
            ) from None

    def job_dirs(self) -> list[Path]:
        return [self.inbox, self.processing, self.done, self.failed, self.tmp]


ENGINES = ("apple", "whisper")


def _engine(value: str, path: Path) -> str:
    if value not in ENGINES:
        raise ConfigError(
            f"[transcribe].engine is {value!r} in {path}; expected one of {ENGINES}"
        )
    return value


def _expand(value: str) -> Path:
    return Path(os.path.expanduser(value))


def config_path() -> Path:
    return _expand(os.environ.get("SCRIBE_CONFIG", DEFAULT_CONFIG_PATH))


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        raise ConfigError(
            f"config not found at {path} — run bootstrap.sh, or set $SCRIBE_CONFIG"
        )
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    def section(name: str) -> dict:
        value = raw.get(name, {})
        if not isinstance(value, dict):
            raise ConfigError(f"[{name}] must be a table")
        return value

    paths = section("paths")
    tools = section("tools")
    transcribe = section("transcribe")
    whisper = transcribe.get("whisper", {})
    if not isinstance(whisper, dict):
        raise ConfigError("[transcribe.whisper] must be a table")
    worker = section("worker")
    archive = section("archive")
    retention = section("retention")
    diarize = section("diarize")
    echo = section("echo")

    def required_path(key: str) -> Path:
        if key not in paths:
            raise ConfigError(f"missing [paths].{key} in {path}")
        return _expand(paths[key])

    return Config(
        jobs_root=required_path("jobs_root"),
        archive=required_path("archive"),
        vault=required_path("vault"),
        glossary=required_path("glossary"),
        state_dir=_expand(paths.get("state_dir", "~/.local/state/scribe")),
        vault_transcripts_subdir=paths.get("vault_transcripts_subdir", "_scribe/transcripts"),
        tool_transcribe=tools.get("transcribe", "scribe-transcribe"),
        tool_cal=tools.get("cal", "scribe-cal"),
        tool_ffmpeg=tools.get("ffmpeg", "ffmpeg"),
        tool_ffprobe=tools.get("ffprobe", "ffprobe"),
        default_language=transcribe.get("default_language", "fr"),
        transcribe_engine=_engine(transcribe.get("engine", "whisper"), path),
        whisper_binary=str(whisper.get("binary", "whisper-cli")),
        whisper_model=_expand(whisper.get("model", "~/whisper-models/ggml-large-v3-turbo.bin")),
        whisper_vad_model=_expand(
            whisper.get("vad_model", "~/whisper-models/ggml-silero-v5.1.2.bin")),
        whisper_threads=int(whisper.get("threads", 8)),
        whisper_max_context=int(whisper.get("max_context", 0)),
        locales=dict(transcribe.get("locales", {"fr": "fr-FR", "en": "en-US"})),
        min_duration_s=float(worker.get("min_duration_s", 30)),
        done_keep_days=int(worker.get("done_keep_days", 3)),
        recording_state_ttl_s=int(worker.get("recording_state_ttl_s", 300)),
        calendar_slack_s=int(worker.get("calendar_slack_s", 300)),
        opus_bitrate=str(archive.get("opus_bitrate", "32k")),
        retention_audio_days=int(retention.get("audio_days", 90)),
        echo_enabled=bool(echo.get("enabled", True)),
        echo_similarity=float(echo.get("similarity", 0.60)),
        echo_window_s=float(echo.get("window_s", 10.0)),
        echo_min_chars=int(echo.get("min_chars", 20)),
        echo_solo_ratio=float(echo.get("solo_ratio", 0.30)),
        diarize_enabled=bool(diarize.get("enabled", True)),
        diarize_num_speakers=int(diarize.get("num_speakers", 2)),
        diarize_models_dir=_expand(diarize.get("models_dir", "~/.local/share/scribe/models")),
        diarize_embedding_model=str(diarize.get("embedding_model", "nemo_en_titanet_small.onnx")),
    )
