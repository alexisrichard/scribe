"""Config loading and schema-copy parity with Specs/."""

import json
from pathlib import Path

import pytest

from scribe_pipeline import config as config_mod
from scribe_pipeline.config import ConfigError


class TestConfig:
    def test_loads_example_config(self, tmp_path, monkeypatch):
        repo_root = Path(__file__).resolve().parents[2]
        example = repo_root / "config" / "config.example.toml"
        monkeypatch.setenv("SCRIBE_CONFIG", str(example))
        cfg = config_mod.load()
        assert cfg.default_language == "fr"
        assert cfg.locale_for("fr") == "fr-FR"
        assert cfg.retention_audio_days == 90
        assert cfg.inbox.name == "inbox"
        assert "~" not in str(cfg.vault)

    def test_missing_config_is_a_clear_error(self, monkeypatch, tmp_path):
        monkeypatch.setenv("SCRIBE_CONFIG", str(tmp_path / "nope.toml"))
        with pytest.raises(ConfigError, match="bootstrap"):
            config_mod.load()

    def test_missing_required_path_is_a_clear_error(self, monkeypatch, tmp_path):
        broken = tmp_path / "broken.toml"
        broken.write_text('[paths]\njobs_root = "~/Scribe"\n')  # no archive/vault/glossary
        monkeypatch.setenv("SCRIBE_CONFIG", str(broken))
        with pytest.raises(ConfigError, match=r"\[paths\]\.archive"):
            config_mod.load()

    def test_unmapped_locale_raises(self, cfg):
        with pytest.raises(ConfigError, match="no locale mapping"):
            cfg.locale_for("de")


class TestSchemaParity:
    def test_packaged_schema_matches_specs(self):
        """The package ships a copy of the job-meta schema; it must not drift
        from the contract in Specs/."""
        repo_root = Path(__file__).resolve().parents[2]
        spec = json.loads((repo_root / "Specs" / "schemas" / "job-meta.schema.json").read_text())
        import importlib.resources
        packaged = json.loads(
            (importlib.resources.files("scribe_pipeline") / "schemas" / "job-meta.schema.json")
            .read_text()
        )
        assert spec == packaged, "run: cp Specs/schemas/job-meta.schema.json pipeline/src/scribe_pipeline/schemas/"
