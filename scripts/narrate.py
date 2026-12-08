r"""Voice a Russian text file with the pipeline's configured TTS voice: text in, mp3 out.

    .venv-asr\Scripts\python.exe -X utf8 scripts\narrate.py digests\<name>.narration.txt

Writes <name>.mp3 beside the text (a trailing ".narration" leaves the stem), or to --out.

The text is synthesized AS WRITTEN. It must already be what `normalize_for_tts` leaves alone
(Cyrillic words, numbers spelled out), and the script refuses anything else instead of
normalizing it: the normalizer reads an unmarked Latin token by guessing from its spelling, and
the engine deletes without an error every character it has no sound for: Latin, digits, quotes,
parentheses, `%`, `/`. A `+` before a vowel sets the stress of a word the engine would misplace,
the same mark the pronounce chain writes.

Paragraphs are separated by a blank line. Each is cut at sentence ends into chunks of at most
MAX_CHARS, one synthesis call per chunk. A sentence longer than MAX_SENTENCE_CHARS is refused
too, before anything is synthesized: the engine raises on a call whose audio would run past
about a minute, and where to cut a sentence is the author's choice. Every chunk's duration is
printed beside the voice's duration model; a chunk that comes out well short lost text inside
the engine, so it is marked SHORT and the exit code is 1. The mp3 is written either way, so the
gap can be heard.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.config import Config                      # noqa: E402
from overdub.normalize import normalize_for_tts        # noqa: E402
from overdub.stages.download import _tool_exe          # noqa: E402
from overdub.tts import build_engine, voice_rate       # noqa: E402

MAX_CHARS = 450                  # inside the unit lengths the voice's duration model was fit on
# The engine raises on a call whose audio would pass about 62 s, in both voices and on every
# text measured (2026-12-08). The slowest pace measured is 15 characters a second, in a sentence
# full of dashes and colons and in the voice baya, and 600 characters at that pace are 40 s.
MAX_SENTENCE_CHARS = 600
GAP_CHUNK, GAP_PARA = 0.30, 0.80     # seconds of silence after a chunk / after a paragraph
SHORT_RATIO = 0.75               # far below the unit-to-unit spread of the duration model
_SENT_END = re.compile(r"(?<=[.!?…])\s+")
# The model strips every character outside its symbol table before synthesis, with no error: the
# render is byte-identical to the text without it (measured 2026-12-08 on % № π ² § / and quotes).
_NOT_SPOKEN = re.compile(r"[^А-Яа-яЁё .,!?:;…—–\-+]")


def split_chunks(text: str, max_chars: int = MAX_CHARS) -> list[tuple[str, float]]:
    """[(chunk, seconds of silence after it)] for the whole text. A sentence longer than
    max_chars stays whole: cutting inside it would break the contour mid-phrase."""
    out: list[tuple[str, float]] = []
    for para in (p.strip() for p in re.split(r"\n\s*\n", text)):
        if not para:
            continue
        parts, cur = [], ""
        for sent in _SENT_END.split(" ".join(para.split())):
            if cur and len(cur) + 1 + len(sent) > max_chars:
                parts.append(cur)
                cur = sent
            else:
                cur = f"{cur} {sent}".strip()
        parts.append(cur)
        out += [(p, GAP_PARA if i == len(parts) - 1 else GAP_CHUNK) for i, p in enumerate(parts)]
    return out


def unspeakable(chunk: str) -> str | None:
    """Why the engine would not say this chunk as written, or None when it would."""
    why = []
    if len(chunk) > MAX_SENTENCE_CHARS:
        why.append(f"a sentence of {len(chunk)} characters, the limit is {MAX_SENTENCE_CHARS}: "
                   "split the sentence")
    deleted = dict.fromkeys(_NOT_SPOKEN.findall(chunk))
    if deleted:
        why.append("characters the engine does not say: " + " ".join(deleted))
    elif normalize_for_tts(chunk) != chunk:
        why.append(f"the normalizer would rewrite it to: {normalize_for_tts(chunk)}")
    return "; ".join(why) or None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("text", type=Path, help="UTF-8 text file, paragraphs separated by a blank line")
    ap.add_argument("--out", type=Path, help="mp3 path (default: beside the text)")
    ap.add_argument("--config", type=Path, default=Path("overdub.toml"), help="TOML config path")
    args = ap.parse_args()

    chunks = split_chunks(args.text.read_text(encoding="utf-8-sig"))
    if not chunks:
        sys.exit(f"{args.text}: no text")
    refused = [(c, why) for c, _ in chunks if (why := unspeakable(c))]
    if refused:
        for chunk, why in refused:
            print(f"[refused] {why}\n          {chunk}")
        sys.exit(f"{len(refused)} chunk(s) the voice cannot say as written; rewrite them in the text")

    cfg = Config.load(args.config)
    stem = args.text.stem.removesuffix(".narration")
    out = args.out or args.text.with_name(stem + ".mp3")
    rate = voice_rate(cfg)
    print(f"{cfg.tts_engine} · {cfg.tts_voice} · {len(chunks)} chunks"
          + ("" if rate else " · no duration model for this voice, SHORT check off"))

    engine = build_engine(cfg)
    sr = engine.sample_rate
    pieces: list[np.ndarray] = []
    short = 0
    with tempfile.TemporaryDirectory(prefix="narrate-") as tmp:
        for n, (chunk, gap) in enumerate(chunks):
            wav = Path(tmp) / f"{n:03d}.wav"
            engine.synthesize(chunk, wav)
            audio, _ = sf.read(str(wav), dtype="float32")
            dur = len(audio) / sr
            line = f"{n:03d}  {len(chunk):4d} ch  {dur:6.2f}s"
            if rate:
                pred = len(chunk.replace("+", "")) / rate[0] + rate[1]
                line += f"  model {pred:6.2f}s"
                if dur < SHORT_RATIO * pred:
                    line, short = line + "  SHORT", short + 1
            print(line)
            pieces += [audio, np.zeros(int(gap * sr), dtype="float32")]
        engine.close()
        joined = Path(tmp) / "joined.wav"
        full = np.concatenate(pieces)
        sf.write(str(joined), full, sr, format="WAV", subtype="PCM_16")
        subprocess.run([_tool_exe("ffmpeg"), "-v", "error", "-y", "-i", str(joined),
                        "-c:a", "libmp3lame", "-q:a", "3", str(out)], check=True)
    m, s = divmod(round(len(full) / sr), 60)
    print(f"{out} · {m}:{s:02d} · {short} short")
    return 1 if short else 0


if __name__ == "__main__":
    sys.exit(main())
