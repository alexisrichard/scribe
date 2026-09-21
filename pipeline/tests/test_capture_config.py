"""The capture daemon's own TOML parser, exercised by compiling and running it.

`swift/Sources/ScribeCapture/Config.swift` ships a deliberately small TOML
subset rather than a package dependency (see its header). Twice now that subset
has silently dropped a setting and fallen back to a default that happened to
equal the value the user wrote, so nothing looked wrong:

  * `start_debounce_s`/`stop_debounce_s`/`heartbeat_s` were written below the
    `[capture.families]` header, so TOML bound them to `capture.families` and
    the `capture` lookup missed. Defaults 10/30/30 matched the example values.
  * quoted keys kept their quotes, so `[capture.families]` produced the key
    `"com.apple.Safari"` and every configured alias missed the bare-bundle-id
    lookup. `Config.defaultFamilies` carries the same entry, so it still worked.

Asserting on the Swift source text cannot catch either. This compiles the real
`Config.swift` and asserts what it actually parses.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_SOURCE = REPO_ROOT / "swift/Sources/ScribeCapture/Config.swift"

PROBE = """
import Foundation

let cfg = try! Config.load()
let out: [String: Any] = [
    "start_debounce_s": cfg.startDebounceS,
    "stop_debounce_s": cfg.stopDebounceS,
    "heartbeat_s": cfg.heartbeatS,
    "families": cfg.families,
    "allowlist": cfg.allowlist,
    "warnings": cfg.warnings,
    "from_config": Array(cfg.fromConfig),
]
print(String(data: try! JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
"""

BASE = """
[paths]
jobs_root = "~/Scribe"

[capture]
"""


@pytest.fixture(scope="module")
def parse(tmp_path_factory):
    """Compiles Config.swift once, returns a fn mapping TOML text -> parsed dict."""
    if shutil.which("swiftc") is None:
        pytest.skip("swiftc not available")
    build = tmp_path_factory.mktemp("swift-config-probe")
    (build / "main.swift").write_text(PROBE)
    binary = build / "probe"
    result = subprocess.run(
        ["swiftc", "-O", str(build / "main.swift"), str(CONFIG_SOURCE), "-o", str(binary)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, f"Config.swift failed to compile:\n{result.stderr}"

    def run(toml_text):
        path = build / "case.toml"
        path.write_text(toml_text)
        out = subprocess.run([str(binary)], capture_output=True, text=True,
                             env={"SCRIBE_CONFIG": str(path), "HOME": str(build)})
        assert out.returncode == 0, f"probe failed: {out.stderr}"
        return json.loads(out.stdout)

    return run


class TestDebounceKnobs:
    def test_values_are_read_from_the_file(self, parse):
        """The original bug: these three must reach the daemon. Deliberately
        NOT 10/30/30 — the defaults are those, so equal values prove nothing."""
        cfg = parse(BASE + "start_debounce_s = 7\nstop_debounce_s = 41\nheartbeat_s = 13\n")
        assert cfg["start_debounce_s"] == 7
        assert cfg["stop_debounce_s"] == 41
        assert cfg["heartbeat_s"] == 13
        assert cfg["warnings"] == []
        assert set(cfg["from_config"]) >= {"start_debounce_s", "stop_debounce_s", "heartbeat_s"}

    def test_keys_below_the_families_header_are_reported(self, parse):
        """Reproduces the bug exactly. The values cannot be honoured — TOML has
        bound them to capture.families — but they must not vanish quietly."""
        cfg = parse(
            BASE
            + '[capture.families]\n"com.apple.Safari" = ["com.apple.WebKit"]\n'
            + "start_debounce_s = 7\nstop_debounce_s = 41\nheartbeat_s = 13\n"
        )
        assert cfg["start_debounce_s"] == 10, "fell back to the default, as TOML requires"
        assert "start_debounce_s" not in cfg["from_config"]
        warned = " ".join(cfg["warnings"])
        for key in ("start_debounce_s", "stop_debounce_s", "heartbeat_s"):
            assert key in warned, f"{key} was swallowed without a warning"

    def test_provenance_distinguishes_a_default_from_an_equal_config_value(self, parse):
        """What hid the bug for a month: 10 from the file and 10 from the
        fallback are indistinguishable by value alone."""
        written = parse(BASE + "start_debounce_s = 10\n")
        absent = parse(BASE + "blocklist = []\n")
        assert written["start_debounce_s"] == absent["start_debounce_s"] == 10
        assert "start_debounce_s" in written["from_config"]
        assert "start_debounce_s" not in absent["from_config"]


class TestFamilyAliases:
    def test_double_quoted_key_reaches_the_bundle_id_lookup(self, parse):
        cfg = parse(BASE + '[capture.families]\n"com.foo.Bar" = ["com.foo.Helper"]\n')
        assert cfg["families"]["com.foo.Bar"] == ["com.foo.Helper"], "quotes kept in the key"

    def test_single_quoted_key_reaches_the_bundle_id_lookup(self, parse):
        """TOML literal keys are valid and tomllib accepts them; honouring only
        double quotes dropped the alias AND left the families guard silent,
        because the value really is a list."""
        cfg = parse(BASE + "[capture.families]\n'com.foo.Bar' = ['com.foo.Helper']\n")
        assert cfg["families"]["com.foo.Bar"] == ["com.foo.Helper"]

    def test_configured_alias_overrides_the_built_in_default(self, parse):
        cfg = parse(BASE + '[capture.families]\n"com.apple.Safari" = ["com.apple.WebKit", "com.apple.Other"]\n')
        assert cfg["families"]["com.apple.Safari"] == ["com.apple.WebKit", "com.apple.Other"]

    def test_default_survives_when_nothing_is_configured(self, parse):
        cfg = parse(BASE + "blocklist = []\n")
        assert cfg["families"]["com.apple.Safari"] == ["com.apple.WebKit"]


class TestNoSettingIsDroppedInSilence:
    def test_value_the_parser_cannot_read_is_reported(self, parse):
        cfg = parse(BASE + "start_debounce_s = ten\n")
        assert cfg["start_debounce_s"] == 10
        assert any("start_debounce_s" in w for w in cfg["warnings"])

    def test_digit_separators_are_understood(self, parse):
        """Valid TOML. Previously dropped, silently yielding the default."""
        cfg = parse(BASE + "start_debounce_s = 1_000\n")
        assert cfg["start_debounce_s"] == 1000
        assert cfg["warnings"] == []

    def test_unbalanced_quotes_in_a_key_are_reported(self, parse):
        cfg = parse(BASE + '[capture.families]\n"com.foo.Bar = ["com.foo.Helper"]\n')
        assert any("malformed" in w for w in cfg["warnings"])
