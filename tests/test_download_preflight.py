"""Unit tests for download._tool_exe — the external-tool preflight resolver.

Run: .venv-asr/Scripts/python.exe -X utf8 tests/test_download_preflight.py   (or via pytest)

No subprocess, no network, no real tools: REAL shutil.which over dummy .exe files in tmp
dirs, with sys.executable and PATH monkeypatched around each call. What is under test is
the RESOLUTION ORDER — the dir next to the running python (the venv Scripts dir) must
shadow PATH, because two yt-dlp binaries were installed and a bare argv[0] picked the
older PATH one (running .venv-asr\\Scripts\\python.exe does not activate the venv) — and
the failure mode: a RuntimeError that NAMES the tool, instead of subprocess's raw
WinError 2 with no hint of which binary was missing.

The video-size probe is held to the same order (last section): it answers None when it finds
no ffprobe, and None there reads as "size unknown" — a PATH-only lookup on a host whose
ffprobe sits beside the venv python would hide a 360p source. Its subprocess.run is recorded,
never executed.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from overdub import workdir  # noqa: E402
from overdub.stages.download import _tool_exe  # noqa: E402


@contextlib.contextmanager
def _resolver_env(venv_dir: Path, path_dir: Path):
    """sys.executable → a fake python inside venv_dir (the file need not exist — the
    resolver only takes .parent of it); PATH → path_dir ALONE, so nothing installed on
    the host machine can leak into a resolution and flip a test green or red. PATHEXT is
    left untouched: shutil.which's .exe suffixing IS part of what the resolver relies on,
    so neutering it would test a different function. Restored in finally — sys.executable
    is process-global state, and _tool_exe reads it at call time by contract."""
    real_exe, real_path = sys.executable, os.environ.get("PATH", "")
    sys.executable = str(venv_dir / "python.exe")
    os.environ["PATH"] = str(path_dir)
    try:
        yield
    finally:
        sys.executable = real_exe
        os.environ["PATH"] = real_path


def _dirs(tmp: str) -> tuple[Path, Path]:
    venv_dir = Path(tmp) / "venv" / "Scripts"
    path_dir = Path(tmp) / "elsewhere"
    venv_dir.mkdir(parents=True)
    path_dir.mkdir(parents=True)
    return venv_dir, path_dir


def test_venv_adjacent_exe_wins_over_path() -> None:
    # The finding this whole module exists for: with a binary in BOTH places, the one
    # next to sys.executable (2026.07.04 in .venv-asr) must win over PATH (2026.03.17).
    with tempfile.TemporaryDirectory() as d:
        venv_dir, path_dir = _dirs(d)
        (venv_dir / "yt-dlp.exe").write_bytes(b"")
        (path_dir / "yt-dlp.exe").write_bytes(b"")
        with _resolver_env(venv_dir, path_dir):
            assert Path(_tool_exe("yt-dlp")) == venv_dir / "yt-dlp.exe"


def test_falls_back_to_path_when_absent_next_to_python() -> None:
    # ffmpeg is the everyday case: never pip-installed into the venv, always on PATH.
    with tempfile.TemporaryDirectory() as d:
        venv_dir, path_dir = _dirs(d)
        (path_dir / "yt-dlp.exe").write_bytes(b"")
        with _resolver_env(venv_dir, path_dir):
            assert Path(_tool_exe("yt-dlp")) == path_dir / "yt-dlp.exe"


def test_missing_everywhere_raises_naming_the_tool() -> None:
    # The message must carry the tool name — "WinError 2" without a name once meant
    # bisecting a five-tool pipeline by hand to find out WHICH binary was missing.
    with tempfile.TemporaryDirectory() as d:
        venv_dir, path_dir = _dirs(d)                    # both exist, both empty
        with _resolver_env(venv_dir, path_dir):
            try:
                _tool_exe("yt-dlp")
            except RuntimeError as e:
                assert "yt-dlp" in str(e)
            else:
                raise AssertionError("_tool_exe found a yt-dlp in two empty dirs")


# --- the video-size probe follows the same order --------------------------------------

def _probe_size(venv_dir: Path, path_dir: Path):
    """workdir.probe_video_size on this fake host → (its answer, the argv lists it ran).

    The canned output names height BEFORE width: the probe must read the two by key, because
    the order ffprobe prints them in is its own and not the order they were asked for."""
    calls: list = []

    def run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="height=360\nwidth=640\n", stderr="")

    real_run = workdir.subprocess.run
    workdir.subprocess.run = run
    try:
        with _resolver_env(venv_dir, path_dir):
            return workdir.probe_video_size(venv_dir / "source.mkv"), calls
    finally:
        workdir.subprocess.run = real_run


def test_size_probe_finds_ffprobe_next_to_python_when_path_has_none() -> None:
    with tempfile.TemporaryDirectory() as d:
        venv_dir, path_dir = _dirs(d)
        (venv_dir / "ffprobe.exe").write_bytes(b"")
        size, calls = _probe_size(venv_dir, path_dir)
        assert size == (640, 360)
        assert len(calls) == 1
        assert Path(calls[0][0]) == venv_dir / "ffprobe.exe"     # run by the resolved path


def test_size_probe_prefers_the_venv_ffprobe_over_path() -> None:
    with tempfile.TemporaryDirectory() as d:
        venv_dir, path_dir = _dirs(d)
        (venv_dir / "ffprobe.exe").write_bytes(b"")
        (path_dir / "ffprobe.exe").write_bytes(b"")
        _size, calls = _probe_size(venv_dir, path_dir)
        assert Path(calls[0][0]) == venv_dir / "ffprobe.exe"


def test_size_probe_falls_back_to_path() -> None:
    with tempfile.TemporaryDirectory() as d:
        venv_dir, path_dir = _dirs(d)
        (path_dir / "ffprobe.exe").write_bytes(b"")
        size, calls = _probe_size(venv_dir, path_dir)
        assert size == (640, 360)
        assert Path(calls[0][0]) == path_dir / "ffprobe.exe"


def test_size_probe_is_none_without_ffprobe_and_runs_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        venv_dir, path_dir = _dirs(d)                    # both exist, both empty
        size, calls = _probe_size(venv_dir, path_dir)
        assert size is None
        assert calls == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all download preflight tests passed")
