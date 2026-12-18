"""Bridge to the Parakeet ASR worker running in `.venv-parakeet`.

WHY A SUBPROCESS AND NOT AN IMPORT. NeMo pulls 137 packages and pins numpy below the pipeline's
(2.5.1 -> 2.4.6 as resolved 2026-08-06). Installing it into `.venv-asr` would gamble the whole
stack — faster-whisper, ctranslate2, torch, silero — on an experiment's dependency tree. The repo
already answers this exact question once, for demucs: a second venv, driven as a CLI subprocess
(`cfg.demucs_python`, stages/separate.py). This is the same answer for the same reason.

ONE PROCESS PER STAGE SWEEP, not per video. The worker loads the model in 10-30 s; the pipeline is
stage-major, so a process per video would pay that 165 times on a 165-video batch. `Session` owns
the handle and drops it in `clear()`, which is the same lifetime a WhisperModel gets.

The worker speaks one JSON object per line on stdout and puts every human-readable line on stderr,
so parsing here needs no filtering of NeMo's startup banner.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1] / "scripts" / "parakeet_worker.py"
NAMES_FILE = Path(__file__).resolve().parents[1] / "data" / "asr_names.txt"

# Words of a title that are capitalised and long enough to pass for a name, and are not one.
STOP_WORDS = {
    "about", "after", "also", "been", "before", "being", "does", "doing", "each", "even",
    "from", "have", "here", "into", "just", "like", "made", "make", "many", "more", "most",
    "much", "only", "other", "over", "should", "some", "such", "than", "that", "their", "them",
    "then", "there", "these", "they", "this", "those", "through", "very", "want", "were",
    "what", "when", "where", "which", "while", "will", "with", "would", "your", "yours",
}


def title_words(*texts: str) -> list[str]:
    """Words of the title and channel worth a place in the name list: a capital first letter, at
    least 4 letters, not a stop word; first spelling kept, in order of appearance. The whole title
    is never a phrase."""
    out, seen = [], set()
    for text in texts:
        for w in re.findall(r"[A-Za-z][A-Za-z'\u2019]*", text or ""):
            w = re.sub(r"['\u2019]s$", "", w)
            if len(w) < 4 or not w[0].isupper() or w.lower() in STOP_WORDS:
                continue
            if w.lower() not in seen:
                seen.add(w.lower())
                out.append(w)
    return out


def name_list(info: dict | None, names_file: Path = NAMES_FILE) -> list[str]:
    """The phrases Parakeet decodes one video with when `parakeet_name_list` is on: every line of
    `names_file` (blank lines and `#` comments skipped), then the title and channel words of the
    video's yt-dlp sidecar `info`. A video with no sidecar (`--transcribe-file`) gets the file's
    names alone. A phrase already in the list, in any casing, is not added twice."""
    phrases, have = [], set()
    lines = names_file.read_text(encoding="utf-8").splitlines()
    fixed = [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    info = info or {}
    for p in fixed + title_words(info.get("title") or "", info.get("channel") or ""):
        if p.lower() not in have:
            have.add(p.lower())
            phrases.append(p)
    return phrases


class ParakeetWorker:
    """A live `parakeet_worker.py --serve` process. Not thread-safe; the sweep is sequential.

    `model` picks what the process serves: "asr" (transcribe) or "diar" (diarize). One kind per
    process — the worker's serve() says why the two must never share a CUDA context."""

    def __init__(self, python: Path, *, attn: str = "local", vad: bool = True,
                 model: str = "asr") -> None:
        exe = Path(python)
        if not exe.exists():
            what = ("Diarization needs the Parakeet venv" if model == "diar"
                    else "Parakeet ASR is selected")
            raise RuntimeError(
                f"{what} but its interpreter is missing: {exe}. Create the venv (see SETUP.md)"
                + ("" if model == "diar" else " or set asr_engine = \"whisper\" in overdub.toml")
                + ". This pipeline never auto-installs.")
        argv = [str(exe), "-X", "utf8", str(WORKER), "--serve", "--model", model, "--attn", attn]
        if not vad:
            argv.append("--no-vad")
        env = dict(os.environ, PYTHONUTF8="1")     # the worker prints transcript text on stdout
        self._p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=None, text=True, encoding="utf-8", env=env)
        hello = self._readline()
        if not hello.get("ready"):
            raise RuntimeError(f"parakeet worker did not come up: {hello}")

    def _readline(self) -> dict:
        line = self._p.stdout.readline()
        if not line:
            code = self._p.poll()
            raise RuntimeError(f"parakeet worker died (exit {code}) — its stderr is above")
        return json.loads(line)

    def _ask(self, wav: Path, **extra) -> dict:
        self._p.stdin.write(json.dumps({"wav": str(wav), **extra}) + "\n")
        self._p.stdin.flush()
        reply = self._readline()
        if "error" in reply:
            raise RuntimeError(f"parakeet worker: {reply['error']}")
        return reply

    def transcribe(self, wav: Path, *, phrases: list[str] | None = None,
                   alpha: float | None = None) -> tuple[list[dict], dict]:
        """(words, meta) for one wav. Raises on a worker-side failure — the stage decides.

        `phrases` is the name list to decode with, at weight `alpha`; with None the request
        carries neither, and the worker decodes with the model's own config."""
        extra = {} if phrases is None else {"phrases": list(phrases), "alpha": alpha}
        reply = self._ask(wav, **extra)
        return reply["words"], reply["meta"]

    def diarize(self, wav: Path) -> tuple[list[dict], dict]:
        """(segments [{"start","end","speaker"}], meta) for one wav, from a `model="diar"` worker."""
        reply = self._ask(wav)
        return reply["segments"], reply["meta"]

    def close(self) -> None:
        """Never raises: teardown must not mask an exception already unwinding (Session.clear)."""
        try:
            if self._p.poll() is None:
                self._p.stdin.close()
                self._p.wait(timeout=30)
        except Exception as e:                                  # noqa: BLE001
            print(f"[warn] parakeet worker teardown: {e}", file=sys.stderr)
            try:
                self._p.kill()
            except Exception:                                   # noqa: BLE001
                pass
