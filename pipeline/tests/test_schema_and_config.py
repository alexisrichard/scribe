"""Config loading and schema-copy parity with Specs/."""

import json
import tomllib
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

    def test_capture_knobs_are_not_swallowed_by_a_subtable(self):
        """`[capture]` scalars must sit ABOVE `[capture.families]`.

        TOML binds a key to the nearest table header above it. The debounce
        knobs were written after the `[capture.families]` header (913c59e), so
        they parsed as `capture.families.*`, the daemon's `capture` lookup
        missed, and it fell back to defaults that happened to equal the
        commented values — any edit to them was silently ignored.

        Those two knobs went away with the auto-trigger (D-23); `heartbeat_s`
        did not, and the bug class is unchanged for every key added later, so
        this guard stays pointed at whatever `[capture]` scalars exist.
        """
        repo_root = Path(__file__).resolve().parents[2]
        example = repo_root / "config" / "config.example.toml"
        raw = tomllib.loads(example.read_text())
        capture = raw["capture"]

        for key in ("heartbeat_s",):
            assert key in capture, f"[capture].{key} is missing or landed in a subtable"
            value = capture[key]
            assert not isinstance(value, bool) and isinstance(value, (int, float))

        # `quick` is the other [capture] scalar-ish key D-23 introduced; it is a
        # list, and must likewise not have drifted into the subtable.
        assert isinstance(capture.get("quick"), list) and capture["quick"], \
            "[capture].quick is missing or landed in a subtable"

        # Every [capture.families] entry is a list of bundle-id prefixes.
        # Anything scalar in there is a [capture] key that drifted below the header.
        families = capture["families"]
        assert "com.apple.Safari" in families, "the Safari alias is the table's only entry"
        for app, aliases in families.items():
            assert isinstance(aliases, list), (
                f"[capture.families].{app} is {type(aliases).__name__}, not a list — "
                "a [capture] key probably drifted below the [capture.families] header"
            )
            assert all(isinstance(alias, str) for alias in aliases)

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
