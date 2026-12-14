"""Offline bootstrap tests. No installed models or personal config required."""

import hashlib
import importlib.util
import json
from pathlib import Path
import re

import pytest

from scribe_pipeline.config import ConfigError

script = Path(__file__).resolve().parents[2] / "scripts" / "install_models.py"
spec = importlib.util.spec_from_file_location("install_models", script)
models = importlib.util.module_from_spec(spec)
spec.loader.exec_module(models)

GOOD = b"synthetic model data"
SHA = hashlib.sha256(GOOD).hexdigest()
PINS = {"model.bin": {"role": "speech", "sha256": SHA, "url": "https://example.invalid/model"}}


def test_pinned_inventory():
    manifest = json.loads(models.MANIFEST.read_text())
    assert manifest["version"] == 1
    assert {item["role"] for item in manifest["models"].values()} == {"speech", "vad", "embedding"}
    for name, item in manifest["models"].items():
        assert item["url"].startswith("https://") and item["url"].endswith("/" + name)
        assert "/main/" not in item["url"]
        assert re.fullmatch("[a-f0-9]{64}", item["sha256"])


@pytest.mark.parametrize("interrupt", [True, False])
def test_bad_download_preserves_previous_and_cleans_up(tmp_path, monkeypatch, interrupt):
    target = tmp_path / "model.bin"
    target.write_bytes(b"previous")

    def download(url, partial):
        partial.write_bytes(b"truncated")
        if interrupt:
            raise OSError("interrupted")

    monkeypatch.setattr(models, "download", download)
    with pytest.raises(OSError if interrupt else ConfigError):
        models.ensure_model(target, "speech", PINS, None)
    assert target.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [target]


def test_atomic_replace_and_cache(tmp_path, monkeypatch):
    target = tmp_path / "model.bin"
    target.write_bytes(b"previous")
    calls = []

    def download(url, partial):
        assert target.read_bytes() == b"previous" and partial.parent == tmp_path
        calls.append(url)
        partial.write_bytes(GOOD)

    monkeypatch.setattr(models, "download", download)
    models.ensure_model(target, "speech", PINS, None)
    models.ensure_model(target, "speech", PINS, None)
    assert calls == [PINS[target.name]["url"]]
    assert target.read_bytes() == GOOD


def test_custom_and_verify_only_are_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "download", lambda *_: pytest.fail("unexpected download"))
    custom = tmp_path / "custom.bin"
    custom.write_bytes(GOOD)
    models.ensure_model(custom, "speech", PINS, SHA.upper())
    for invalid in (None, "bad", "0" * 64):
        with pytest.raises(ConfigError):
            models.ensure_model(custom, "speech", PINS, invalid)
    assert custom.read_bytes() == GOOD
    target = tmp_path / "missing" / "model.bin"
    with pytest.raises(ConfigError):
        models.ensure_model(target, "speech", PINS, None, verify_only=True)
    with pytest.raises(ConfigError):
        models.ensure_model(target, "vad", PINS, None)
    assert not target.parent.exists()


def test_selection_from_config(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    custom = tmp_path / "local.bin"
    custom.write_bytes(GOOD)
    paths = "[paths]\n" + "".join(
        f'{key} = "{tmp_path / key}"\n' for key in ("archive", "vault", "jobs_root", "glossary", "state_dir")
    )
    monkeypatch.setattr(models, "download", lambda *_: pytest.fail("unexpected download"))
    config.write_text(paths + '[transcribe]\nengine = "apple"\n[diarize]\nenabled = false\n')
    models.install(config, verify_only=True)
    config.write_text(paths + f"""
[transcribe.whisper]
model = "{custom}"
model_sha256 = "{SHA}"
vad_model = "{custom}"
vad_model_sha256 = "{SHA}"
[diarize]
models_dir = "{tmp_path}"
embedding_model = "local.bin"
embedding_model_sha256 = "{SHA}"
""")
    models.install(config, verify_only=True)
    custom.write_bytes(b"changed")
    with pytest.raises(ConfigError):
        models.install(config, verify_only=True)
