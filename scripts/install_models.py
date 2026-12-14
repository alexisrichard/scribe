"""Verify the models selected by config, replacing managed files only after SHA-256 checks."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

from scribe_pipeline.config import ConfigError, load

MANIFEST = Path(__file__).with_name("model-pins.json")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(url: str, target: Path) -> None:
    subprocess.run(
        ["curl", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
         "--retry", "3", "--output", str(target), url], check=True,
    )


def ensure_model(target: Path, role: str, pins: dict, local_hash: str | None,
                 *, verify_only: bool = False) -> None:
    pin = pins.get(target.name)
    if local_hash is None:
        if not pin or pin["role"] != role:
            raise ConfigError(f"Provide a SHA-256 for the custom {role} model.")
        expected = pin["sha256"]
    else:
        expected = local_hash
    if not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
        raise ConfigError(f"Invalid SHA-256 for the {role} model.")
    expected = expected.lower()
    if target.is_file() and digest(target) == expected:
        return
    if local_hash is not None or verify_only or target.is_symlink():
        raise ConfigError(f"Missing or incorrect {role} model. The file was left unchanged.")

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as stream:
        partial = Path(stream.name)
    try:
        download(pin["url"], partial)
        if digest(partial) != expected:
            raise ConfigError(f"SHA-256 mismatch for the {role} download. The file was left unchanged.")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)


def install(config: Path, *, verify_only: bool = False) -> None:
    cfg = load(config)
    with config.open("rb") as stream:
        settings = tomllib.load(stream)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if manifest["version"] != 1:
        raise ConfigError("Unsupported model manifest.")
    pins = manifest["models"]
    if cfg.transcribe_engine == "whisper":
        whisper = settings.get("transcribe", {}).get("whisper", {})
        ensure_model(cfg.whisper_model, "speech", pins, whisper.get("model_sha256"),
                     verify_only=verify_only)
        ensure_model(cfg.whisper_vad_model, "vad", pins, whisper.get("vad_model_sha256"),
                     verify_only=verify_only)
    if cfg.diarize_enabled:
        ensure_model(cfg.diarize_models_dir / cfg.diarize_embedding_model, "embedding", pins,
                     settings.get("diarize", {}).get("embedding_model_sha256"),
                     verify_only=verify_only)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    try:
        install(args.config, verify_only=args.verify_only)
    except ConfigError as error:
        parser.exit(1, f"{error}\n")
