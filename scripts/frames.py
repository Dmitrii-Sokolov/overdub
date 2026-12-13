r"""Pick the frames of a local video worth reading for a digest and save them as JPEGs.

    .venv-asr\Scripts\python.exe -X utf8 scripts\frames.py <video> --out <dir>

Writes NNN_HH-MM-SS.jpg (at most MAX_WIDTH px wide, a smaller picture is not scaled up) and
frames.json beside them: a list of {t_sec, clock, file, score} in time order. `clock` is the
timecode a digest cites (M:SS, H:MM:SS past the hour); `score` is ffmpeg's scene-change score,
null for a frame of the even grid.

How the frames are chosen:
- candidates are the frames ffmpeg's scene filter passes (`select='gt(scene,0.3)'`), their time
  read off `showinfo` and their score off `metadata=print`;
- no two kept frames lie closer than WINDOW_SEC: the highest score wins its neighbourhood, an
  earlier frame wins a tie;
- more than MAX_FRAMES left: the MAX_FRAMES highest scores, put back in time order;
- fewer than MIN_FRAMES left: the scene frames give way to an even grid with a step of
  max(duration / GRID_PARTS, WINDOW_SEC), each frame in the middle of its step. The duration
  is the video stream's; when the probe names none, it is read off the stream's packets.

A file with no video stream, or whose only picture is cover art (`attached_pic`), gets an empty
frames.json and exit code 0: an audio-only input simply has no frames. A missing ffmpeg or
ffprobe is an error. A frame ffmpeg cannot cut (a seek past the picture's last frame) is left
out with a [warn] and the rest are kept; a video stream that yields no frame at all is an error,
exit code 1, so it is never mistaken for an audio-only file.

The output directory is not emptied first, so a JPEG from an earlier run into the same directory
can lie beside the new ones; frames.json is the list of this run's frames.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from overdub.stages.download import _tool_exe          # noqa: E402

SCENE_THRESHOLD = 0.3
WINDOW_SEC = 20.0
MAX_FRAMES = 30
MIN_FRAMES = 5
GRID_PARTS = 20
MAX_WIDTH = 1280
JPEG_Q = 3

_PTS_TIME = re.compile(r"\bpts_time:\s*(-?[\d.]+)")
_SCORE = re.compile(r"lavfi\.scene_score=(-?[\d.]+)")


def clock(sec: float) -> str:
    """M:SS, or H:MM:SS past the hour: the timecode form the digest prompt cites."""
    t = int(sec)
    h, m, s = t // 3600, (t // 60) % 60, t % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def file_name(n: int, sec: float) -> str:
    t = int(sec)
    return f"{n:03d}_{t // 3600:02d}-{(t // 60) % 60:02d}-{t % 60:02d}.jpg"


def parse_scene_log(log: str) -> list[tuple[float, float]]:
    """ffmpeg's stderr from `select,showinfo,metadata=print` → [(pts_time, score)] in log order.
    showinfo prints a frame's time before metadata prints its score, so each score belongs to
    the last time seen. A metadata line also carries a `pts_time:`, which names the same frame."""
    out: list[tuple[float, float]] = []
    t = None
    for line in log.splitlines():
        if "lavfi.scene_score" in line:
            m = _SCORE.search(line)
            if m and t is not None:
                out.append((t, float(m.group(1))))
                t = None
        elif "Parsed_showinfo" in line and (m := _PTS_TIME.search(line)):
            t = float(m.group(1))
    return out


def thin_by_window(cands: list[tuple[float, float]], window: float = WINDOW_SEC
                   ) -> list[tuple[float, float]]:
    """Keep the highest-scored frame of every neighbourhood: a frame stays only when no frame
    already kept, scored higher (or equal and earlier), lies within `window` of it."""
    kept: list[tuple[float, float]] = []
    for t, score in sorted(cands, key=lambda c: (-c[1], c[0])):
        if all(abs(t - k) >= window for k, _ in kept):
            kept.append((t, score))
    return sorted(kept)


def even_grid(duration: float) -> list[float]:
    """Frame times every max(duration / GRID_PARTS, WINDOW_SEC) s, each in the middle of its
    step; a video shorter than half a step gets one frame in its middle."""
    step = max(duration / GRID_PARTS, WINDOW_SEC)
    times, t = [], step / 2
    while t < duration:
        times.append(round(t, 3))
        t += step
    return times or [round(duration / 2, 3)]


def select_frames(cands: list[tuple[float, float]], duration: float | None
                  ) -> list[tuple[float, float | None]]:
    """[(t_sec, score)] in time order; the score is None for a frame of the even grid."""
    kept = thin_by_window(cands)
    if len(kept) > MAX_FRAMES:
        kept = sorted(sorted(kept, key=lambda c: (-c[1], c[0]))[:MAX_FRAMES])
    if len(kept) < MIN_FRAMES and duration:
        return [(t, None) for t in even_grid(duration)]
    return list(kept)


def picture_stream(probe: dict) -> int | None:
    """Index among the video streams (for `-map 0:v:N`) of the first stream that is a picture,
    not cover art; None when there is no such stream."""
    n = 0
    for s in probe.get("streams", []):
        if s.get("codec_type") != "video":
            continue
        if not (s.get("disposition") or {}).get("attached_pic"):
            return n
        n += 1
    return None


def picture_duration(probe: dict, n: int) -> float | None:
    """Length of video stream n: its own duration, else its Matroska DURATION tag, else the
    container's. The container is as long as its longest track, and a dub can outlast the
    picture, so a grid laid over the container's length would seek past the last frame."""
    s = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"][n]
    own = _float(s.get("duration"))
    if own:
        return own
    tag = next((v for k, v in (s.get("tags") or {}).items() if k.upper() == "DURATION"), None)
    if tag:
        try:
            h, m, sec = tag.split(":")
            return int(h) * 3600 + int(m) * 60 + float(sec)
        except ValueError:
            pass
    return _float((probe.get("format") or {}).get("duration"))


def _probe(ffprobe: str, video: Path) -> dict:
    r = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams",
                        "-show_format", str(video)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe exit {r.returncode}: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout or "{}")


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _scene_candidates(ffmpeg: str, video: Path, stream: int) -> list[tuple[float, float]]:
    """Without -copyts ffmpeg already counts pts_time from the file's start (a .ts muxed at a
    100 s offset printed 30 for its cut at 30 s, 2026-12-13), the clock `-ss` seeks on too, so
    the times are used as printed."""
    vf = f"select='gt(scene,{SCENE_THRESHOLD})',showinfo,metadata=print:key=lavfi.scene_score"
    r = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(video), "-map",
                        f"0:v:{stream}", "-vf", vf, "-an", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg scene pass exit {r.returncode}: {r.stderr.strip()[-300:]}")
    return [(max(0.0, t), score) for t, score in parse_scene_log(r.stderr)]


def packet_span(ffprobe: str, video: Path, stream: int) -> float | None:
    """Length of video stream n read off its packets: the last packet's end less the first
    packet's start. Demuxing only, no decoding; asked only when the probe names no duration."""
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", f"v:{stream}",
                        "-show_entries", "packet=pts_time,duration_time", "-of", "csv=p=0",
                        str(video)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    starts, ends = [], []
    for line in (r.stdout or "").splitlines():
        pts, _, dur = line.partition(",")
        if (p := _float(pts)) is not None:
            starts.append(p)
            ends.append(p + (_float(dur) or 0.0))
    return max(ends) - min(starts) if starts and max(ends) > min(starts) else None


def _extract(ffmpeg: str, video: Path, stream: int, t: float, out: Path) -> str | None:
    """Cut one frame into `out`; None on success, else why not. A seek past the last frame
    exits 0 and writes nothing, so the file itself is the proof — and a file of that name left
    by an earlier run into the same folder is removed first, or it would pass for this cut. One
    that cannot be removed (Windows holds it open: a viewer, an antivirus scan) fails this cut
    only."""
    try:
        out.unlink(missing_ok=True)
    except OSError as e:
        return f"an earlier run's {out.name} could not be removed ({e})"
    r = subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(video),
                        "-map", f"0:v:{stream}", "-frames:v", "1",
                        "-vf", f"scale='min({MAX_WIDTH},iw)':-2", "-q:v", str(JPEG_Q), str(out)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode == 0 and out.exists():
        return None
    return f"exit {r.returncode}, {r.stderr.strip()[:200] or 'no frame written'}"


def run(video: Path, out_dir: Path) -> tuple[list[dict], bool]:
    """Choose, cut and list the frames: (what frames.json holds, whether the file has a
    picture at all). A frame that cannot be cut is skipped with a [warn], never the whole run."""
    ffprobe, ffmpeg = _tool_exe("ffprobe"), _tool_exe("ffmpeg")
    probe = _probe(ffprobe, video)
    out_dir.mkdir(parents=True, exist_ok=True)
    stream = picture_stream(probe)
    rows: list[dict] = []
    if stream is not None:
        duration = picture_duration(probe, stream) or packet_span(ffprobe, video, stream)
        cands = _scene_candidates(ffmpeg, video, stream)
        for t, score in select_frames(cands, duration):
            name = file_name(len(rows) + 1, t)
            if why := _extract(ffmpeg, video, stream, t, out_dir / name):
                print(f"[warn] no frame at {clock(t)} ({t:.3f} s): {why}", file=sys.stderr)
                continue
            rows.append({"t_sec": round(t, 3), "clock": clock(t), "file": name,
                         "score": None if score is None else round(score, 3)})
    (out_dir / "frames.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")
    return rows, stream is not None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", type=Path, help="local video file")
    ap.add_argument("--out", type=Path, required=True, help="directory for the JPEGs and frames.json")
    args = ap.parse_args(argv)
    if not args.video.is_file():
        print(f"error: {args.video} is not a file", file=sys.stderr)
        return 2
    try:
        rows, has_picture = run(args.video, args.out)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if not has_picture:
        print(f"{args.video.name}: no video stream, no frames · {args.out / 'frames.json'}")
    elif not rows:
        print(f"error: {args.video.name} has a video stream, but no frame was chosen or cut "
              "(see the [warn] lines; with none, its length could not be read)", file=sys.stderr)
        return 1
    else:
        kind = "even grid" if rows[0]["score"] is None else "scene changes"
        print(f"{args.video.name}: {len(rows)} frames ({kind}) · {args.out / 'frames.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
