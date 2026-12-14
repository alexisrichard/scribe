"""Exercise real volume swaps in private folders. Do not start a launch agent."""

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS atomic rename")
script = Path(__file__).resolve().parents[2] / "scripts" / "activate.py"
spec = importlib.util.spec_from_file_location("activate", script)
activate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(activate)


@pytest.mark.parametrize("fail_at", ["stage", "installed", "worker", "launch", None])
def test_app_and_runtime_rollback_together(tmp_path, monkeypatch, fail_at):
    app = tmp_path / "Applications" / activate.APP
    app.mkdir(parents=True)
    (app / "version").write_text("old")
    source = tmp_path / "build" / activate.APP
    source.mkdir(parents=True)
    (source / "version").write_text("new")
    home = tmp_path / "home"
    runtime = home / ".local/share/scribe"
    legacy = runtime / "venv"
    legacy.mkdir(parents=True)
    (legacy / "version").write_text("old")
    candidate = runtime / "release.candidate"
    (candidate / "bin").mkdir(parents=True)
    (candidate / "version").write_text("new")
    (candidate / "worker.plist").write_text("new")
    tools = home / ".local/bin"
    tools.mkdir(parents=True)
    for name in ("scribe", "scribe-cal", "scribe-transcribe"):
        (tools / name).write_text("old")
        tool = candidate / "bin" / name
        tool.write_text("new")
        tool.chmod(0o755)
    plist = home / "Library/LaunchAgents" / (activate.LABEL + ".plist")
    plist.parent.mkdir(parents=True)
    plist.write_text("old")
    loaded = []
    real_run = subprocess.run

    def fake_run(args, **kwargs):
        if args[0] == "/usr/bin/ditto":
            return real_run(args, **kwargs)
        if args[0] == "pgrep":
            return subprocess.CompletedProcess(args, 1)
        if args[0] == "open" and fail_at == "launch":
            raise RuntimeError("launch")
        if args[:2] == ["launchctl", "bootstrap"]:
            loaded.append(plist.read_text())
            if fail_at == "worker" and len(loaded) == 1:
                raise RuntimeError("worker")
        return subprocess.CompletedProcess(args, 0)

    def verify(path):
        assert (path / "version").read_text() == "new"
        if fail_at == ("installed" if path == app else "stage"):
            raise RuntimeError(fail_at)

    monkeypatch.setattr(activate, "check_app", verify)
    monkeypatch.setattr(activate.subprocess, "run", fake_run)
    if fail_at:
        with pytest.raises(RuntimeError, match=fail_at):
            activate.install(source, app, candidate, home)
    else:
        activate.install(source, app, candidate, home)
    expected = "old" if fail_at else "new"
    assert (app / "version").read_text() == expected
    assert (legacy / "version").read_text() == expected
    assert (tools / "scribe").read_text() == expected
    assert plist.read_text() == expected
    if fail_at in ("worker", "launch"):
        assert loaded == ["new", "old"]
    assert not list(tmp_path.rglob(".scribe-update-*"))


def test_failed_first_install_leaves_no_broken_app(tmp_path):
    live = tmp_path / activate.APP
    with pytest.raises(RuntimeError):
        with activate.replace(live, lambda stage: stage.mkdir()):
            assert live.is_dir()
            raise RuntimeError("probe failed")
    assert not live.exists()
