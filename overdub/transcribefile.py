"""`--transcribe-file`: a LOCAL media file → a readable markdown transcript. No dub, no workdir.

WHY THIS IS NOT A PIPELINE STAGE. Every stage keys on a WorkDir built from a YouTube video id,
and the artifacts it leaves are inputs to the next stage. This mode has no next stage: it reads a
file the operator already has and writes one document. Threading it through the pipeline would
mean inventing a video id for a local path and leaving a half-populated workdir behind, which is
the "artifacts that DISAGREE" shape the repo raises on everywhere else.

THE ONE ROUTE THAT IS NOT EN→RU. The pipeline's hard constraint is English in, Russian out; here
there is no translation, so the source language is whatever the file happens to be and the ASR
detects it. Parakeet-TDT v3 is multilingual and CANNOT be told a language (scripts/parakeet_worker
docstring); whisper is asked for `language=None`, i.e. its own detector, rather than
cfg.source_lang — a config key that means "the language the dubbing pipeline expects" and would
force English onto a file that is not.

THE HEADER CARRIES WHAT THE CONTAINER SAYS ABOUT ITSELF. A local file has no yt-dlp sidecar, so
its title, artist, album, date and comment come from the container's format tags and its chapters
from the container's chapter list, both read by one ffprobe call (probe_meta) before the audio is
extracted. Only format tags count: stream tags, cover art, the file name and the date on disk say
nothing reliable about the recording. With no tags the header is exactly the bare one, and a host
without ffprobe, or a file ffprobe cannot read, gets that bare header and one `[warn]`, never a
failed run. A source that is already the pipeline's 16 kHz wav is not probed: probing it would
make this mode need an external tool for the one input that needs none.

Everything below the word list is the pipeline's own: _dehallucinate, drop_phantom_names (on
Parakeet, as in the stage) and resegment are imported from the transcribe stage, so a sentence
here is a sentence THERE. A second definition of what a sentence is would drift within a month.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

from .config import Config
from .pipeline import Session
from .stages.transcribe import (W, _dehallucinate, drop_phantom_names, phantom_names_note,
                                resegment, transcribe_words)

_SR = 16000
_BYTES_PER_SEC = _SR * 2                 # 16 kHz mono s16 — the wav every ASR path here reads


def clock(sec) -> str:
    """H:MM:SS / M:SS timecode. Deliberately not queueview.format_dur ("6.7m"): these are
    positions to scrub to in a player, not quantities to compare across a report."""
    t = int(round(sec))
    h, m, s = t // 3600, (t // 60) % 60, t % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def default_out(src: Path) -> Path:
    """`<dir>/<name>.transcript.md`, beside the source. Built from the STEM, so a second run on
    the same file overwrites its own transcript instead of accumulating `.mp4.md`, `.mkv.md`."""
    return src.parent / (src.stem + ".transcript.md")


def is_pipeline_wav(src: Path) -> bool:
    """True when the file already IS the 16 kHz mono s16 wav the ASR paths read.

    Skipping the ffmpeg pass for such a file is not the point — the point is that this mode then
    needs no external tool at all for that input, which is what makes it testable without ffmpeg
    and usable on a host that has none. Anything unreadable as a wav is simply not one; the
    caller extracts and ffmpeg gives the real diagnosis if the file is broken.
    """
    try:
        with wave.open(str(src), "rb") as w:
            return (w.getnchannels() == 1 and w.getframerate() == _SR
                    and w.getsampwidth() == 2)
    except (OSError, wave.Error):
        return False


def _audio_sec(wav: Path) -> float:
    return wav.stat().st_size / _BYTES_PER_SEC


def _decode(wav: Path, cfg: Config, session: Session) -> tuple[list[W], dict]:
    """(words, engine meta) for a 16 kHz mono wav, through whichever engine cfg selects.

    Mirrors TranscribeStage.run rather than calling it, because that method's contract is a
    WorkDir: it writes words.json/sentences.json and stamps timings.json. The parts worth sharing
    are the ones that decide what the TEXT is, and those are imported, not copied.
    """
    if cfg.asr_engine == "parakeet":
        worker = session.parakeet(cfg)
        if cfg.parakeet_name_list:                  # no sidecar here: the file's names alone
            from .parakeet import name_list

            raw, meta = worker.transcribe(wav, phrases=name_list(None),
                                          alpha=cfg.parakeet_name_alpha)
        else:
            raw, meta = worker.transcribe(wav)
        flat = [W(w["text"], float(w["start"]), float(w["end"]), bool(w.get("seg_end", False)))
                for w in raw]
        return _dehallucinate(flat), meta
    model = session.whisper(cfg, cfg.whisper_model, role="transcribe")
    flat = transcribe_words(model, wav, language=None,
                            beam_size=cfg.whisper_beam_size,
                            condition_on_previous=cfg.whisper_condition_on_previous)
    return flat, {}


_TAGS = ("title", "artist", "album", "date", "comment")
_COMMENT_LINE_MAX = 200          # longer, or spanning lines, and the comment gets its own section


def _one_line(text) -> str:
    return " ".join(str(text).split())


def header_tags(tags: dict | None) -> list[tuple[str, str]]:
    """Container format tags → [(name, value)] in _TAGS order, empty values left out.

    Keys are matched without case: ffprobe names an mp3's or an mp4's tags in lower case, while
    Matroska tag names are upper case by convention (`ARTIST`, `DATE`). Where one file
    has the same key in two cases, the first non-empty value wins. Values are kept as written —
    the date included, since a container's date is whatever the tagger typed."""
    found: dict[str, str] = {}
    for key, value in (tags or {}).items():
        k = str(key).lower()
        if k in _TAGS and k not in found and str(value).strip():
            found[k] = str(value).replace("\r\n", "\n").strip()
    return [(k, found[k]) for k in _TAGS if k in found]


def chapter_marks(chapters: list | None) -> list[tuple[float, str]]:
    """ffprobe chapters (`start_time` a string of seconds, the name in `tags.title`) → sorted
    (start, title) pairs. A chapter with no name is «Глава N», N its position among all the
    file's chapters in time order, so the numbering matches what a player shows. One whose
    start does not parse is skipped: a bad chapter costs a heading, never the transcript."""
    parsed = []
    for c in chapters or []:
        if not isinstance(c, dict):
            continue
        try:
            start = float(c.get("start_time"))
        except (TypeError, ValueError):
            continue
        title = next((_one_line(v) for k, v in (c.get("tags") or {}).items()
                      if str(k).lower() == "title" and str(v).strip()), "")
        parsed.append((start, title))
    parsed.sort(key=lambda c: c[0])
    return [(start, title or f"Глава {i}") for i, (start, title) in enumerate(parsed, 1)]


def render(sentences: list[dict], *, source: Path, asr_key: str,
           audio_sec: float | None = None, tags: dict | None = None,
           chapters: list | None = None) -> str:
    """Sentences → the document. Pure: no I/O, so the format is testable on its own.

    One line per sentence with its start timecode, and NO second copy of the same text without
    them. Two renderings of one transcript in one file is two things to keep in sync for a reader
    who can already ignore a prefix.

    The header carries the asr_key for the same reason timings.json does: a transcript with no
    record of which engine produced it cannot be compared with the next one.

    `tags` are the container's format tags and `chapters` its chapters, both as ffprobe gives
    them. Each tag is a line of its own under the runtime line, which stays as it is; a comment
    too long for a line goes into a `## Comment` section before the transcript. A chapter is a
    `### [t] title` heading before the first sentence at or after its start; of several chapters
    before one sentence only the last is kept, and a chapter with no sentence after it is
    dropped — the rule the YouTube transcript follows (transcript_md.body_lines).
    """
    dur = f"{clock(audio_sec)} · " if audio_sec is not None else ""
    head = [f"# {source.name}", "", f"{dur}{asr_key} · {len(sentences)} sentences", ""]
    section = []
    for name, value in header_tags(tags):
        if name == "comment" and ("\n" in value or len(value) > _COMMENT_LINE_MAX):
            section = ["## Comment", "", value, "", "## Transcript", ""]
        else:
            head += [f"{name.capitalize()}: {_one_line(value)}", ""]
    head += section
    if not sentences:
        # Not an empty document: a file with no speech is a RESULT, and it has to be
        # distinguishable from a run that produced nothing because it broke.
        return "\n".join(head + ["_No speech detected._", ""])
    pending = chapter_marks(chapters)
    body = []
    for s in sentences:
        mark = None
        while pending and pending[0][0] <= s["start"]:
            mark = pending.pop(0)
        if mark:
            body.append(f"### [{clock(mark[0])}] {mark[1]}")
        body.append(f"**[{clock(s['start'])}]** {s['text']}")
    return "\n".join(head + ["\n".join(f"{line}\n" for line in body)])


def meta_from_probe(data: dict) -> tuple[dict, list]:
    """ffprobe's JSON → (format tags, chapters), the chapters moved onto the wav's timeline.

    A chapter's `start_time` is on the container's clock, but the extracted wav starts at the
    first sample of the audio track it was cut from (`-map 0:a:0`), and every sentence time
    counts from there. A track that starts late — an mp4 edit list, a broadcast .ts — would put
    each heading that many seconds off its sentence, so the track's own `start_time` is taken
    off every chapter. A chapter that begins before the audio does lands at 0.

    A negative track start is NOT taken off, although the extraction keeps those samples (an AAC
    encoder's priming, -0.023 s: a tone at 1.000 s of such a file sat at 1.023 s of its wav,
    measured 2026-12-13; Opus starts at -0.007 s). Nearly every .m4a and .opus carries one, and
    taking it off would move each chapter those milliseconds later — past a sentence that the
    ASR stamps at the chapter's very start, so the heading would land one sentence late, or be
    lost with a one-sentence chapter. Left on, a heading can only come those milliseconds early."""
    streams = data.get("streams") or [{}]
    try:
        offset = max(0.0, float(streams[0].get("start_time")))
    except (TypeError, ValueError):
        offset = 0.0
    chapters = []
    for c in data.get("chapters") or []:
        try:
            start = round(max(0.0, float(c.get("start_time")) - offset), 6)
            c = {**c, "start_time": str(start)}
        except (TypeError, ValueError, AttributeError):
            pass                                # chapter_marks skips what does not parse
        chapters.append(c)
    return (data.get("format") or {}).get("tags") or {}, chapters


def probe_meta(src: Path) -> tuple[dict, list] | None:
    """(format tags, chapters) of a media file, read by ffprobe (meta_from_probe); None when
    there is no ffprobe. Any other failure raises, and the caller turns it into a warning.

    utf-8 is named rather than left to `text=True`, which decodes with the Windows codepage and
    turns a Cyrillic title into mojibake."""
    from .stages.download import _tool_exe

    try:
        exe = _tool_exe("ffprobe")
    except RuntimeError:
        return None
    r = subprocess.run([exe, "-v", "error", "-show_format", "-show_chapters",
                        "-select_streams", "a:0", "-show_entries", "stream=start_time",
                        "-of", "json", str(src)],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    if r.returncode:
        raise RuntimeError(f"ffprobe exit {r.returncode}: {r.stderr.strip()[:200]}")
    return meta_from_probe(json.loads(r.stdout or "{}"))


def _container_meta(src: Path, probe) -> tuple[dict, list]:
    """The tags and chapters for the header, or nothing and one `[warn]`: the metadata is a
    courtesy, and a host without ffprobe still gets its transcript."""
    try:
        meta = probe(src)
    except Exception as e:                      # noqa: BLE001 — never costs the transcript
        print(f"[warn] ffprobe could not read {src.name} ({e}) — the header carries no tags "
              f"or chapters", file=sys.stderr)
        return {}, []
    if meta is None:
        print("[warn] ffprobe not found — the header carries no tags or chapters",
              file=sys.stderr)
        return {}, []
    return meta


def transcribe_file(src: Path, cfg: Config, *, out: Path | None = None,
                    session: Session | None = None, decode=None, probe=None) -> Path:
    """Transcribe `src` and write the markdown. Returns the path written.

    `decode` is injectable — (wav) -> (words, meta) — so the mode is testable without a GPU, an
    ASR venv or media, exactly as repair takes `window_asr`; `probe` — (src) -> (tags, chapters)
    or None — likewise stands in for ffprobe. The audio conversion needs no such hatch: a source
    that is already a pipeline wav goes straight through (is_pipeline_wav), and is not probed
    either, so that input still needs no external tool at all.
    """
    from .asr import asr_key
    from .stages.download import _extract_wav

    dst = default_out(src) if out is None else out
    session = Session() if session is None else session
    decode = (lambda wav: _decode(wav, cfg, session)) if decode is None else decode
    probe = probe_meta if probe is None else probe
    tags: dict = {}
    chapters: list = []

    with tempfile.TemporaryDirectory(prefix="overdub-file-") as tmp:
        if is_pipeline_wav(src):
            wav = src
        else:
            tags, chapters = _container_meta(src, probe)
            wav = Path(tmp) / "source.wav"
            print(f"[file] {src.name} → 16 kHz mono wav")
            _extract_wav(src, wav)
        t0 = time.perf_counter()
        flat, meta = decode(wav)
        names_dropped = 0
        if cfg.asr_engine == "parakeet":         # as in the stage: whisper's words are not filtered
            flat, names_dropped = drop_phantom_names(flat)
        sentences = resegment(flat)
        work_s = time.perf_counter() - t0
        audio_sec = _audio_sec(wav)

    print(f"[file] {len(flat)} words → {len(sentences)} sentences  ({work_s:.1f}s excl. "
          f"model load{phantom_names_note(names_dropped)})")
    unrecovered = meta.get("holes_unrecovered") or []
    if unrecovered:
        # The worker already re-read these once and still got nothing. Same warning the stage
        # prints, for the same reason: silent missing speech reads as a quiet stretch.
        print(f"[warn] {len(unrecovered)} span(s) of speech have NO words after a second read "
              f"({meta.get('hole_sec_unrecovered', 0.0):.0f}s total, first at "
              f"{unrecovered[0][0]:.0f}s) — that part of the file needs an ear", file=sys.stderr)
    if not flat:
        print("[file] no speech detected — the transcript says so rather than being empty")

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(render(sentences, source=src, asr_key=asr_key(cfg), audio_sec=audio_sec,
                          tags=tags, chapters=chapters),
                   encoding="utf-8")
    return dst
