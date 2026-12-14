"""Activate a checked Mac build. Keep the old files until all startup checks pass."""

from contextlib import contextmanager, ExitStack
import argparse
import ctypes
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

APP = "ScribeCapture.app"
LABEL = "com.alexisrichard.scribe.worker"


def swap(left, right):
    """Use the atomic macOS directory exchange. Both paths are on one volume."""
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    if rename(os.fsencode(left), os.fsencode(right), 2):  # RENAME_SWAP
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(right))


@contextmanager
def replace(live, prepare):
    """Keep the original at the candidate path during the startup probe."""
    live.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".scribe-update-", dir=live.parent))
    candidate = work / live.name
    cleanup = True
    try:
        prepare(candidate)
        existing = os.path.lexists(live)
        if existing:
            swap(candidate, live)
        else:
            candidate.rename(live)
        try:
            yield
        except BaseException:
            # Leave the original available for manual recovery if rollback fails.
            cleanup = False
            if existing:
                swap(candidate, live)
            else:
                live.rename(candidate)
            cleanup = True
            raise
    finally:
        if cleanup:
            shutil.rmtree(work, ignore_errors=True)


def check_app(app):
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True)
    with (app / "Contents/Info.plist").open("rb") as stream:
        if plistlib.load(stream)["CFBundleIdentifier"] != "com.alexisrichard.scribe":
            raise ValueError("Unexpected Scribe bundle identifier.")
    subprocess.run([app / "Contents/MacOS/ScribeCapture", "--check-install"], check=True, timeout=30)


def install(source, destination, release=None, home=None):
    def stage(candidate):
        subprocess.run(["/usr/bin/ditto", source, candidate], check=True)
        check_app(candidate)

    with ExitStack() as changes:
        if release:
            plist = home / "Library/LaunchAgents" / (LABEL + ".plist")
            domain = f"gui/{os.getuid()}"
            load = ["launchctl", "bootstrap", domain, plist]
            was_loaded = False

            # This callback runs after the other changes have rolled back.
            def restart_previous(exc_type, *_):
                if exc_type and was_loaded and plist.exists():
                    subprocess.run(load, check=True)

            changes.push(restart_previous)
            runtime = release.parent
            live = runtime / "venv"
            tools = home / ".local/bin"
            previous = live.resolve() if live.is_symlink() else None
            changes.enter_context(replace(live, lambda path: path.symlink_to(release)))
            for name in ("scribe", "scribe-cal", "scribe-transcribe"):
                target = live / "bin" / name
                if not os.access(target, os.X_OK):
                    raise ValueError(f"Missing tool {name}.")
                changes.enter_context(replace(tools / name, lambda path: path.symlink_to(target)))
            subprocess.run([tools / "scribe", "status"], check=True, timeout=30)

        changes.enter_context(replace(destination, stage))
        check_app(destination)
        if release:
            changes.enter_context(replace(plist, lambda path: shutil.copyfile(release / "worker.plist", path)))
            was_loaded = subprocess.run(["launchctl", "bootout", domain + "/" + LABEL],
                                        stderr=subprocess.DEVNULL).returncode == 0
            subprocess.run(load, check=True)
            # Leave a running capture alone. It can be in a meeting.
            if subprocess.run(["pgrep", "-x", "ScribeCapture"], stdout=subprocess.DEVNULL).returncode == 0:
                print("Scribe is running. Quit and reopen it after the meeting.")
            else:
                try:
                    subprocess.run(["open", "-a", destination], check=True)
                except BaseException:
                    subprocess.run(["launchctl", "bootout", domain + "/" + LABEL], check=False)
                    raise

    if release and previous and previous != release and previous.parent == release.parent:
        if previous.name.startswith("release.") and (previous / ".scribe-release").is_file():
            shutil.rmtree(previous, ignore_errors=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--release", type=Path)
    args = parser.parse_args()
    install(args.source, Path("/Applications") / APP, args.release, Path.home())
