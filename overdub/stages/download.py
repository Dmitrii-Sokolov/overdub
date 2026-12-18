"""Download stage: yt-dlp fetches the source, ffmpeg extracts a 16k mono WAV for STT."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from .. import timings
from ..pipeline import Context
from ..workdir import _YT_ID, replace_retry
from .mux import REBUILD_STAGES, smaller_picture_refusal


_DUB_STAGES = frozenset(REBUILD_STAGES) - {"download"}
"""The stages from the unit wavs to the container: a run that names one of them builds toward
output.mkv, the scripts/drain.py tail included, whose mux follows in a child of its own."""


def _smaller_picture_refusal(ctx: Context) -> str | None:
    """smaller_picture_refusal, in a run that builds any part of the dub; None in a run of
    transcript stages alone (`--only download transcribe diarize`).

    The refusal guards output.mkv, and such a run writes no export: refused, it would fail on
    every start over a file it never touches. Its download takes the smaller source.mkv as
    done instead of fetching over it (under --force it fetches again, as --force does
    everywhere), and the next run that builds the dub refuses as before."""
    if ctx.only is not None and not ctx.only & _DUB_STAGES:
        return None
    return smaller_picture_refusal(ctx.work, ctx.url)


def _tool_exe(name: str) -> str:
    """Resolve an external tool to a concrete path, venv Scripts dir first.

    A bare "yt-dlp" in argv resolves via PATH, and running .venv-asr\\Scripts\\python.exe
    does NOT activate the venv — so PATH's yt-dlp 2026.03.17 silently shadowed the
    2026.07.04 installed in .venv-asr (two binaries, the pipeline picked the older one).
    Probing next to sys.executable first pins the venv copy whenever it exists;
    shutil.which handles the .exe/PATHEXT suffixing so this stays a name, not a filename.

    sys.executable is read at CALL time, not import time (tests monkeypatch it), and the
    result is deliberately uncached: a few os.stat calls per video is nothing, while a
    cache would be one more thing tests must remember to reset.

    Missing everywhere → RuntimeError, not a raw WinError 2 out of subprocess: the repo
    rule is "verify availability before assuming; fail with a clear message" — and never
    auto-install."""
    found = shutil.which(name, path=str(Path(sys.executable).parent)) or shutil.which(name)
    if found:
        return found
    raise RuntimeError(
        f"required tool '{name}' not found — looked next to the running python "
        f"({Path(sys.executable).parent}) and on PATH. Install it into .venv-asr or put "
        f"it on PATH; this pipeline never auto-installs."
    )


# yt-dlp's OWN retry knobs, not a loop of our own: it already distinguishes an extractor
# failure from a fragment failure from an HTTP error, and retries each at the right layer.
#
# Measured 2026-07-20: a 12-video audio-only batch lost two videos to `HTTP Error 403: Forbidden`
# and `Video unavailable`, and BOTH downloaded on the next run of the same command, with the
# same yt-dlp binary and the same URLs — transient, not a property of those videos (their
# audio-only formats were verified present afterwards). Stage-major hoists every download into
# the first minutes of a batch, so a queue arrives at YouTube as one burst; that is the shape
# these errors take. The resume contract already covered it — the operator re-ran and the batch
# completed — so this is not a bug fix, it is spending seconds inside the run to save a
# human-initiated re-run later.
#
# `exp=2:60` backs off 2, 4, 8 … capped at 60 s, which is what a rate-limit needs and what a
# fixed sleep gets wrong in both directions.
_RETRY_ARGV = [
    "--retries", "10",
    "--fragment-retries", "10",
    "--extractor-retries", "5",
    "--retry-sleep", "exp=2:60",
]

# WHICH YouTube player client yt-dlp asks for the stream URLs.
#
# Measured 2026-08-14 on yt-dlp 2026.07.04 (the current stable): the default client chain lands on
# `android_vr`, which HAPPILY LISTS format 251 and then serves 403 on the URL it just handed over.
# `ios`/`mweb` skip their formats outright wanting a GVS PO token; `web`/`web_safari` return only
# storyboards. `web_embedded` fetched both a 403-ing archived livestream (MiJa5axnw1g) and a
# control video that the default chain downloads fine (OAu3jkX8dK4), so this is a strict widening,
# not a trade.
#
# Do NOT "improve" this into `default,web_embedded` expecting a fallback. Measured the same day:
# the combined form fails BOTH of those videos. Multiple clients make yt-dlp pool their formats
# and rank them together — it does not retry a second client after a download 403 — so the pool
# just reintroduces the poisoned URL as the best-ranked pick. One client, chosen, is the fix.
# The fallback that does work is sequential — a second process, _run_ytdlp below.
#
# The other thing this is NOT: DRM. The `tv` client reports "this video is drm protected" for the
# control video too, i.e. for a video that downloads — it is YouTube's session-wide tv-client
# experiment (yt-dlp issue #12563) and says nothing about the video in front of you.
_PINNED_CLIENT = "web_embedded"
_CLIENT_ARGV = ["--extractor-args", f"youtube:player_client={_PINNED_CLIENT}"]

# ONE video per workdir, whatever the URL says. A `watch?v=X&list=PL…` URL is a playlist to
# yt-dlp by default, and with the fixed `source.*` output path every entry lands over the one
# workdir named after X — verified 2026-07-24 on a real such URL. The URL reaches this stage as
# the queue line was written (the CLI dedupes by id but passes the line on unchanged), so this is
# the one place that covers every route and every hand-made queue.
_SINGLE_VIDEO_ARGV = ["--no-playlist"]

_YOUTUBE_DOMAINS = ("youtube.com", "youtu.be", "youtube-nocookie.com")

# Extensions that hold a picture when the sidecar names no vcodec. `.webm` is left out: an
# audio-only opus stream is a webm too.
_VIDEO_EXTS = {".mp4", ".m4v", ".mkv", ".mov", ".avi", ".flv", ".wmv", ".ts", ".3gp",
               ".mpg", ".mpeg"}


def _is_youtube(url: str) -> bool:
    """A YouTube video id in the URL, or a host on a YouTube domain or a subdomain of one. A page
    with no video on it (a channel, a playlist, `/@name/live`) is YouTube too, although its workdir
    is named by a hash like any other site's."""
    if _YT_ID.search(url):
        return True
    host = urlsplit(url if "//" in url else "//" + url).hostname or ""
    return any(host == d or host.endswith("." + d) for d in _YOUTUBE_DOMAINS)


def _holds_video(info: dict | None, media: Path) -> bool:
    """Did the fetch deliver a stream with a picture? The sidecar's vcodec answers when it names
    one; a sidecar without it (a direct file link) leaves the answer to the extension."""
    vcodec = info.get("vcodec") if isinstance(info, dict) else None
    if isinstance(vcodec, str) and vcodec:
        return vcodec != "none"
    return media.suffix.lower() in _VIDEO_EXTS


def _run_ytdlp(ctx: Context, args: list[str], *, before_fallback=None) -> None:
    """One fetch with the pinned client; if yt-dlp exits non-zero, ONE more on its default chain.

    The second attempt is a separate process with no client argument at all — the sequential
    form of a fallback, which the pooled `default,web_embedded` form is not (see _CLIENT_ARGV).
    It exists because the pin fails in ways yt-dlp's own retries do not cover: under YouTube's
    SABR experiment the pinned client is handed no usable formats, or a URL that answers 403,
    and a video with two audio tracks failed that way twice in a row while the default chain
    fetched it on the first try (yt-dlp 2026.08.19, 2026-11-06…11-23).

    Only yt-dlp's own exit code asks for it. A missing binary or an OSError is not a client
    problem, and a second failure propagates: this is one more attempt, not a loop.

    `before_fallback` clears whatever the failed attempt left that the second would misread.

    The client that delivered the file goes to detail.download.client, written after success
    only — a workdir with no fetch must not name one."""
    exe = _tool_exe("yt-dlp")
    client = _PINNED_CLIENT
    try:
        subprocess.run([exe, *_RETRY_ARGV, *_CLIENT_ARGV, *args], check=True)
    except subprocess.CalledProcessError as e:
        print(f"[warn] download: yt-dlp exited {e.returncode} with the {_PINNED_CLIENT} client "
              f"— one more attempt with its default client chain")
        if before_fallback is not None:
            before_fallback()
        subprocess.run([exe, *_RETRY_ARGV, *args], check=True)
        client = "default"
    timings.record_stage_detail(ctx.work, "download", client=client)


def _source_stamps(root: Path) -> dict:
    """{path: (mtime_ns, size)} of every `source.*` file in a workdir — the names a video fetch
    writes under. Two snapshots tell what one yt-dlp process created or rewrote."""
    stamps = {}
    for path in root.glob("source.*"):
        try:
            st = path.stat()
        except OSError:                                # gone between the glob and the stat
            continue
        stamps[path] = (st.st_mtime_ns, st.st_size)
    return stamps


class DownloadStage:
    """Fetches the source and produces the two artifacts every later stage keys on.

    TWO GATES, one stage (audio-only mode, DECISIONS 2026-07-20):
      video-ready = source.mkv AND source.wav  — the unchanged full contract, unless source.mkv
                    is smaller than output.mkv in a run that builds the dub: then it is not
                    ready and run() refuses (_smaller_picture_refusal)
      audio-ready = source.wav                 — enough for transcribe, all a transcript pass needs

    `audio_only` is an INSTANCE flag, set by stages.transcribe_only_stages, because that stage
    LIST already differs from the full one: keeping the download variant in the same place means
    "what the mode is" has exactly one definition instead of two that can drift.

    This stage MUST NEVER write sentences.json.
    """

    name = "download"

    def __init__(self, *, audio_only: bool = False) -> None:
        self.audio_only = audio_only

    def done(self, ctx: Context) -> bool:
        """Consequence, deliberate (DECISIONS 2026-07-20): a PROMOTED video (fetched audio-only,
        then run without --transcribe-only) fails the video gate and re-downloads, re-fetching
        the audio bytes inside the merged MKV — ~5% extra traffic in exchange for zero new
        machinery. Do NOT "fix" this by letting the video gate accept source.wav: mux would then
        get a container with no video stream."""
        if self.audio_only:
            return ctx.work.source_audio.exists()
        # A source.mkv smaller than output.mkv is not done in a run that builds the dub: run()
        # refuses on it, so a rebuild stops here, before the GPU stages, on every such run until
        # the operator picks a way out.
        return (ctx.work.source_video.exists() and ctx.work.source_audio.exists()
                and _smaller_picture_refusal(ctx) is None)

    def run(self, ctx: Context) -> None:
        # The whole wall is work: the fetch and the wav extraction both grow with the source, and
        # no model load or worker spawn sits beside them.
        t0 = time.perf_counter()
        if self.audio_only:
            self._fetch_audio(ctx)
        else:
            # Before the fetch as well as after it: fetching again over the smaller source.mkv
            # would be a retry of the download, and the refusal names that as the operator's call.
            self._refuse_smaller_picture(ctx)
            self._fetch_video(ctx)
            self._refuse_smaller_picture(ctx)
        timings.record_stage_detail(ctx.work, "download",
                                    work_sec=round(time.perf_counter() - t0, 3))

    @staticmethod
    def _refuse_smaller_picture(ctx: Context) -> None:
        refusal = _smaller_picture_refusal(ctx)
        if refusal:
            raise RuntimeError(refusal)

    def _fetch_video(self, ctx: Context) -> None:
        w = ctx.work
        before = _source_stamps(w.root)
        sidecars = {p: p.read_bytes() for p in w.info_paths if p.exists()}

        def clear_failed_attempt() -> None:
            # Everything the failed attempt wrote or rewrote goes before the second one starts.
            # Its per-format files and partials are orphans for good once the default chain
            # picks other formats. Its sidecar is named after the container it expected, so
            # under the other name it would sit beside the delivering fetch's own, with nothing
            # to say which of the two describes source.mkv. A finished source.mkv goes too: the
            # next process would call it already downloaded and describe, in a fresh sidecar,
            # formats it never fetched.
            # What was here BEFORE the fetch stays as it was. source.wav is never touched. A
            # sidecar is: on a video promoted from an audio-only pass yt-dlp rewrites that
            # pass's source.info.json before it fetches anything, and removing the rewritten
            # file as the attempt's own would leave the workdir with no title and no duration
            # once the second attempt fails too. So a sidecar that existed before the fetch is
            # put back byte for byte, and only one the attempt created is removed.
            for path, stamp in _source_stamps(w.root).items():
                if before.get(path) == stamp:
                    continue
                if path in sidecars:
                    path.write_bytes(sidecars[path])
                else:
                    path.unlink(missing_ok=True)

        # video kept intact (stream-copied at mux time — never re-encoded)
        _run_ytdlp(
            ctx,
            [
                *_SINGLE_VIDEO_ARGV,
                "-f", "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b",
                "--merge-output-format", "mkv",
                "--write-info-json",
                "-o", str(w.source_video),
                ctx.url,
            ],
            before_fallback=clear_failed_attempt,
        )
        _extract_wav(w.source_video, w.source_audio)

    def _fetch_audio(self, ctx: Context) -> None:
        """Audio only: source.mkv is NEVER written, so the video-ready gate above stays False and
        a later promotion re-runs the full download. Writing a partial container here would pass
        that gate and hand mux a video-less file.

        On YouTube, `-f bestaudio` with NO '/best' tail, unlike the video branch's '/b'. The
        fallback would pull a full progressive VIDEO stream on a source with no audio-only
        format — the mode silently doing the exact thing it exists to prevent, at ~20x the bytes.
        A hard failure there is correct and loud: the video drops out of the batch with a FAIL
        and the operator runs it in full mode deliberately. YouTube always has audio-only formats.

        Every other host gets `bestaudio/best`: a Vimeo video or a podcast page is promised no
        audio-only format, and without the tail such a link could not be transcribed at all.
        When the tail was taken, the stream holds a picture, and a `[warn]` beside the `[audio]`
        line says so; only its first audio track reaches source.wav either way.

        Provenance note, so nobody "fixes" the rewrite later: this wav is decoded from
        bestaudio (typically opus/webm), a promoted video's wav from the ba[ext=m4a] inside the
        MKV. Same YouTube master, same timeline, so sentences.json timestamps — computed on the
        audio-only wav and never recomputed — stay valid and --repair-asr still clips correct
        windows. A repair run performed on the audio-only workdir clipped from bytes that no
        longer exist.
        Rejected alternative: skip the extraction when source.wav already exists. It saves the
        rewrite but leaves a wav from a DIFFERENT fetch as the permanent input to a full run —
        a stale artifact served as current.
        """
        w = ctx.work

        def clear_scraps() -> None:
            # An orphan from a crashed or --force'd fetch, or from the attempt that just failed:
            # a partial file breaks the one-file invariant below, and a leftover sidecar would
            # be renamed into source.info.json in place of the fresh one.
            for stale in w.root.glob("source.audio.*"):
                stale.unlink(missing_ok=True)

        clear_scraps()
        fallback = not _is_youtube(ctx.url)
        _run_ytdlp(
            ctx,
            [
                *_SINGLE_VIDEO_ARGV,
                "-f", "bestaudio/best" if fallback else "bestaudio",
                "--write-info-json",
                "-o", str(w.root / "source.audio.%(ext)s"),
                ctx.url,
            ],
            before_fallback=clear_scraps,
        )
        self._normalize_info_json(w)
        media = [p for p in sorted(w.root.glob("source.audio.*"))
                 if not p.name.endswith(".info.json")]
        if len(media) != 1:
            # Picking the first would silently transcribe whichever container sorted lowest —
            # and on a two-file glob one of them is by definition not what yt-dlp just fetched.
            raise RuntimeError(f"audio download: expected exactly one source.audio.* in {w.root}, "
                               f"got {[p.name for p in media]} — yt-dlp output template changed?")
        print(f"       [audio] {media[0].stat().st_size / 1e6:.1f} MB "
              f"({media[0].suffix or 'n/a'}) → source.wav")
        if fallback and _holds_video(w.info(), media[0]):
            print("[warn] audio download: no audio-only format, so yt-dlp fetched a video stream; "
                  "only its audio goes into source.wav")
        _extract_wav(media[0], w.source_audio)
        media[0].unlink(missing_ok=True)               # the wav is the artifact; the container scrap

    def _normalize_info_json(self, w) -> None:
        """--write-info-json derives the sidecar from the -o template AND the real container ext,
        so an audio fetch lands it as source.audio.<ext>.info.json — a name that NEITHER
        cli._title_of (which probes source.info.json and source.mkv.info.json) NOR
        runreport._build_run_report look at. Left alone, every audio-only workdir pays a 30 s networked
        `yt-dlp --print title` at report time (~50 minutes across a 100-video queue) AND a promoted
        video's run.json silently downgrades video_sec_source from "info_json" to
        "ffprobe"/"sentences". Two silent degradations.

        Renamed after the fact rather than pinned with an `-o infojson:` template: that relies on
        yt-dlp's ext-replacement semantics, which are not stable across versions. A glob + rename
        is version-independent.

        The rename is UNCONDITIONAL when a sidecar exists, deliberately clobbering any
        source.info.json already on disk. The only things that can have written one for such a
        workdir are an earlier audio-only fetch (identical content) and _title_of's backfill, which
        writes `{"title": ...}` and NOTHING ELSE — keeping that one would drop `duration` and
        re-introduce exactly the video_sec_source downgrade this method exists to prevent. The
        fresh sidecar is always the superset.

        A miss WARNS loudly rather than raising — a missing title never justifies failing a video
        whose transcript is fine."""
        for cand in sorted(w.root.glob("source.audio*.info.json")):
            replace_retry(cand, w.info_json)
            return
        if not w.info_json.exists():
            print(f"[warn] audio download: no info.json sidecar for {w.root.name} — title and "
                  f"duration will need a network lookup at report time")


def _extract_wav(src: Path, dst: Path) -> None:
    """16 kHz mono WAV — whisper's input, and the window source --repair-asr clips from.

    tmp + replace_retry, not `ffmpeg -y` straight onto dst: BOTH done() gates are existence
    checks with no checksum, so a run killed mid-extraction (thermals, a 2am reboot) leaves a
    TRUNCATED source.wav that every later resume accepts as complete — transcribe reads it,
    sentences.json comes out short, and nothing ever says so. The audio-only mode is what makes
    this load-bearing: its gate is the first in the pipeline with NO sibling artifact to
    contradict a torn file. Every other large artifact in this repo already goes through
    replace_retry.

    `-map 0:a:0`, because --transcribe-file also lands here with our own MKV: its dub is the
    default track, and ffmpeg's unmapped pick follows that flag to the Russian voice."""
    tmp = dst.parent / (dst.name + ".tmp")
    tmp.unlink(missing_ok=True)                        # orphan from a prior crash
    subprocess.run(
        [
            _tool_exe("ffmpeg"), "-y", "-loglevel", "error",
            "-i", str(src),
            "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            # explicit "-f wav": ffmpeg picks its output muxer from the EXTENSION, and the
            # atomic tmp above ends in ".tmp", which matches no muxer — without this the call
            # dies with "Unable to choose an output format" before writing a byte and takes
            # BOTH branches down (_fetch_video and _fetch_audio land here), i.e. the whole
            # pipeline. Verified against ffmpeg 7.1.1: exit 127 without it.
            # Same hazard the repo already paid for once with soundfile on .../NNNNN.wav.tmp
            # (tts/silero.py passes format="WAV") and already guards at
            # mux.py's "-f matroska" for .mkv.tmp. Do NOT "simplify" by renaming the tmp to
            # source.tmp.wav: that makes correctness depend on a filename this module also
            # globs over (source.audio.*).
            "-f", "wav",
            str(tmp),
        ],
        check=True,
    )
    replace_retry(tmp, dst)
