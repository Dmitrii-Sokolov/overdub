"""Per-video work directory and the canonical artifact paths every stage reads/writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


def replace_retry(src, dst) -> None:
    """os.replace with a short bounded retry: Windows real-time AV holds freshly written
    files for a moment (the documented host failure mode). Shared by every stage that
    atomically flips a large artifact (segment wavs, dub_ru.wav, output.mkv, source_bed)."""
    for attempt in range(3):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.1)


TRANSLATION_FINGERPRINT = "translation_sha256"
"""The key under which a translation's fingerprint travels with the dub built from it: synthesize
writes it into segments/manifest.json for the document it rendered, assemble into its stamp for
the document it wrote the subtitles from, and mux copies it into its own stamp, which outlives
the manifest, when the two agree."""


def translation_fingerprint(doc) -> str:
    """sha256 of what a parsed translation.json SAYS, not of the file's bytes or its mtime.

    The document is dumped in one canonical form first, so a file written again with the same
    records keeps its fingerprint — scripts/build_translation.py rewrites the whole file on every
    build — and so does one that was only re-indented. Any field of any record that changes moves
    it."""
    canon = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def jpeg_size(path: Path) -> tuple[int, int] | None:
    """(width, height) out of a JPEG's frame header, or None for anything unreadable.

    Lives here rather than in the report script because BOTH ends of the preview need it:
    ensure_thumb_local below asks "is the thumb.jpg on disk wider than the width I produce"
    before deciding to re-scale it, and queue_report needs the real ratio to give the preview's
    box an aspect-ratio -- it is painted as a CSS background so one copy of the bytes can serve
    the page, and a background never sizes its own box.

    A PARSE, not an assumption: previews are scaled to a fixed width with a derived height, so
    the ratio follows the SOURCE. 16:9 covers nearly every YouTube preview and is a fine caller's
    fallback, but a 4:3 frame guessed as 16:9 gets cropped.

    NEVER RAISES. The preview is the one artifact nothing else depends on, so every failure here
    is a None the caller falls back on, not an exception that costs a report."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not data.startswith(b"\xff\xd8"):
        return None
    i, n = 2, len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:                                  # fill byte, skip one and re-read
            i += 1
            continue
        if marker in (0x01, 0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:      # standalone, no length
            i += 2
            continue
        seg = int.from_bytes(data[i + 2:i + 4], "big")
        if seg < 2:                                         # malformed: a length must cover itself
            return None
        # SOF0..SOF15 carry the frame header. C4/C8/CC share the range and are NOT frame headers
        # (Huffman table, JPEG extension, arithmetic coding conditioning) -- reading dimensions
        # out of one of those yields two plausible-looking numbers that are not the image's size.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return (w, h) if w and h else None
        i += 2 + seg
    return None


THUMB_W = 160
"""Width every preview is normalized to, in pixels — the ONE number that governs thumb.jpg.

Lives here, beside `jpeg_size`, for the same reason that function does: both ENDS of the preview
need it and neither owns the other. The download stage produces the file;
`scripts/queue_report.py` renders it.

HARD RULE: this must stay >= the width queue_report renders at, or the page upscales the file
into a wider slot and the result is soft. Everything else about the number is page weight — the
rationale for 160 specifically (and for rejecting a 2x hi-DPI source) is DECISIONS 2026-07-21."""


def scale_thumb(src: Path, dst: Path) -> bool:
    """ffmpeg-scale `src` to THUMB_W wide → `dst`, atomically. True when dst was written.

    NEVER RAISES and never leaves a half-written destination: the preview is the one artifact
    nothing depends on, so every failure here degrades to a row without a picture, never to a lost
    download or a lost report.

    The output always goes through a temp beside `dst`, because ffmpeg cannot read and write one
    path and the re-scale case passes src == dst (a wider preview is its own best source — see
    ensure_thumb_local below)."""
    out = dst.with_suffix(".out.jpg")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-vf", f"scale={THUMB_W}:-2", "-q:v", "6", str(out)],
            check=True)
        # exit 0 with no output file is a real ffmpeg shape (a decode that produced no frame),
        # and the flip would then raise FileNotFoundError out of a function whose whole contract
        # is that it cannot. Checked rather than caught, so the [warn] says what happened.
        if not out.exists():
            raise OSError("ffmpeg wrote no output")
        replace_retry(out, dst)
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"[warn] {dst.parent.name}: preview scale failed ({e}) — row renders without one")
        out.unlink(missing_ok=True)
        return False
    return True


def ensure_thumb_local(work: "WorkDir") -> bool:
    """Normalize whatever preview already sits in the workdir into thumb.jpg at THUMB_W. Offline.

    True when thumb.jpg is present and at most THUMB_W wide afterwards. Three cases, in order:
    an existing thumb.jpg that is already narrow enough (or whose header will not parse) is left
    alone; a WIDER one is re-scaled from itself; otherwise yt-dlp's `source*.jpg` sidecar is
    scaled into place.

    The glob is `source*.jpg`, not `source.audio*.jpg`: the sidecar's name follows the -o
    template, so an audio-only fetch lands `source.audio.jpg` and a full video fetch lands
    `source.jpg`. Matching only the first shape once cost every fully-fetched video its preview.
    Nothing else in a workdir is named `source*.jpg` — thumb.out.jpg is this function's own
    temporary and deliberately does not start with `source`.

    NO NETWORK, by design. This is called from the download stage, where a fetch just happened
    anyway — the pipeline never grows a second reason to talk to YouTube, and the report
    surfaces stay network-free. A pre-sidecar workdir simply renders without a preview."""
    if work.thumb.exists():
        wh = jpeg_size(work.thumb)
        # unreadable header -> leave it alone. The bytes may still decode in a browser, and
        # re-encoding something we cannot measure could as easily make it worse as better.
        if wh is None or wh[0] <= THUMB_W:
            return True
        return scale_thumb(work.thumb, work.thumb)
    src = next((p for p in sorted(work.root.glob("source*.jpg"))), None)
    if src is None:
        return False
    ok = scale_thumb(src, work.thumb)
    if ok:
        src.unlink(missing_ok=True)                # the full-size original is scrap once scaled
    return ok


# /live/ and /v/ are path segments any site uses, so they count only where the URL's own HOST is
# youtube.com, youtube-nocookie.com or a subdomain of one — the host opens the string, after an
# optional http(s) scheme, and is read in any letter case — and only when the segment is exactly
# 11 id characters long. Read looser, `notyoutube.com/live/<id>` would get an id, and
# `/live/conference-2026` and `/live/conference-2027` would get the same one and share a workdir.
# The four older alternatives carry neither bound: adding one would move videos already in work/.
# Everything the pattern does is in the string, with no compile flags and nothing Python-only:
# the route skills run the same string under PowerShell to list a queue's ids.
_YT_ID = re.compile(
    r"(?:v=|/shorts/|youtu\.be/|/embed/"
    r"|^(?i:(?:https?:)?//)?(?:[A-Za-z0-9-]+\.)*(?i:youtube(?:-nocookie)?\.com)/(?:live|v)/"
    r"(?=[A-Za-z0-9_-]{11}(?![A-Za-z0-9_-])))"
    r"([A-Za-z0-9_-]{11})")


def probe_video_size(path: Path) -> tuple[int, int] | None:
    """Best-effort (width, height) of the first video stream via ffprobe; None, never a raise,
    when ffprobe is missing or the media is unreadable.

    ffprobe is resolved as the download stage resolves its tools — beside the running python
    first, then PATH. A PATH-only lookup returns None on a host whose ffmpeg build sits beside
    the venv python, and None here reads as "size unknown": the 360p file this probe exists to
    catch would go unreported."""
    from .stages.download import _tool_exe      # local: a module-level import would be a cycle

    try:
        r = subprocess.run(
            [_tool_exe("ffprobe"), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height",
             "-of", "default=noprint_wrappers=1", str(path)],
            capture_output=True, text=True, timeout=30)
        kv = dict(line.split("=", 1) for line in r.stdout.split() if "=" in line)
        size = int(kv["width"]), int(kv["height"])      # read by key: the print order is ffprobe's
        return size if min(size) > 0 else None
    except Exception:                                   # noqa: BLE001 — best-effort by contract
        return None


def video_id(url: str) -> str:
    """Stable per-video id: the YouTube 11-char id if present, else a url hash."""
    m = _YT_ID.search(url)
    return m.group(1) if m else hashlib.sha1(url.encode("utf-8")).hexdigest()[:11]


_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL",
             *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_filename(name: str, max_len: int = 120) -> str:
    """Windows-safe file name component: forbidden/control chars → '_', length cap, no
    trailing dot/space (cap first — truncation can expose one), reserved device stems
    prefixed (defensive: the ' [<id>].mkv' suffix already breaks exact reserved names).
    Cyrillic passes through untouched (the forbidden set is pure ASCII)."""
    name = _FORBIDDEN.sub("_", name.strip())[:max_len].rstrip(" .")
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    return name


def unsettled(draft: Path, marker: Path) -> str | None:
    """Why a route-B agent's `draft` cannot be taken as finished, or None when it can.

    The agent writes the draft in batches, rewriting the whole file each time, and may rewrite it
    once more after reading it back — so neither the file's existence nor full id coverage says
    the agent is done. On 2026-10-31, 2 of 7 chunked videos and 1 of 5 per-video drafts were
    rewritten 26-47 s after translation.json had been built from them, and the superseded text
    reached the dub with no flag. The agent therefore touches `marker` as its LAST action. A
    missing marker means it is still working (or died); a marker older than the draft was left by
    a previous attempt, or the draft was written again after it — both read as "not yet"."""
    try:
        written = draft.stat().st_mtime
    except OSError:
        return f"{draft.name} is missing"
    try:
        finished = marker.stat().st_mtime
    except OSError:
        return f"{marker.name} is missing"
    if finished < written:
        return f"{marker.name} is older than {draft.name}"
    return None


@dataclass
class WorkDir:
    root: Path

    @classmethod
    def for_url(cls, url: str, work_root: Path) -> "WorkDir":
        root = Path(work_root) / video_id(url)
        (root / "segments").mkdir(parents=True, exist_ok=True)
        return cls(root)

    # --- artifact paths (one property per stage output) ---
    @property
    def source_video(self) -> Path: return self.root / "source.mkv"

    @property
    def source_audio(self) -> Path: return self.root / "source.wav"      # 16k mono, for whisper

    @property
    def info_json(self) -> Path: return self.root / "source.info.json"   # yt-dlp metadata: the name
                                                                          # writers use; read via info()

    def info(self) -> dict | None:
        """yt-dlp's metadata for this video; None when no sidecar reads as a JSON object.

        yt-dlp names the sidecar after the container it actually wrote: `source.info.json` on the
        mkv merge path (and once the audio-only fetch has renamed its own), `source.mkv.info.json`
        on the single-format '/b' fallback. Every reader comes through here, so none of them can
        know only one of the names. source.info.json is tried first; a torn or non-object file
        falls through to the other name instead of hiding it."""
        for path in self.info_paths:
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):                  # missing, torn, or not UTF-8
                continue
            if isinstance(doc, dict):
                return doc
        return None

    @property
    def info_paths(self) -> tuple[Path, Path]:
        """Both names a sidecar can have, in the order info() tries them."""
        return self.info_json, self.root / "source.mkv.info.json"

    def info_is_ambiguous(self) -> bool:
        """Both sidecar names are on disk, so two fetches each left one and info() cannot say
        which of them describes the source.mkv that is here now. Title and duration are the same
        video either way; anything about the FORMAT that was fetched (its resolution) is not."""
        return all(p.exists() for p in self.info_paths)

    def source_size(self) -> tuple[int | None, int | None, str]:
        """(width, height, source) of the fetched video stream; (None, None, "none") when unknown.

        The picture is in source.mkv, and after the post-mux cleanup removed that, in output.mkv:
        mux stream-copies the video, so the frame is the fetched one. That makes the size safe to
        read from output.mkv, which no stage takes sound or length from: it also carries the dub,
        and its duration is that of its longest track. Neither file — an audio-only workdir —
        means no answer and no probe: a size in its sidecar describes a file that is not here.
        The sidecar is believed only when it is the ONE sidecar on disk (info_is_ambiguous): the
        name read first could be a failed attempt's, reporting a resolution that was never
        downloaded. Then, and when the sidecar names no height, the file itself is probed."""
        def dim(v):
            return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None

        picture = next((p for p in (self.source_video, self.output) if p.exists()), None)
        if picture is None:
            return None, None, "none"
        side = {} if self.info_is_ambiguous() else (self.info() or {})
        if dim(side.get("height")):
            return dim(side.get("width")), side["height"], "info_json"
        probed = probe_video_size(picture)
        return (*probed, "ffprobe") if probed else (None, None, "none")

    def source_duration(self) -> float:
        """The video's duration in seconds per yt-dlp's metadata; 0.0 when unknown."""
        dur = (self.info() or {}).get("duration")
        return float(dur) if isinstance(dur, (int, float)) and not isinstance(dur, bool) else 0.0

    @property
    def words(self) -> Path: return self.root / "words.json"              # transcribe: raw flattened words (re-tuning)

    @property
    def sentences(self) -> Path: return self.root / "sentences.json"      # transcribe (diarize re-cuts it)

    @property
    def diar(self) -> Path: return self.root / "diar.json"                # diarize: raw speaker segments

    @property
    def translate_dir(self) -> Path: return self.root / "translate"       # route B chunked: per-chunk agent drafts,
                                                                          # each with a <from>-<to>.done beside it

    @property
    def translate_done(self) -> Path: return self.root / "translate.done"  # route B: the per-video translator's
                                                                           # LAST action (see unsettled)

    @property
    def translate_pending(self) -> Path:
        """Route B: "this video is being translated again". The ORCHESTRATOR creates it before it
        spawns a translator over a workdir that may already hold a translation, and the build
        removes it once translation.json carries the new text. Until an agent's first write lands,
        a finished video and one about to be re-translated are the same files on disk — this mark
        is the only difference, so it has to exist before any agent runs. While it stands the
        drain waits for the new draft instead of taking the old translation, and the pipeline runs
        no stage that works from the translation."""
        return self.root / "translate.pending"

    @property
    def clean_dir(self) -> Path: return self.root / "clean"               # route E: per-chunk agent drafts

    @property
    def clean_doc(self) -> Path: return self.root / "clean.json"          # route E: joined document

    @property
    def clean_md(self) -> Path: return self.root / "clean.md"             # route E: the deliverable

    @property
    def transcript_md(self) -> Path: return self.root / "transcript.md"   # --transcribe-only: paragraphs + speakers

    @property
    def transcript_view(self) -> Path: return self.root / "transcript_view.json"  # --transcribe-only: the diarized cut of a finished dub

    @property
    def thumb(self) -> Path: return self.root / "thumb.jpg"               # queue report: 160px preview, data-URI'd into the page

    @property
    def translation(self) -> Path: return self.root / "translation.json"  # translate (final)

    def translation_fingerprint(self) -> str | None:
        """translation_fingerprint() of the translation.json on disk now; None when the file is
        missing or does not parse."""
        try:
            doc = json.loads(self.translation.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return translation_fingerprint(doc)

    @property
    def translation_partial(self) -> Path: return self.root / "translation.jsonl"  # translate (append-only resume trail)

    @property
    def pronounce_audit(self) -> Path: return self.root / "pronounce_audit.json"  # translate (audit-only)

    @property
    def segments_dir(self) -> Path: return self.root / "segments"         # synthesize wavs

    @property
    def seg_manifest(self) -> Path: return self.root / "segments" / "manifest.json"

    def seg_wav(self, sid: int) -> Path:
        """Canonical per-segment wav path — single source of truth for synthesize / verify /
        assemble, so a naming drift can never silently produce missing-wav flags."""
        return self.root / "segments" / f"{sid:05d}.wav"

    @property
    def source_bed(self) -> Path: return self.root / "source_bed.wav"    # separate (Demucs no-vocals bed)

    @property
    def report(self) -> Path: return self.root / "report.json"           # verify flags + speed factors

    @property
    def dub_audio(self) -> Path: return self.root / "dub_ru.wav"          # assemble

    @property
    def en_srt(self) -> Path: return self.root / "en.srt"

    @property
    def ru_srt(self) -> Path: return self.root / "ru.srt"

    @property
    def output(self) -> Path: return self.root / "output.mkv"            # mux

    @property
    def pre_repair_sentences(self) -> Path:
        return self.root / "_pre-repair-sentences.json"   # --repair-asr: the TRUE original,
                                                          # written once, never clobbered

    @property
    def pre_repair_translation(self) -> Path:
        return self.root / "_pre-repair-translation.json"  # --repair-asr: the anomaly report
                                                           # (translation.json) just before the
                                                           # LATEST repair — overwritten per pass

    @property
    def pre_diarize_translation(self) -> Path:
        return self.root / "_pre-diarize-translation.json"  # diarize: the translation of the
                                                            # single-speaker cut it replaced

    def invalidate_downstream(self) -> tuple[list[str], list[str]]:
        """Delete exactly the artifacts downstream of sentences.json. Returns (removed, failed)
        as workdir-relative names.

        An EXPLICIT named list, never a blanket wipe, and never a partial one: verify/assemble/
        mux done() all self-heal on manifest synth_key/units_key stamps and mtimes, so an
        INCOMPLETE delete mostly works and then silently ships a stale artifact — the one
        failure class this pipeline forbids. Each survivor is kept for a stated reason:
          source.mkv / source.wav / source.info.json — upstream of transcribe.
          words.json — a transcribe SIBLING, not downstream. DECISIONS 2026-07-19 keeps it as
            the raw record of what the ASR actually did, so asr.floor_ratio keeps reporting
            that this file had a collapse.
          source_bed.wav — NOT downstream: SeparateStage depends only on source.mkv and its
            done() is a bare existence check. Deleting it costs a pointless ~3 GB-VRAM
            htdemucs re-run.
          timings.json — record_stage_timing upserts per stage, so the download/transcribe
            walls stay valid. Deleting it understates total_wall_s and RTF forever, silently.
          out/<title> [<id>].mkv — self-heals: _export_output compares mtimes and a re-mux
            produces a new inode that reads newer (cli.py:171-184).
          segments/_atempo/ — a transient; assemble rmtree-rebuilds it and nothing reads it.

        report.json AND translation.json must BOTH go: runreport._build_run_report self-clears
        run.json only when both are absent.

        """
        targets = [
            self.translation,                            # translate
            self.translation_partial,
            self.pronounce_audit,
            self.root / "translation.draft.json",        # route-B Sonnet draft: keyed by id, and
                                                         # a repair renumbers every later id
            *sorted(self.translate_dir.glob("*.json")),  # route B chunked: the per-chunk drafts the
                                                         # draft above is joined from — keyed by id
                                                         # too, and a surviving chunk would be
                                                         # re-joined against renumbered sentences
            self.translate_done,                         # the "agent finished" markers go with the
            *sorted(self.translate_dir.glob("*.done")),  # drafts they vouch for
            self.translate_pending,                      # "being translated again" marks a
                                                         # translation.json, and that file goes too
            self.clean_doc,                              # route E, same reason as the draft above:
            self.clean_md,                               # every route-E artifact is keyed by id,
            *sorted(self.clean_dir.glob("*.json")),      # so a renumber silently re-points each
                                                         # cleaned line at a different sentence
            self.transcript_md,                          # rendered from sentences.json itself
            self.transcript_view,                        # a cut of the same words, or a copy of them
            self.seg_manifest,                           # synthesize
            self.report,                                 # verify + assemble + mux
            self.dub_audio,                              # assemble
            self.en_srt,
            self.ru_srt,
            self.output,                                 # mux
            self.root / "run.json",                      # derived rollup
            *sorted(self.segments_dir.glob("*.wav")),     # a repair renumbers ids → unit leaders move
        ]
        removed: list[str] = []
        failed: list[str] = []
        for p in targets:
            rel = str(p.relative_to(self.root)).replace("\\", "/")
            try:
                if p.exists():
                    p.unlink()
                    removed.append(rel)
            except OSError as e:
                failed.append(f"{p.name}: {e}")
        return removed, failed

    def clean_after_mux(self) -> tuple[list[str], list[str]]:
        """Delete the binaries a muxed dub no longer needs. Returns (removed, failed) as
        workdir-relative names; never raises.

        Five targets and nothing else: source.mkv, source.wav, source_bed.wav, dub_ru.wav and
        segments/ whole. Everything textual stays — transcript, translation, subtitles, reports,
        timings, the sidecar — and so does output.mkv, the finished result. Nothing rebuilds from
        output.mkv: a later dub of this video starts with a download that fetches the source again.

        segments/manifest.json goes FIRST, and while it cannot be removed no unit wav is touched.
        A manifest whose unit wavs are gone is the 2026-08-04 shape: synthesize fast-skips on it
        and the next assemble has no audio to place. Without the manifest synthesize is simply
        not done, so a later run re-renders the units instead of trusting a list of missing files.
        """
        removed: list[str] = []
        failed: list[str] = []

        try:
            self.seg_manifest.unlink(missing_ok=True)
            if self.segments_dir.is_dir():
                shutil.rmtree(self.segments_dir)
                removed.append("segments/")
        except OSError as e:
            failed.append(f"segments/: {e}")
        for path in (self.dub_audio, self.source_bed, self.source_audio, self.source_video):
            try:
                if path.exists():
                    path.unlink()
                    removed.append(path.name)
            except OSError as e:
                failed.append(f"{path.name}: {e}")
        return removed, failed
