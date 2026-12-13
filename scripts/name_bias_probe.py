"""Does a name list on Parakeet's input fix proper nouns without changing the rest of the text?

RUNS IN `.venv-parakeet`: every decode is a fresh child process of this same script, which loads
the model the way `parakeet_worker.py` does (local attention), gates the wav with the worker's
Silero VAD, decodes the worker's windows and stitches them, with no second read of uncovered
speech. The parent starts with `host_guard.require_idle()` and stops when the card reads busy
before a decode (`--allow-busy-gpu` opts out).

    .venv-parakeet\\Scripts\\python.exe -X utf8 scripts\\name_bias_probe.py
    .venv-parakeet\\Scripts\\python.exe -X utf8 scripts\\name_bias_probe.py --data-root D:\\code\\overdub

Branches: `stock` leaves the model's decoding config as loaded; `a0.5`, `a1.0`, `a2.0` set
`greedy.boosting_tree` (NeMo's BoostingTreeModelConfig: the name list as `key_phrases_list`,
`use_triton=False`, every other field at its NeMo default) and `greedy.boosting_tree_alpha` to
that value, through `change_decoding_strategy`. Each decode records whether the live decoder
holds a boosting model after the transcribe call, so "no change" cannot hide "boosting off".
`a0.0` is a control and never a candidate: the same list at alpha 0. A boosting model switches
NeMo's TDT decoder off CUDA graphs, so every list branch decodes in another mode than stock;
at alpha 0 the mode change is all that differs.

Name list per video: Claude, Claude Code, Anthropic, plus the words of the video's title and
channel (`source.info.json`) that start with a capital, have at least 4 letters and are not stop
words. The whole title is never a phrase.

Videos and wavs (under --data-root):
  vLIDHi-1PVU   work-exp/name-bias/vLIDHi-1PVU/source.wav  (fetched audio-only, 16 kHz mono)
  2YCaBqP8muw   work-exp/parakeet/fixture/2YCaBqP8muw/source.wav
  RyvXxApfHkk   work-exp/parakeet/fixture/RyvXxApfHkk/source.wav  (the regression control)
The first wav is not kept anywhere else; fetch it again with
    yt-dlp -f bestaudio -o "work-exp/name-bias/vLIDHi-1PVU/source.audio.%(ext)s" <url>
    ffmpeg -i <that file> -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le -f wav <wav>

Counting, per decode: a word counts as `claude` when, lower-cased and stripped of edge
punctuation and a possessive 's, it is `claude` or `claudes` (the possessive without its
apostrophe, as the text diff masks it); `cloud`, `clawd` and `claud` are counted the same
way as candidate mishearings, each apart, in every casing and again capitalised only (no hand
relabelling of "cloud computing").

Noise and damage: the words outside the list are the decode's raw word texts minus every word
that normalises to a word of the name list (also with a bare trailing s, Parakeet's possessive
without an apostrophe) or to a candidate mishearing. A diff between two
decodes is the number of words difflib's opcodes replace, insert or delete between their outside
sequences. Noise of a branch on a video: the diffs of every pair of its decodes. Damage: the diffs
of every (branch decode, stock decode) pair.

Verdict, per video and branch against stock:
  gain        median `claude` of the branch minus median `claude` of stock
  spread      the larger of the two branches' max-min `claude` over their decodes
  name win    gain > spread
  not worse   median `claude` of the branch >= median of stock
  text ok     median damage <= noise band, the larger of the two branches' largest pairwise noise
A branch is to be adopted when every decode succeeded, it is not worse on all three videos, its
text is ok on all three, and it wins on names on at least one video. The verdict is "внедрять"
when some branch is to be adopted, otherwise "не внедрять".

Every decode is appended to <out>/rows.jsonl as it returns, so a stopped run resumes where it
left off; summary.json and the printed report are folded from it at the end.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import difflib
import itertools
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import host_guard  # noqa: E402

FIXED_PHRASES = ["Claude", "Claude Code", "Anthropic"]
CANDIDATES = ("cloud", "clawd", "claud")
VIDEOS = {
    "vLIDHi-1PVU": Path("work-exp/name-bias/vLIDHi-1PVU/source.wav"),
    "2YCaBqP8muw": Path("work-exp/parakeet/fixture/2YCaBqP8muw/source.wav"),
    "RyvXxApfHkk": Path("work-exp/parakeet/fixture/RyvXxApfHkk/source.wav"),
}
BRANCHES = {"stock": None, "a0.0": 0.0, "a0.5": 0.5, "a1.0": 1.0, "a2.0": 2.0}
# Not a candidate. Any boosting model switches NeMo's TDT decoder off CUDA graphs (it logs
# "Fusion model used that is incompatible with CUDA graphs"), so every list branch also decodes
# in another mode than stock. At alpha 0 the list adds nothing to a score, which leaves the
# mode change alone: a text difference this branch shares is the mode's, not the list's.
CONTROL_BRANCHES = {"a0.0"}
STOP_WORDS = {
    "about", "after", "also", "been", "before", "being", "does", "doing", "each", "even",
    "from", "have", "here", "into", "just", "like", "made", "make", "many", "more", "most",
    "much", "only", "other", "over", "should", "some", "such", "than", "that", "their", "them",
    "then", "there", "these", "they", "this", "those", "through", "very", "want", "were",
    "what", "when", "where", "which", "while", "will", "with", "would", "your", "yours",
}
CHILD_TIMEOUT_SEC = 900.0
SETTLE_SEC = 60.0
_EDGE = re.compile(r"^[^\w]+|[^\w]+$")


# ---------------------------------------------------------------- pure folding (tested)

def norm(text: str) -> str:
    """Lower-case, edge punctuation off, a trailing possessive 's (straight or curly) off."""
    t = _EDGE.sub("", text.lower().replace("\u2019", "'"))
    if t.endswith("'s"):
        t = t[:-2]
    return _EDGE.sub("", t)


def title_words(*texts: str) -> list[str]:
    """Words of the title and channel worth a place in the list: a capital first letter, at
    least 4 letters, not a stop word; first spelling kept, in order of appearance."""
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


def phrase_list(title: str, channel: str) -> list[str]:
    phrases = list(FIXED_PHRASES)
    have = {p.lower() for p in phrases}
    for w in title_words(title, channel):
        if w.lower() not in have:
            have.add(w.lower())
            phrases.append(w)
    return phrases


def mask_set(phrases: list[str]) -> set[str]:
    """Normalised words that the outside-the-list diff ignores: the list's words, each also with
    a bare trailing s (Parakeet writes "Anthropics models", a possessive without its apostrophe,
    which `norm` cannot tell from a plural), and the candidate mishearings (a Cloud -> Claude fix
    is the wanted change, not damage)."""
    words = {norm(w) for p in phrases for w in p.split()}
    return words | {w + "s" for w in words} | set(CANDIDATES)


def count_names(words: list[dict], phrases: list[str]) -> dict:
    """{"claude", "cloud", "clawd", "claud", "capital", "list"} for one decode. The candidates
    count every casing; "capital" counts them again only where the word starts with a capital
    letter ("Cloud", not "cloud"), the form a misheard name takes mid-sentence. `claude` takes
    "Claudes" too, Parakeet's possessive without an apostrophe, the form `mask_set` hides from
    the text diff: a name it neither counts nor diffs would be seen nowhere."""
    normed = [norm(w["text"]) for w in words]
    out = {"claude": normed.count("claude") + normed.count("claudes")}
    for c in CANDIDATES:
        out[c] = normed.count(c)
    out["capital"] = {c: sum(1 for w, n in zip(words, normed)
                             if n == c and _EDGE.sub("", w["text"])[:1].isupper())
                      for c in CANDIDATES}
    listed = sorted({norm(w) for p in phrases for w in p.split()} - {"claude"})
    out["list"] = {w: normed.count(w) for w in listed}
    return out


def outside(words: list[dict], mask: set[str]) -> list[str]:
    return [w["text"] for w in words if norm(w["text"]) not in mask]


def diff_count(a: list[str], b: list[str]) -> int:
    if a == b:
        return 0
    n = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "replace":
            n += max(i2 - i1, j2 - j1)
        elif tag == "insert":
            n += j2 - j1
        elif tag == "delete":
            n += i2 - i1
    return n


def _median(xs):
    return statistics.median(xs) if xs else None


def fold_cell(rows: list[dict], stock_rows: list[dict], mask: set[str], is_stock: bool) -> dict:
    """One (video, branch): counts per decode, noise, damage against stock, the three checks."""
    ok = [r for r in rows if not r.get("error")]
    ok_stock = [r for r in stock_rows if not r.get("error")]
    cell = {"decodes": len(rows), "errors": [r["error"] for r in rows if r.get("error")],
            "claude": [r["counts"]["claude"] for r in ok],
            **{c: [r["counts"][c] for r in ok] for c in CANDIDATES},
            "capital": {c: [r["counts"]["capital"][c] for r in ok] for c in CANDIDATES},
            "list":[r["counts"]["list"] for r in ok],
            "n_words": [r["n_words"] for r in ok],
            "fusion_engaged": [r.get("fusion_engaged") for r in ok],
            "cuda_graphs": [r.get("cuda_graphs") for r in ok]}
    outs = [outside(r["words"], mask) for r in ok]
    cell["noise"] = [diff_count(a, b) for a, b in itertools.combinations(outs, 2)]
    if is_stock:
        return cell
    souts = [outside(r["words"], mask) for r in ok_stock]
    cell["damage"] = [diff_count(a, b) for a in outs for b in souts]
    s_claude = [r["counts"]["claude"] for r in ok_stock]
    s_noise = [diff_count(a, b) for a, b in itertools.combinations(souts, 2)]
    if not cell["claude"] or not s_claude:
        cell["checks"] = None
        return cell
    gain = _median(cell["claude"]) - _median(s_claude)
    spread = max(max(cell["claude"]) - min(cell["claude"]), max(s_claude) - min(s_claude))
    band = max(cell["noise"] + s_noise + [0])
    cell["checks"] = {
        "gain": gain, "spread": spread, "name_win": gain > spread, "not_worse": gain >= 0,
        "damage_median": _median(cell["damage"]), "noise_band": band,
        "text_ok": _median(cell["damage"]) <= band,
    }
    return cell


def fold(rows: list[dict], phrases: dict[str, list[str]]) -> dict:
    """All rows -> {"cells": {video: {branch: cell}}, "branches": {branch: verdict}, "verdict"}."""
    cells: dict = {}
    for vid in VIDEOS:
        mask = mask_set(phrases.get(vid, FIXED_PHRASES))
        stock = [r for r in rows if r["video"] == vid and r["branch"] == "stock"]
        cells[vid] = {b: fold_cell([r for r in rows if r["video"] == vid and r["branch"] == b],
                                   stock, mask, b == "stock") for b in BRANCHES}
        # Beside the verdict, not in it: the list branches against the control, i.e. what the
        # list changes once the CUDA-graph mode it forces is the same on both sides.
        outs = {b: [outside(r["words"], mask) for r in rows
                    if r["video"] == vid and r["branch"] == b and not r.get("error")]
                for b in BRANCHES}
        for ctrl in CONTROL_BRANCHES:
            for b in BRANCHES:
                if b != "stock" and b not in CONTROL_BRANCHES:
                    cells[vid][b][f"damage_vs_{ctrl}"] = [diff_count(x, y) for x in outs[b]
                                                          for y in outs[ctrl]]
    branches = {}
    for b in BRANCHES:
        if b == "stock" or b in CONTROL_BRANCHES:
            continue
        per =[cells[v][b] for v in VIDEOS]
        errors = sum(len(c["errors"]) for c in per)
        checks = [c.get("checks") for c in per]
        adopt = (not errors and all(checks)
                 and all(c["not_worse"] and c["text_ok"] for c in checks)
                 and any(c["name_win"] for c in checks))
        branches[b] = {"errors": errors, "adopt": adopt,
                       "gain_total": sum(c["gain"] for c in checks if c)}
    winners = [b for b, v in branches.items() if v["adopt"]]
    best = max(winners, key=lambda b: branches[b]["gain_total"]) if winners else None
    return {"cells": cells, "branches": branches,
            "verdict": "внедрять" if best else "не внедрять", "best": best}


def flatten(d, prefix: str = "") -> dict:
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(flatten(v, f"{prefix}{k}."))
    else:
        out[prefix.rstrip(".")] = d
    return out


def config_diff(stock_cfg: dict, biased_cfg: dict) -> dict:
    """{key: [stock, biased]} for every flattened decoding key whose value differs."""
    a, b = flatten(stock_cfg), flatten(biased_cfg)
    return {k: [a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


def latest_rows(rows: list[dict]) -> list[dict]:
    """The last row of each (rep, video, branch): a decode retried after an error replaces it,
    and one that failed again keeps the newer error. rows.jsonl keeps every attempt."""
    last = {}
    for r in rows:
        last[(r["rep"], r["video"], r["branch"])] = r
    return list(last.values())


def pending(reps: int, rows: list[dict]) -> list[tuple[int, str, str]]:
    """The plan minus the decodes whose latest row succeeded; a failed one is run again."""
    done = {(r["rep"], r["video"], r["branch"]) for r in latest_rows(rows) if not r.get("error")}
    return [t for t in plan(reps) if t not in done]


def plan(reps: int) -> list[tuple[int, str, str]]:
    """(rep, video, branch) in round-robin order: each repeat runs every video, and the branch
    order rotates by one per video and per repeat, so no branch always runs first."""
    names = list(BRANCHES)
    out = []
    for rep in range(reps):
        for k, vid in enumerate(VIDEOS):
            shift = (rep + k) % len(names)
            for b in names[shift:] + names[:shift]:
                out.append((rep, vid, b))
    return out


# ---------------------------------------------------------------- child: one decode

def child(args) -> int:
    import nemo
    from omegaconf import OmegaConf, open_dict

    import parakeet_worker as pw

    phrases = json.loads(args.phrases)
    t0 = time.perf_counter()
    model = pw._load_model("local")
    load_sec = time.perf_counter() - t0
    stock_cfg = OmegaConf.to_container(model.cfg.decoding, resolve=True)
    if args.alpha is not None:
        cfg = copy.deepcopy(model.cfg.decoding)
        with open_dict(cfg):
            cfg.greedy.boosting_tree = {"key_phrases_list": phrases, "use_triton": False}
            cfg.greedy.boosting_tree_alpha = args.alpha
        model.change_decoding_strategy(cfg, verbose=False)

    audio, duration = pw._read_wav(Path(args.wav))
    blocks = pw.speech_blocks(audio)
    if blocks is None:
        raise RuntimeError("silero-vad unavailable: the probe decodes behind the worker's gate only")
    wins = [(b0 + s, b0 + e) for b0, b1 in blocks for s, e in pw._windows(b1 - b0)]
    t1 = time.perf_counter()
    per_window = []
    for start, end in wins:
        clip = audio[int(start * 16000):int(end * 16000)]
        res = model.transcribe([clip], timestamps=True, batch_size=1, verbose=False)
        per_window.append((start, end, pw._to_words(res[0], start)))
    words = pw._stitch(per_window)
    decode_sec = time.perf_counter() - t1

    computer = getattr(model.decoding.decoding, "decoding_computer", None)
    fusion = getattr(computer, "fusion_models", None) or []
    used_cfg = OmegaConf.to_container(model.cfg.decoding, resolve=True)
    doc = {
        "nemo_version": nemo.__version__,
        "model": pw.MODEL_ID,
        "stock_strategy": stock_cfg.get("strategy"),
        "stock_decoding": stock_cfg,
        "used_decoding": used_cfg,
        "fusion_engaged": bool(fusion),
        "fusion_models": [type(m).__name__ for m in fusion],
        "fusion_alpha": list(getattr(computer, "fusion_models_alpha", None) or []),
        "cuda_graphs": getattr(computer, "allow_cuda_graphs", None),
        "load_sec": round(load_sec, 2),
        "decode_sec": round(decode_sec, 2),
        "audio_sec": round(duration, 1),
        "windows": len(wins),
        "words": [{"text": w["text"], "start": w["start"], "end": w["end"]} for w in words],
    }
    # default=str: the resolved decoding config carries enum members (BlankLMScoreMode).
    Path(args.result).write_text(json.dumps(doc, ensure_ascii=False, default=str),
                                 encoding="utf-8")
    return 0


# ---------------------------------------------------------------- parent

def video_phrases(data_root: Path, vid: str) -> tuple[list[str], dict]:
    for p in (data_root / "work" / vid / "source.info.json",
              (data_root / VIDEOS[vid]).parent / "source.info.json"):
        if p.exists():
            info = json.loads(p.read_text(encoding="utf-8"))
            title, channel = info.get("title") or "", info.get("channel") or ""
            return phrase_list(title, channel), {"title": title, "channel": channel,
                                                 "info": str(p)}
    raise SystemExit(f"{vid}: no source.info.json under {data_root / 'work' / vid} or beside "
                     "its wav — the name list is built from the title and channel")


def settle_or_stop(allow_busy: bool) -> dict:
    """Wait up to SETTLE_SEC for the guard to read idle (the previous decode leaves the clock up
    for a few seconds), then stop the run when it still reads busy."""
    t0 = time.perf_counter()
    while True:
        v = host_guard.verdict(host_guard.sample())
        if not v["busy"] or time.perf_counter() - t0 > SETTLE_SEC:
            break
        time.sleep(5)
    if v["busy"] and not allow_busy:
        print(host_guard.describe(v), file=sys.stderr)
        raise SystemExit("card busy before a decode — the run stops here; rows so far are kept "
                         "and a rerun with the same --out resumes")
    return v


def run_child(wav: Path, alpha, phrases: list[str], result: Path) -> tuple[dict | None, str | None]:
    argv = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--child",
            "--wav", str(wav), "--phrases", json.dumps(phrases), "--result", str(result)]
    if alpha is not None:
        argv += ["--alpha", str(alpha)]
    result.unlink(missing_ok=True)
    try:
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=CHILD_TIMEOUT_SEC,
                           env=dict(os.environ, PYTHONUTF8="1"))
    except subprocess.TimeoutExpired:
        return None, f"timeout after {CHILD_TIMEOUT_SEC:.0f}s"
    if p.returncode != 0 or not result.exists():
        tail = [ln for ln in (p.stderr or "").splitlines() if ln.strip()][-6:]
        return None, f"exit {p.returncode}: " + " | ".join(tail)
    return json.loads(result.read_text(encoding="utf-8")), None


def report(summary: dict) -> str:
    lines = [f"date {summary['date']}  NeMo {summary.get('nemo_version')}  stock strategy "
             f"{summary.get('stock_strategy')}  decodes per cell >= {summary['reps']}",
             f"boosting: {json.dumps(summary.get('boosting'), ensure_ascii=False)}",
             f"decoding keys stock vs biased (besides boosting): "
             f"{json.dumps(summary.get('config_diff_other'), ensure_ascii=False)}"]
    f = summary["fold"]
    for vid, cells in f["cells"].items():
        lines.append(f"[{vid}] list: {', '.join(summary['phrases'][vid])}")
        for b, c in cells.items():
            cand = " ".join(f"{k}={c[k]} (capital {c['capital'][k]})" for k in CANDIDATES)
            listed = {}
            for d in c["list"]:
                for k, n in d.items():
                    listed.setdefault(k, []).append(n)
            lines.append(f"   {b:6} claude={c['claude']} {cand} words={c['n_words']} "
                         f"noise={c['noise']} fusion={c['fusion_engaged']} "
                         f"cuda_graphs={c['cuda_graphs']}"
                         + (f" ERRORS {c['errors']}" if c["errors"] else ""))
            lines.append(f"          list words {json.dumps(listed, ensure_ascii=False)}")
            if "damage" in c:
                lines.append(f"          damage vs stock={c['damage']}  checks={c.get('checks')}")
            for ctrl in CONTROL_BRANCHES:
                if f"damage_vs_{ctrl}" in c:
                    lines.append(f"          damage vs {ctrl}={c[f'damage_vs_{ctrl}']}")
    for b, v in f["branches"].items():
        lines.append(f"[{b}] adopt={v['adopt']} errors={v['errors']} gain_total={v['gain_total']}")
    lines.append(f"VERDICT: {f['verdict']}" + (f" (best {f['best']})" if f["best"] else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-root", type=Path, default=ROOT,
                    help="checkout whose work/ and work-exp/ hold the wavs and source.info.json")
    ap.add_argument("--out", type=Path, help="default <data-root>/work-exp/name-bias/probe")
    ap.add_argument("--reps", type=int, default=3, help="decodes per branch x video (>= 3)")
    ap.add_argument("--allow-busy-gpu", action="store_true",
                    help="decode on a card the guard reads busy")
    ap.add_argument("--fold-only", action="store_true", help="fold rows.jsonl, decode nothing")
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--wav", help=argparse.SUPPRESS)
    ap.add_argument("--alpha", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--phrases", help=argparse.SUPPRESS)
    ap.add_argument("--result", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.child:
        return child(args)
    if args.reps < 3:
        ap.error("--reps must be at least 3")

    data_root = args.data_root.resolve()
    out = (args.out or data_root / "work-exp" / "name-bias" / "probe").resolve()
    out.mkdir(parents=True, exist_ok=True)
    rows_path = out / "rows.jsonl"
    guard_start = None if args.fold_only else host_guard.require_idle(allow_busy=args.allow_busy_gpu)

    rows = []
    if rows_path.exists():
        rows = [json.loads(ln) for ln in rows_path.read_text(encoding="utf-8").splitlines() if ln]

    phrases, sources = {}, {}
    for vid, rel in VIDEOS.items():
        # A fold reads rows only: the wav may be gone (work-exp/ is consumable), and the list
        # each decode ran with is in its row.
        recorded = next((r["phrases"] for r in reversed(rows)
                         if r["video"] == vid and r.get("phrases")), None)
        if args.fold_only and recorded:
            phrases[vid], sources[vid] = recorded, {"info": "rows.jsonl"}
            continue
        if not args.fold_only and not (data_root / rel).exists():
            raise SystemExit(f"{vid}: no wav at {data_root / rel} — --help says how to fetch it")
        phrases[vid], sources[vid] = video_phrases(data_root, vid)

    todo = [] if args.fold_only else pending(args.reps, rows)
    for k, (rep, vid, branch) in enumerate(todo, 1):
        guard = settle_or_stop(args.allow_busy_gpu)
        alpha = BRANCHES[branch]
        t0 = time.perf_counter()
        doc, err = run_child(data_root / VIDEOS[vid], alpha, phrases[vid], out / "child.json")
        row = {"rep": rep, "video": vid, "branch": branch, "alpha": alpha,
               "phrases": phrases[vid],
               "at": datetime.datetime.now().isoformat(timespec="seconds"),
               "client_sec": round(time.perf_counter() - t0, 1),
               "guard_mem_mib": guard.get("mem_used"), "guard_sm_mhz": guard.get("sm_clock")}
        if err:
            row["error"] = err
        else:
            words = doc.pop("words")
            row.update(doc, words=words, n_words=len(words),
                       counts=count_names(words, phrases[vid]))
        with open(rows_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        rows.append(row)
        print(f"  [{k}/{len(todo)}] {vid} {branch} rep {rep}: "
              + (f"ERROR {err}" if err else
                 f"claude {row['counts']['claude']} cloud {row['counts']['cloud']} "
                 f"words {row['n_words']} fusion {row['fusion_engaged']}"), file=sys.stderr)

    rows = latest_rows(rows)
    ok = [r for r in rows if not r.get("error")]
    stock_row = next((r for r in ok if r["branch"] == "stock"), None)
    biased_row = next((r for r in ok if r["branch"] != "stock"), None)
    cdiff = (config_diff(stock_row["used_decoding"], biased_row["used_decoding"])
             if stock_row and biased_row else {})
    summary = {
        "date": datetime.date.today().isoformat(),
        "reps": args.reps,
        "nemo_version": (ok[0]["nemo_version"] if ok else None),
        "stock_strategy": (ok[0]["stock_strategy"] if ok else None),
        "stock_decoding": (ok[0]["stock_decoding"] if ok else None),
        "boosting": ((biased_row or {}).get("used_decoding") or {}).get("greedy", {}).get(
            "boosting_tree"),
        "alphas": {b: a for b, a in BRANCHES.items()},
        "config_diff_other": {k: v for k, v in cdiff.items()
                              if not k.startswith("greedy.boosting_tree")},
        "guard_start": guard_start,
        "phrases": phrases,
        "sources": sources,
        "fold": fold(rows, phrases),
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    print(report(summary))
    print(f"[out] {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
