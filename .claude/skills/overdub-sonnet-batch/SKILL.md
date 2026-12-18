---
name: overdub-sonnet-batch
description: "Run the overdub pipeline with Claude Sonnet as the translator (README route B, the primary translate route). Fixed order: transcribe the batch, translate each video with a Sonnet sub-agent at the translate seam (writes translation.json via scripts/build_translation.py), resume the full pipeline, then produce a human-readable Russian triage report from scripts/run_report.py. Trigger when the user wants to dub a batch/video with Sonnet translation, 'прогони батч через Sonnet', 'переведи Sonnet-ом', 'route B', 'semi-auto translate', or asks how to run overdub with the cloud translator."
---

# overdub — Sonnet translation batch (route B)

The primary translate route (DECISIONS 2026-07-16 + 2026-07-18). Translation is just an
artifact (`work/<id>/translation.json`), so the pipeline stops cleanly at the translate seam
and resumes from it. Sonnet replaces only the LLM call; every downstream invariant stays
identical either side of the seam.

This skill is the orchestrator. Follow the four steps in order — do not improvise the order,
do not skip the helper, do not let a sub-agent hand-write `text_tts`.

## Preconditions (check, fail loud, do not auto-install)

- `.venv-asr` exists; `ffmpeg` on PATH; `yt-dlp` in `.venv-asr` (venv-first resolution, PATH
  fallback, missing → clear error). Silero (the engine since 2026-07-25) runs from `.venv-asr`
  itself — no separate TTS venv. `.venv-demucs` is needed from synthesize onward (step 3, not
  step 1/2) for the default `dub_mix = "bed"`.
- A queue: `queue.txt` (one URL per line, `#` comments and blanks skipped) **or** a single URL.
  A PLAYLIST url is neither. Everything about resolving it is
  [`docs/queue-contract.md`](../../../docs/queue-contract.md) §1-2, a MANDATORY READ before step 1.
- Run everything from the repo root `D:\code\overdub`. Never merge venvs.

A queue whose transcripts already exist (route E ran over it) re-enters THIS skill at **Step 1**
with no cleanup; the mechanics are [`docs/queue-contract.md`](../../../docs/queue-contract.md) §4.

## Step 1 — Resolve the queue, then transcribe the batch (no translation yet)

**Read [`docs/queue-contract.md`](../../../docs/queue-contract.md) now, before anything else.**
Sections 1-3 are this step: who owns `queue.txt`, the `$ids` block and its three load-bearing
guards, the `# playlist:` freshness diff, and the rule that a queue is never shortened, lengthened
or interrupted by a model. Run §1 verbatim, and apply §2 as §1 directs — the trigger lives there,
not here.

**Resolve the queue BEFORE the command, not after** (moved above it 2026-07-24). These checks
used to sit under the run, which made them audits of a download that had already happened: a
malformed line was caught only once its bytes were spent.

Route-B specifics on top of the contract:

- Step 1 prints the workdir per video (`work dir: work\<id>`).
- A URL the `$ids` regex misses is invisible to every gate below, which **at step 3 means that
  video reaches the resume with no translation of its own** — it cannot be dubbed at all.
- Without `-Unique`, two parallel sub-agents race on the same draft file.
- Translating a stale `work/` dir also OVERWRITES its `translation.json`, and experiment baselines
  are unrecoverable — one more reason ids come from the queue.

Then run — **stamped**. Step 4 has to divide the queue's audio by the time the machine actually
spent, and no pipeline artifact records that: the stamps are what step 4, "Capacity", records. The stamp is three lines, costs
nothing, and reads the same whether the command runs in the foreground or the background:

```powershell
$t0 = Get-Date
.venv-asr\Scripts\python.exe -X utf8 -m overdub --batch queue.txt --only download transcribe diarize
"STEP_ELAPSED_S=$([int]((Get-Date) - $t0).TotalSeconds)"
```

Single video: same command with the URL instead of `--batch queue.txt`.

**`diarize` belongs in step 1, never left to step 3** (2026-10-29). On a multi-speaker video it
re-cuts `sentences.json` at every speaker change and `invalidate_downstream` deletes the
translation — so diarizing AFTER the seam throws away a finished Sonnet wave and sends the video
through translate a second time. That happened to six videos on 2026-10-28, every one of them
translated twice. Run here, the re-cut lands before anything is translated. It is also the only
way an already-dubbed workdir from before the stage existed (2026-10-27) gets diarized: such a
video has a current `translation.json`, so `$todo` is empty for it and step 3 is the only other
stage list that contains `diarize` — skip step 3 on a "nothing to do" batch and the video is
never diarized at all. After step 1, a re-cut video has lost its translation and the `$todo`
filter below picks it up like any other.

Produces per video: `work/<id>/sentences.json` — a JSON list of `{id, text, start, end}`,
`id` contiguous from 0, plus a `speaker` on each sentence of a multi-speaker video — and
`work/<id>/diar.json`. That is the sub-agent's input.

**Gate before step 2:** `work/<id>/sentences.json` exists for every id in `$ids`, and so does
`work/<id>/diar.json` while `diarize` is on (`overdub.toml`, default true). With `diarize = false`
the stage never writes `diar.json`: `sentences.json` alone is the input, and the translator reads
every speaker's gender as `unknown`. The batch continues past per-video failures (`FAIL` rows in
the summary) — re-run the same step-1 command until the only `FAIL` rows left are the
deterministic one below; completed stages fast-skip.

**One diarize `FAIL` is deterministic — never re-run step 1 for it.** Its message contains
`sentences.json was rewritten by --repair-asr`: a multi-speaker video whose transcript an earlier
repair rewrote. Every attempt ends the same way after a full diarization pass. Drop that id from
`$ids` for this wave and name it in the report; what to do with the video is the human's call.
This does not shorten the queue (contract §3): the line stays in `queue.txt`, so step 3 meets the
same `FAIL` for it — expected, not a reason to re-run step 3 either.

### Step 1b — Repair the transcript BEFORE translating it (added 2026-07-25)

**SKIP THIS STEP on the shipped config (2026-08-06).** `--repair-asr` is whisper-only now and
REFUSES when `asr_engine` is anything else — its accept gate is "two readings of the clip agree",
which is vacuously true on Parakeet's deterministic decoder, so the mode would splice unverified
text while reporting it as verified (DECISIONS 2026-08-06). Running it on a default batch raises
per video and drags the step's exit code to 1; there is nothing to fix by re-running.

The job it did is not gone, it moved earlier: the transcribe worker finds speech spans it left
uncovered and re-reads them before `sentences.json` is ever written, so a route-B batch arrives at
translate already repaired. Check `holes` / `hole_words_recovered` in the run report instead of
running a sweep. The step below applies only with `asr_engine = "whisper"` set explicitly.

```powershell
$t0 = Get-Date
.venv-asr\Scripts\python.exe -X utf8 -m overdub --batch queue.txt --repair-asr auto
"STEP_ELAPSED_S=$([int]((Get-Date) - $t0).TotalSeconds)"
```

**Cheap, and this is the only position where it is cheap.** `auto` seeds on `dup_adjacent` +
`rate_implausible` read off `sentences.json` alone, loads whisper lazily (a clean sweep never
loads it at all), and is idempotent. Run here and the repaired text flows into translate,
synthesize and the subtitles. Run it after the batch instead — which is what the step-4 narrative
suggests for a single video — and every id renumbers, `invalidate_downstream` deletes
`translation.json`, and that video pays a full re-translate + re-synthesize.

**What it is fixing.** Sentences whose slot is impossibly short for their text, because the SOURCE
timing is invented or the source itself is duplicated — `iWRmtPdFbGw#10` had a 0.46 s slot for
5.2 s of speech, `8zJlKmgMT44#130-133` were four ASR duplicates of one sentence sharing a 5.74 s
slot. That is a whisper defect, not long Russian, which is why repairing it BEFORE translate is
the cheap position: the seeds this sweep keys on (`rate_implausible` on the EN side) are exactly
what such units carry. A unit compressed past ×2 is degraded and past ×4 unintelligible, so the
sweep is worth running even though it usually does nothing.

*(The counts once quoted here — "17 units at ×1.8..×12.5, 10 of them seeded" — were recomputed
2026-07-25 and were wrong: 17 mixed a SENTENCE-row count with units, and ×12.5 was one sentence's
pre-repair figure, since repaired to 2.04. Over all of `work/` the real population is 7 units of
3575, worst 2.63 — and all of it measured at the old grouping. `docs/measurements.md` ("Slot fit") carries the
correction; do not restate a population number here until a Silero batch exists.)*

Skip it only for a queue you have already repaired (`sentences.json` newer than the repair stamp).
A video whose digest `- asr:` line says `alignment collapse suspected` is never a skip.

## Step 2 — Translate each video with a Sonnet sub-agent

**Resume filters first** — a prior interrupted step-2 run may have finished some videos, and the
mtime clauses also catch artifacts gone stale via a re-transcribe or a `--repair-asr` pass. One
filter, because route B asks for one artifact: the translation.

```powershell
$todo = @($ids | Where-Object {
  $t = "work\$_\translation.json"
  -not (Test-Path $t) -or
    (Get-Item "work\$_\sentences.json").LastWriteTime -gt (Get-Item $t).LastWriteTime })
```

**Then drop the videos with NO SPEECH — they need no agent at all** (2026-08-06).
The ASR returned an empty transcript, so there is nothing to translate,
and since that date the pipeline writes their empty `translation.json` itself and ships them
without a dub. Skipping them is pure saving: measured on the 2026-08-04 batch, **32 of 52
sub-agents translated and summarized nothing** because 16 of 26 transcripts were empty.

```powershell
$noSpeech = @(.venv-asr\Scripts\python.exe -X utf8 -c "import json,pathlib,sys
for i in sys.argv[1:]:
    p = pathlib.Path('work')/i/'sentences.json'
    if p.exists() and not json.loads(p.read_text(encoding='utf-8')): print(i)" @ids)
$todo    = @($todo    | Where-Object { $_ -notin $noSpeech })
"no speech, skipped: $($noSpeech.Count)"
```

Do NOT hand-write their `translation.json` to clear the step-3 gate — that is the forged
completion artifact contract §3 forbids. The pipeline is the only producer, and the gate below
already passes for them because `TranslateStage` writes the file on the resume.

**A missing `translation.draft.json` OUTRANKS a present `translation.json`. Always** — the
derived-artifact rule, [`docs/queue-contract.md`](../../../docs/queue-contract.md) §5. Add the
video to `$todo` and re-translate it; do not reason your way out of the contradiction by opening
the derived file.

**Then take the videos that are too large for one agent out of `$todo`** — they skip the per-video
translator and start on the chunked path. The size line and the two commands that apply it are
under "When one agent cannot cover the video" below; run them here, before the announcement, so
that such a video is neither announced for nor handed to the per-video translator.

**Announce the re-translate for the videos about to be respawned** (contract §7) — one command
per video, before the Workflow call and before any drain is started:

```powershell
$todo | ForEach-Object { .venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\$_" --respawn }
```

It creates `translate.pending` and deletes `translate.started` and `translate.done`, and prints
one `[ok]` line per video; a non-zero exit means that video was not announced — do not spawn it.

`translate.pending` is YOURS, not the agent's: it says "this video is being translated again",
and it is the only thing that holds the drain and the step-3 resume back from a video that
already has a current `translation.json` — until the new agent's first write, that video is file
for file a finished one. `build_translation.py` removes the mark when it writes the new
`translation.json`; never remove it yourself to get a video through. The deletions do the other
job: without them the fan-out check below pairs a fresh run with the previous attempt's
timestamps, and a previous attempt's `translate.done` over its old draft reads as a finished pair
the build would take.

`--respawn` does not touch the chunk markers (`translate\<from>-<to>.done`) of a video that
went through the chunked path, and must not: a half-finished chain resumes on them. They are
deleted per job, by `--respawn-chunks` right before the `translate-chunks` call below. A video
once joined from chunks and now sent to the per-video translator therefore keeps its chunk
markers — the mark is what holds it.

### The video reference — how the translator spells names

The ASR mishears names, and the translator carried the mishearing into the subtitles and the dub
(«подкаст Алекса Фридмана» for "Lex Fridman Podcast", 2026-12-15). The video's title, its channel
and the opening of its description usually spell them right, so every translator gets them as a
reference — what it may and may not do with it is the contract's "Video reference" section. A
workflow script cannot read the sidecar, so print the reference per video, already cut, and pass
it in `refs`:

```powershell
$todo | ForEach-Object { .venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\$_" --ref }
```

One JSON line per video, `{"<id>": {"title": …, "channel": …, "description": …}}`: the channel is
the uploader when the page names no channel, the description has its links removed and is cut at
a word to 600 characters, and a field with no text is left out. A video with nothing — no
sidecar, or no text in it — prints `{"<id>": {}}`; keep that entry, it is the video's prompt as
it was before. Copy every member as it stands into one `refs` object keyed by id — the text is
typed into the call, so it is orchestrator generation, at most 600 characters of description per
video plus its title and channel. The workflow cuts a longer description to the same length.
**Both workflows refuse a call in which a video has no entry in `refs`**, before any agent runs:
a reference left out of the call is otherwise invisible, and the drain beside the wave would ship
that video's dub before anyone could notice. So EVERY call carries `refs` for every video it
names: the first wave, the second wave below, the chunked path and a re-run of its chunks alike.
Keep the lines `--ref` printed for the first wave and paste the same members again.

### DO NOT spawn the sub-agents yourself. Run the workflow.

```
Workflow: {name: "translate-batch", args: {ids: [...$todo], root: "D:\\code\\overdub",
  refs: {"<id>": {title: "…", channel: "…", description: "…"}, ...}}}
```

Why never by hand, why the arrays must be real JSON, why the whole queue goes in ONE call, and what
to do when the `Workflow` tool is absent (stop and say so): **[`docs/queue-contract.md`](../../../docs/queue-contract.md)
§6**, which carries the 117-video measurement this step was rebuilt from. The workflow refuses an
empty fan-out rather than reporting success having translated nothing.

**First run, 2026-07-28 (5 videos):** markers 3.5 s apart, a 4694-line / 782-sentence transcript
returned 782/782, `src` on 100% of records in all four drafts, zero `_is_bad` flags, 5/5 muxed —
and step 2 cost the orchestrator 1428 chars against 62% of a window for the hand fan-out it
replaced. Nothing failed, so the `failed` / `incomplete` / second-wave branches below are still
unexercised code: read their output, do not assume it.

**The prompts live in `.claude/workflows/translate-batch.js`, not here.** Edit the script. The
translation contract is no longer pasted into anything either: the sub-agent reads
[`references/translate-contract.md`](references/translate-contract.md) off disk itself (9.1k chars
per spawn) under a MANDATORY-READ rule, and an agent that cannot read it returns `CONTRACT-MISSING`
and stops instead of translating to its own taste.

It returns `{done, failed, incomplete, unclear, dropped, errors, total}`, the lists by id.
`failed` is a `CONTRACT-MISSING`; `incomplete` is an agent that could not cover every id; `unclear`
is an answer whose status line did not parse — **not a failure**, and the disk decides; `dropped` is
an agent with no result at all (it returned nothing, or the runtime lost it). `errors` maps each
`unclear` id to the first 200 characters of what its agent returned.

### Then DRAIN the queue while the wave runs (added 2026-08-06) — replaces the two steps below

**Start this right after the Workflow call returns its task id.** It watches for each video's
`translation.draft.json` and, the moment its agent has FINISHED one, builds that video's
`translation.json` and runs its pipeline to MKV — while the other agents are still writing.
Finished is `draft_ready`: the draft covers every sentence AND the agent's last-action marker
`translate.done` is not older than it (contract §5). A draft that merely exists, complete or not,
is left alone — the agent may still rewrite it. On the 2026-08-06 baseline
the tail was 1145.6 s starting only after a 787.9 s wave had fully finished; draining puts most of
it under the wave.

**Start it as a BACKGROUND COMMAND OF THE SHELL TOOL — the tool call with
`run_in_background: true` — never with `Start-Process`.** The tool reports back when the command
exits and keeps its output; a `Start-Process` child ends without telling anyone. On 2026-10-25 a
drain started that way exited at 01:04 and the pipeline sat idle until 06:40, when step 3 was
started by hand. The exit notification is the signal to read the summary and go on to step 3.

```powershell
.venv-asr\Scripts\python.exe -X utf8 scripts\drain.py --queue queue.txt
```

Single video: `--url <URL>` instead of `--queue queue.txt`. It drains that one video and reads no
queue file, so whatever an earlier run left in `queue.txt` is not touched.

**The line carries no `--timeout` and needs none.** The drain exits when every video is drained
or failed, or on one of two deadlines, both printed in its first lines:

- `--idle-timeout`, default 10800 s (3 h): that long with no video becoming ready and nothing
  running — a tail or a background mux in progress is not idle time. This is the ordinary exit
  when an agent never finishes its draft. The default is longer than a whole chunked wave (7296 s
  on 2026-10-31), but one chain can outlast it by itself (12 links ran 3.11 h on 2026-08-09):
  raise it when a single long chain is the only work the drain will be waiting for.
- `--timeout`, default 28800 s (8 h): the upper bound on the whole run, counted from the start.
  Past it the drain stops waiting.

A deadline that fires gets one more pass over the queue, and the drain stops looking only after a
pass that found nothing ready — so a video that became ready while the drain was inside another
video's tail is drained, not reported `pending`. One window stays open, on the `--timeout` path
only: after that last pass the drain still waits for the muxes it has already started and does not
look at the queue again, so a video that becomes ready during that wait is reported `pending` —
on the same line as any other video still under its mark — and its build is yours to run before
step 3. The idle deadline has no such window: it cannot fire while a mux is running.

**It REPLACES both the `separate` sweep below and the per-video `build_translation.py` loop** —
draining a video runs the build and the tail in that order, so nothing can race on that video's
`timings.json`. Run the two older steps only if you are NOT draining.

Read its final summary. `pending` means no usable draft had appeared when the drain stopped
watching, on either deadline — the agent did not cover every id, or never touched
`translate.done`; a video being RE-translated over a
current `translation.json` waits the same way, from the moment `translate.pending` is created (the
step above, and the per-job one for chunks) until a build removes it, and is never drained on the
old text. A finished video with no mark is drained, whatever markers it has or lacks — one
translated before the markers existed included; its `translation.json` is built again first when
its draft still carries a fresh `translate.done`, and it goes to the tail on its existing
`translation.json` when the build would refuse it (a joined draft, or one from before the
markers). A video whose dub ALREADY SHIPPED gets no tail and no mux when the translation, after
that build, still says what the shipped dub was built from: it is counted `drained` and its only
line is `[skip] <id>` (a video whose tail does run prints `[drain] <id> built — running its tail`
once its build went through; the drain restores no export, so it prints no `[out ]`). Only a
changed text sends a shipped video through the tail again — a fetch of its source included. Step 3 skips the same videos by the same rule, so it runs unchanged after a
drain and costs one line for each video the drain shipped. A `pending` video
is not lost and not finished, and its line says which of three things it waits for:

- **`translate.pending stands`** — the video was announced in step 2 and no build has gone through
  since. That is every video the wave was still writing when the drain stopped watching, every
  one whose agent died or returned `INCOMPLETE`, every chunked one not yet joined, and a mark left
  by a re-translate that was called off. Step 3 holds such a video too (`[hold]`, below), so
  step 3 does NOT pick it up: run its build once its agent is done (`--join` for a chunked one),
  or respawn it — the build removes the mark. A mark over a re-translate that was called off is
  the operator's to delete (contract §7); say so, do not delete it.
- **`no usable draft`** — no mark and no finished draft: the video was never announced. The
  step-3 resume still owes it.
- **`not drained before the STOP`** — a STOP stopped the drain first; the same resume owes it,
  unless the line names the mark instead.

`failed` means the build or the pipeline exited
non-zero for that video, other than exit 3 (a child that honored a STOP: that video stays pending
and the drain stops); the reason is on the line, and it is an ordinary per-video failure, not a
batch one. A build refused on `length_short` fails its video here — the drain cannot pass
`--allow-incomplete` — and keeps its `translate.pending`; it goes to the second wave below. So
does a build refused on the echo (lines that do not start like their own English, below).

Two things it deliberately does not do: it never consumes a `work/STOP` (it stops watching and
leaves the file, because the pipeline is the layer that reports a halt per video), and it never
decides a video is done with — the queue is the human's (queue-contract §3). A video on the
CHUNKED path is also left alone: its draft is derived from the chunk files rather than written by
one agent (§5), so its build stays the orchestrator's.

### The older path: start `separate` while the wave runs (2026-08-06, superseded by the drain)

**Immediately after the Workflow call returns its task id — not after the wave finishes.** The
seam is the one stretch where the GPU is completely free: the step-1 process that held the
Parakeet worker has exited, and the Sonnet agents run off-host. `separate` is the only stage whose
inputs are all already on disk (`source.mkv`, plus a transcript to prove a dub is coming), so it is
the only work available to fill that hole.

**The `.venv-demucs` preflight moved with it.** Step 3 still lists that check, but the first stage
that needs demucs now runs HERE — run it before the sweep, not before the resume:

```powershell
.venv-demucs\Scripts\python.exe -c "import demucs; print('demucs ok')"
```

```powershell
Start-Process -NoNewWindow .venv-asr\Scripts\python.exe `
  -ArgumentList '-X','utf8','-m','overdub','--batch','queue.txt','--only','separate'
```

Measured on the 2026-08-06 baseline: 301.5 s of demucs moved out of the post-translate tail and
into an 811.6 s wave — **12.4% of the whole batch**, the largest single scheduling win available,
and it costs no change to the seam. It fits comfortably: the tail shrinks 1145.6 → 844.1 s.

**One ordering rule, and it is not optional: the sweep must FINISH before
`build_translation.py` runs.** Both write `work/<id>/timings.json` by read-modify-write, so a
genuine overlap silently drops one of the two stage entries — an observability loss with no error
and no flag. Separate takes ~40% of a wave's length, so waiting is normally free; check before
building:

```powershell
Get-Process python -ErrorAction SilentlyContinue | Where-Object { $_.Id -ne $PID }   # expect none
```

A no-speech video is skipped by the stage itself (empty transcript → no dub is coming → no bed),
so this does NOT need the `$noSpeech` list applied to it.

### Verify from disk, not from the run's account

Contract §7 — the rule and what a missing marker does and does not mean. The marker here is
`translate.started`:

```powershell
# 1. every spawned video got a marker — its absence means that agent never started
$todo | Where-Object { -not (Test-Path "work\$_\translate.started") }     # must print nothing
# 2. the markers are SECONDS apart, not ~100 s — gaps near 100 s mean the fan-out did not happen
$todo | Where-Object { Test-Path "work\$_\translate.started" } |
  ForEach-Object { (Get-Item "work\$_\translate.started").LastWriteTime } | Sort-Object |
  Select-Object -First 5
```

The same rule settles `unclear` — run the helper and let the artifact answer.

### Assemble and validate the real artifact

For every id in `$todo` (including `unclear` ones), run the helper — it fills `src_en`/timings,
derives `text_tts` via the pipeline's own normalizer, gates each line through `_is_bad`, and
enforces id-contiguity, so the contract is never left to the agent:

```powershell
$todo | ForEach-Object { .venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\$_" }
```

The helper **exits non-zero and loud**, writing no `translation.json` and leaving
`translate.pending` in place, for exactly these reasons:

- a missing id, an extra id, or a non-contiguous set — the safety net, and why a truncated
  transcript read costs a respawn rather than half a dub;
- `translate.done` missing or older than the draft (checked before the draft is read): that agent
  has not finished (contract §5). Wait for it, or respawn it if it is gone — never touch the
  marker yourself;
- **lines whose echo is not their own English** — every draft record carries `en`, the first three
  words of the English it translates, and the build compares them with `sentences.json` at that
  id, tolerant of an honest echo that dropped a filler or spelled out "gonna". Every mismatch is a
  `[warn]` with its id; 7 of them within 10 lines in a row, or 20% of the video, refuse and name
  every mismatched id: those lines
  were written for other sentences, another video's or shifted off their ids, and the id cannot
  show it. On 2026-10-28 the translators of one wave kept same-named batch files in the
  scratchpad they all share, merged each other's batches, and two shipped dubs carried mostly
  other videos' lines; so the prompts now send every batch into the agent's own draft. A draft
  with no `en` at all (written before the echo) builds with a `[warn]` that it was not checked.
  Such a video goes to the second wave below like a `length_short` one, and a chunked one re-runs
  the chunks that hold the named ids. `--allow-echo-mismatch` builds it anyway, with a `[warn]`,
  and is for a draft a human has read against its English; `--allow-incomplete` does not bypass
  this;
- **15% of the lines or more `length_short`** — Russian under 0.45 of the length of its English,
  the verify stage's own rule (`overdub.completeness.check`). That is the shape of a draft that is
  not this video's translation, is retold, or was taken from another folder: on 2026-10-28 two
  shipped dubs carried another video's lines and every other check passed them. The share is
  printed on every build, with a `[warn]` from 5%. Such a video goes to the second wave below;
  `--allow-incomplete` builds it anyway and is for a draft a human has read against its English,
  never a way to get a batch through.

Each of these is a verdict on the translation itself, and a dub built past it would speak the
wrong text. Everything else is a `[warn]` and never an exit: the `src` vocabulary clamp, each
anomaly printed with its EN source, the count of records that carried a `src` at all — a
source-anomaly problem is a report, and a report never decides whether a video is dubbed. So is
the cross-folder line: a `[warn]` naming every other workdir under `work/` that holds 10% of this
video's lines or more (lines of 30+ characters, case and spacing aside). It never refuses — the
video the lines came from shares them just as much — so read both videos against their English.

**Second wave for whatever did not land.** Re-run the workflow with just those ids, and `refs`
for each of them as in the first wave — the failure is per video, so the re-run is too:

```powershell
$again = @($todo | Where-Object { -not (Test-Path "work\$_\translation.json") -or
  (Test-Path "work\$_\translate.pending") -or
  (Get-Item "work\$_\sentences.json").LastWriteTime -gt (Get-Item "work\$_\translation.json").LastWriteTime })
```

`translate.pending` is in the filter because a video re-translated over an older
`translation.json` keeps that file through a refused build: the mark is what says no build went
through.

**A video whose build was refused on `length_short` or on the echo gets ONE more translator, in
this wave.**
Its agent finished and marked the draft, so announce it again first (`--respawn`, as in the step
above): the previous attempt's draft and `translate.done` read as a finished pair, and the drain
would only rebuild them and fail the video again. If the second translator's build is refused
too, stop for that video and report it — its share and the draft's lines against the English —
rather than spawning a third: two refusals say the problem is not the agent's luck.

**It is cut from `$todo`, never from `$ids`.** `$todo` is the list that went to the per-video
translator: the size filter below has already taken `$big` out of it, and the no-speech filter
the videos with nothing to translate. Neither kind has a `translation.json` at this point — a
`$big` video gets one only when its chunks are joined — so a filter over `$ids` would put each of
them into the second wave and hand a video of 190 000 characters or more to one agent after all,
the attempt the size line exists to skip.

**A second wave is for a `dropped` or `CONTRACT-MISSING` agent, and for a build refused on
`length_short` or on the echo — not for an `INCOMPLETE` one, and not for one that ended on the output limit.** An `INCOMPLETE` video goes straight to the chunked
path below, and so does a video whose agent ended with
`API Error: Claude's response exceeded the 64000 output token maximum` and left no
`work/<id>/translation.draft.json` — the two triggers there. Take both kinds out of `$again`
before the re-run.

The workflow's result does not name the second kind: it sorts ids by the status line an agent
returned, and an agent that died on the limit returned none, so its id arrives in `unclear` when the
agent returned the error as text, or in `dropped` when it returned nothing. What tells it apart is
the error line itself: `errors[<id>]` for an `unclear` one, the agent's output in the workflow run
for a `dropped` one. So for every `dropped` or `unclear` id with no `translation.draft.json`, read
how its agent ended before it goes into a second wave.

### When one agent cannot cover the video (added 2026-08-05)

**Two triggers, each on its FIRST occurrence. Do not re-run the per-video translator for
either.**

**1. ONE `INCOMPLETE` on a video.**
Measured on `7xTGNNLPyMI` (Karpathy, 3.5 h, 2259 sentences): 1200/2258, then 1500/2259 on the
retry — an agent reading a 411 KB transcript and then emitting ~250 KB of JSON, stopping about two
thirds through. That retry cost 29 minutes for information the first attempt had already given
(2026-08-05); the rule used to ask for two rounds and it was wrong.

**2. The agent ended with `API Error: Claude's response exceeded the 64000 output token maximum`
and left no `translation.draft.json`** (owner decision 2026-12-08). No second wave by one agent:
the video goes to the chunked path at once, exactly like an `INCOMPLETE` one. On 2026-09-14 four
videos of 38 ended this way and left nothing behind — 212 to 375 sentences, 23 039 to 32 732
source characters, 20-28 minutes each — and the batch stayed without them until the chunked path
was run by hand. No size predicts it, which is why this is a trigger after the fact and not a
size rule: 23 039 characters died, while `vcgr6oXBihs` at 38 071 and `cc5l66FwpQ4` at 239 013
passed as single agents, and 101 of the 933 transcripts on disk sit between 20 000 and 35 000
characters (counted 2026-12-08). Cutting every video in advance was declined the same day: 3427
agents over those 933 transcripts instead of close to one per video, for a speed gain nobody has
measured.

**Why an `INCOMPLETE` agent stops is NOT established, and chunking does not depend on knowing.**
Context window and a turn/tool-use budget both predict this shape, and INBOX raised the second on
2026-08-04 with the
sharper evidence for it: on that batch the SECOND wave wrote its marker and then produced ZERO new
records, leaving drafts byte-identical to wave 1. The 2026-08-05 retry did make progress
(1200 → 1500), so the two runs do not even agree on the shape. Chunking cuts transcript size, output
volume and turn count at once, which is why it works either way — but do not repeat the window
explanation as fact, and do not design anything narrower on it without confirming the mechanism.

**At 190 000 source characters or more, skip the per-video attempt entirely and start here**
(owner decision 2026-12-08). A video's volume is the English text of all its sentences, counted
in characters — the measure the chunk budget uses — and this command prints it, the number alone:

```powershell
.venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\<id>" --volume
```

Over a queue, in step 2 before the `--respawn` loop:

```powershell
$big  = @($todo | Where-Object {
  [int](.venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\$_" --volume) -ge 190000 })
$todo = @($todo | Where-Object { $_ -notin $big })
"straight to chunks: $($big -join ' ')"
```

`$big` goes through the chunked path below; `$todo` goes to the per-video translator as before.

The line was ~2000 sentences until that decision, and the evidence under it is still the one
count it was drawn from. Corpus of 227 route-B drafts, counted 2026-08-05: exactly one partial
(`477qF6QNSvc`, 1550/2514). At or below 2004 sentences — 223 drafts, zero partial. Above it, four
videos, two of which failed (characters counted 2026-12-09 off the same transcripts):

| sentences | source characters | video | outcome on the per-video translator |
|---|---|---|---|
| 2259 | 214 207 | `7xTGNNLPyMI` | INCOMPLETE twice (1200, then 1500) |
| 2379 | 239 013 | `cc5l66FwpQ4` | complete |
| 2514 | 267 032 | `477qF6QNSvc` | INCOMPLETE (1550) |
| 2829 | 199 312 | `kfM-yu0iQBk` | returned `OK` one id SHORT (2828/2829); completed after a re-run |

**So this is not a failure threshold and must not be quoted as one** — the outcomes do not order by
size in either measure: 239 013 characters sailed through while both 214 207 and 267 032 stalled.
The line is where the odds stop paying for the attempt, resting on the clean lower half (0 of 223
at or below 2004 sentences), not on any claim that a bigger video will fail. INBOX said "do NOT
site a size threshold on this sample" on 2026-08-04 and that warning is about a FAILURE threshold;
this is not one, and the disclaimer above is the whole reason it may be written down at all.

Note what the 2829 row actually shows, because it is the more useful lesson: **an agent's own
completeness status is uncorrelated with completeness.** It said `OK` and was short, and
`build_translation.py`'s hard exit was the only thing between that and a dub missing a sentence.
That is the guardrail earning its keep, and the argument against ever relaxing it.

The 2-in-4 rate above the line is a FLOOR: a video that failed once and passed on a retry is
indistinguishable from a clean success afterwards (the draft is overwritten).
`docs/measurements.md` ("Chunked-translate threshold") carries the evidence.

Switch that video to one agent per CHUNK. The seam does not move: each agent writes the ordinary
draft record shape into `work/<id>/translate/<from>-<to>.json`, and `--join` concatenates them into
`translation.draft.json` before building `translation.json` exactly as before.

```powershell
.venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\<id>" --plan
```

The cut goes by source characters, not sentences: each chunk takes as many sentences as fit
10 000 characters of English text (`--chunk-chars N` to change it), and a sentence is never split,
so a single sentence longer than the budget is a chunk by itself. The last chunk is whatever is
left, however short.

**Before the call, announce the re-translate and delete the `.done` of every chunk in its job
list** (contract §7) — a whole chain or one re-run link alike. A chunk left by a previous attempt,
file and marker both, reads as finished until the new agent's first write lands, so the join loop
below would pass at once and `--join` would build `translation.json` from the old text:

```powershell
# per video $v: $respawn = the <from>-<to> names in THIS call's job list, e.g. '0-371','372-810'
.venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\$v" --respawn-chunks $respawn
```

It creates `translate.pending`, deletes the `.done` of each named chunk and the `translate.done`
an earlier per-video attempt may have left. A name that is not in the video's cut is refused with
nothing written — pass the names `--plan` printed, and the same `--chunk-chars N` if the plan was
made with one. An empty list is a usage error, never a silent per-video `--respawn`. Pass the
variable as `$respawn`, not splatted as `@respawn`: PowerShell splats a one-name string character
by character, and the command refuses the pieces.

`translate.pending` is what holds the DRAIN and the step-3 resume back, exactly as on the
per-video path: a video with a current `translation.json` and no mark goes to its tail, so a chunk
re-run started without the mark is dubbed from the old translation while its agent is still
working. `--join` removes the mark when it writes the new `translation.json`.

Chunks NOT in the list keep their markers. A chunk whose `.done` is not older than its file is
finished, and leaving it out of the job list is how a half-done chain resumes — so never sweep
`translate\*.done` wholesale, and never create a marker by hand.

Feed that cut to the workflow, adding `prev` (the previous chunk's file name) to every job but the
first — that is what carries terminology across a boundary — and the video reference in `refs`,
printed by `--ref` as on the per-video path; every chunk of the video gets it, and for a name it
spells it outranks the previous chunk's file:

```
Workflow: {name: "translate-chunks", args: {root: "D:\\code\\overdub", jobs: [
  {video: "<id>", from: 0, to: 371},
  {video: "<id>", from: 372, to: 810, prev: "0-371.json"}, ...],
  refs: {"<id>": {title: "…", channel: "…", description: "…"}}}}
```

Chunks of one video are CHAINED (chunk N reads N-1's tail for terminology); different videos run in
parallel. Then join and build in one command — same helper, same contract, same `[warn]`s, and
the same refusals, the `length_short` share among them (counted over the whole video, after the
join):

```powershell
.venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\<id>" --join
```

A `length_short` refusal on this path has already written `translation.draft.json` from the
chunks — it is derived, and the next join rewrites it — but no `translation.json`, and
`translate.pending` stays. The share does not say which chunk is wrong: read the short lines
against their English, then announce and re-run the chunks that hold them (`--respawn-chunks`
below, the video's `refs` in the call), once, as the second wave does for a per-video translator.
An echo refusal is the same, except that it names every mismatched id: re-run all the chunks that
hold them.

**Join each video the moment ITS OWN chain completes — do not wait for the workflow to return**
(added 2026-08-09). One call covers every chunked video and reports once, at the end, so an
orchestrator that waits for that notification parks every video's tail behind the SLOWEST chain.
Chains are chained by construction, so their lengths diverge hard: on the 7-video queue of
2026-08-09 (5 chunked videos, 35 chunks) `h7PMmsUb5w0` ran 12 links over 3.11 h while four other
chains landed 0.6-2.5 h earlier. Joining each as it appeared moved **4886 s (1.36 h)** of tail work
under the wave — the drain does the rest by itself, because `--join` leaves a current
`translation.json` not older than its draft and no `translate.pending`,
and the drain starts the tail of such a video without rebuilding (`translation_stands`). `draft_ready` does NOT pass for a joined
video and is not meant to: the joined draft is the script's and carries no `translate.done`.

**A chunk FILE is not a finished chunk — its `.done` marker is, and the join's exit code is the
readiness test.** The agent writes incrementally, so the file exists from its first batch, and it
may rewrite a file that already covers its range; each chunk agent touches
`translate/<from>-<to>.done` as its last action. `--join` exits non-zero and writes nothing unless
every chunk of the plan has a marker not older than its file — listing the chunks that lack one —
which makes it safe to call on a loop and retry until it passes. Two refusals no retry clears:
the one that names chunk files of another cut (the second bullet below) stands until those files
are gone, and the `length_short` refusal (`length_short on N% of lines`, the last line of the
output) and the echo refusal (`lines carry an 'en' that does not start their own English ... ids <ranges>`)
stand until the chunks that hold those lines are translated again — the same finished chunks join
into the same draft every time.

```powershell
$have = @($cut | Where-Object { Test-Path "work\$v\translate\$_.done" })   # $cut = the --plan names
if ($have.Count -eq $cut.Count) {
  # retry on non-zero, except the two refusals above
  .venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\$v" --join
}
```

Four things that bite:

- **`--chunk-chars N` must match between `--plan`, `--respawn-chunks` and `--join`**, or the join
  looks for file names nobody wrote. Pass it to none of them and all use the same default,
  10 000 source characters per chunk. The old `--chunk N`, which counted sentences, is gone and is
  a usage error.
- **Chunk files of another cut refuse the join.** A workdir chunked while the cut went by
  sentences, or planned at another `--chunk-chars`, holds `translate\<from>-<to>.json` and
  `.done` files under names the current cut does not have.
  `--join` then exits non-zero before it reads anything, names the video and those files, and
  writes nothing: a translation is never joined from a mix of cuts. If the join was merely given
  another `--chunk-chars` than its `--plan`, repeat it with the right one. Otherwise delete exactly
  the files the message names — superseded drafts under `work/`, not the wholesale marker sweep
  forbidden above — then run `--plan`, announce and translate the chunks of that cut that are not
  on disk, and join again. A name both cuts share is not listed and stays: it is the same id
  range of the same transcript.
- **A `--repair-asr` pass renumbers every id, so the cut moves and the chunk files on disk go
  stale.** `invalidate_downstream` deletes them for you; the join's missing-file message names this
  as one of its two causes.
- **A present `translation.draft.json` is not evidence on this path** — it is derived from the chunk
  files ([`docs/queue-contract.md`](../../../docs/queue-contract.md) §5, which spells out that route
  B's draft changes sides depending on which translator ran). It also has no `translate.done`, so
  the plain `build_translation.py "work\<id>"` refuses it: a chunked video is built with `--join`.

This is the escape hatch, not the default: the per-video agent sees the whole video at once, which
is this route's stated advantage, and chunking trades some of it for coverage.

## Step 3 — Resume the full pipeline

**Gate before resuming (do not skip):** `work/<id>/translation.json` must exist for every id in
`$ids` **that has speech** — the no-speech ones are expected to be missing it here, because
`TranslateStage` writes theirs during the resume itself:

```powershell
$ids | Where-Object { $_ -notin $noSpeech -and -not (Test-Path "work\$_\translation.json") }
# must print nothing
```

A video with speech missing it has nothing for the resume to dub from — the translate seam is the
only producer for those, so the fix is always step 2 for that video.

**Do not widen this into "no translation.json anywhere" and do not narrow it by trusting
`$noSpeech` blindly.** The exemption is the ONE case where the pipeline produces the artifact
itself, and it is keyed on an empty `sentences.json` — a video whose transcribe FAILED has no
`sentences.json` at all, is therefore not in `$noSpeech`, and must still trip this gate.

Also preflight the synthesis prerequisites now, before an overnight run — the point is that a
missing piece fails the first synthesize HOURS into the night, so check it while a human is
awake. Defaults come from `overdub/config.py`; read `overdub.toml` for `tts_engine`, `tts_voice`,
`silero_model` and `demucs_python` overrides before assuming which branch applies.

**Silero (the default engine).** There is no asset to fetch — the release is pulled through
`torch.hub` on first use and cached under `~/.cache/torch/hub`. That is exactly the failure worth
pre-empting: a cold cache plus no network fails at the first unit, at night. Warm it and prove
the voice loads in one shot:

```powershell
.venv-asr\Scripts\python.exe -X utf8 -c "from pathlib import Path; from overdub.config import Config; from overdub.tts import build_engine, voice_rate; cfg=Config.load(Path('overdub.toml')); e=build_engine(cfg); print('tts ok:', cfg.tts_engine, cfg.tts_voice, cfg.silero_model, '| rate', voice_rate(cfg))"
.venv-demucs\Scripts\python.exe -c "import demucs; print('demucs ok')"    # for dub_mix = 'bed'
```

Go through `build_engine` rather than calling `torch.hub` by hand: it is the path synthesize
actually takes, so it loads whatever `overdub.toml` selects (including `trust_repo=True`, without
which hub blocks on an interactive prompt) and it fails on the same error the night run would.

Read the printed line, do not just check that it printed. `rate` must NOT be `None`: the slot
arithmetic is keyed on `tts_voice` and disables itself on a voice it has not measured, so a typo
there costs the fit silently rather than loudly. The shipped voice is `eugene` — the only one
whose rate is well measured; aidar, baya, kseniya and xenia carry one-video figures.

Then the full pipeline command (no `--only`). `TranslateStage.done()` is
`translation.json exists`, so download/transcribe/translate fast-skip; synthesize → verify →
assemble → separate → mux run as usual — except for a video whose `translate.pending` still
stands, which is held, and one whose dub already shipped from this translation, which is skipped
whole (see the `[hold]` and `[skip]` bullets below):

```powershell
$t0 = Get-Date
.venv-asr\Scripts\python.exe -X utf8 -m overdub --batch queue.txt
"STEP_ELAPSED_S=$([int]((Get-Date) - $t0).TotalSeconds)"
```

- Final MKVs land in `out/`; per-video artifacts in `work/<id>/`.
- A long batch redirects its output to a file (`> work/<name>.log 2>&1`), never `Tee-Object`:
  demucs progress bars flood the background-task stream, and two step-3 runs on 2026-08-01 were
  killed mid-`separate` that way while the identical command with a redirect exited 0.
- Interrupt/resume: re-run the same command — completed stages fast-skip. Graceful stop:
  create `work/STOP`. Exit codes: 0 ok / 1 any fail or any video held / 2 usage / 3 stop-halt.
- **`[hold] <id>  translate.pending stands`** — that video's re-translate was announced and no
  build has gone through since: its agent died, returned `INCOMPLETE`, or its build was refused.
  From `translate` on nothing runs for it, whatever dub is already on disk (the one stage the mark
  never stops is `separate` run by itself with `--only separate`, the sweep beside the wave); it
  is counted `unfinished`, not `failed`, the other videos go on, and the command exits 1. Re-running the command does not move it. Finish step 2
  for that video — the build removes the mark — then resume. Deleting the mark by hand is the
  operator's call for a re-translate that was called off (contract §7), never yours.
- **`[skip] <id>  dub already shipped …`** — a video whose dub already shipped is skipped while
  its `translation.json` says what it said when the dub was built (`clean_after_mux`, default
  on). Its mux deleted `source.mkv`, `source.wav`, the bed, `dub_ru.wav` and `segments/` and
  recorded in `report.json` a fingerprint of the content of the translation that dub was
  SYNTHESIZED from (not of the file as it stood when mux ran, so an `--only mux` behind a new
  translation does not pass the old dub off as the new text's); this command and the
  drain compare it with the translation on disk before any stage. A match is one `[skip]` line:
  no fetch, no synthesis, no mux, and the video counts as `ok` (in the drain: `drained`). This
  command prints its `[out ]` lines after it when it puts the export back into `out/`; the
  drain restores no export and prints the `[skip]` line alone. So
  step 3 after a drain that shipped the whole queue prints one `[skip]` per video and runs
  nothing, and a queue that still lists finished videos costs a line for each. A skipped video
  is `ok` in the batch summary and absent from the `batch sweep` under it — the run count, the
  stage walls, the throughput and the `needs triage` list there cover only the videos this run
  worked on — and from the run's row in `work/runs.jsonl`; a run that skipped every video
  prints no sweep and writes no row. A file that was
  only written again — every build rewrites it — is still a match. A video whose text changed
  (step 2 built a different `translation.json`) is rebuilt: the source is fetched again and the
  dub is synthesized, separated and muxed from the new text. A workdir shipped before the
  fingerprint existed is skipped as well, and its line says the fingerprint was recorded now:
  the translation on disk is TAKEN as the text of that dub, with nothing to check it against. If
  that video was re-translated after its dub shipped and before this line first appeared for it,
  the dub is still the old text's and nothing else will say so — rebuild it with `--force`.
  Three things the skip does not do:
  - it does not reach step 1. `--only download transcribe diarize` leaves the stage gates as
    they are, so that command fetches the source of every shipped video in the queue again, and
    those files then stay in its workdir;
  - it does not see a changed voice or mix setting — the fingerprint is the text alone.
    Re-dubbing a shipped video after one is `--force`. Without `--only` it keeps the transcript
    and the translation of every video that has a `translation.json` and rebuilds only the dub
    (`download synthesize verify assemble separate mux`), one `[force]` line per video; a video
    with no translation runs every stage as before. A full redo from a new decode is deleting
    that video's `translation.json` and running with `--force` again: it re-transcribes and stops
    at the seam, and step 2 translates it anew;
  - it never applies under `translate.pending`: that video is held (the bullet above).
- Morning triage: `work/<id>/report.json` — any `*_flag`, or `speed_factor > 1.8`. Translate
  flags also surface as `status:"failed"` lines in `translation.json`; `pronounce_audit.json`
  (the helper writes it, parity with the local route) lists what the pipeline invented for
  out-of-dict Latin names — the one silent-loss class verify cannot catch.

### Subtitles only: `--subs-only` instead of the dub (added 2026-12-13)

When the user wants only the Russian subtitles, the MKV is the original audio plus `en.srt` and
`ru.srt`, and no dub. Steps 1-2 run as usual — the seam cannot be crossed in one call. Then give
`--subs-only` to step 3 AND to the drain; a drain without it builds the dub for every video it
drains:

```powershell
.venv-asr\Scripts\python.exe -X utf8 scripts\drain.py --queue queue.txt --subs-only
.venv-asr\Scripts\python.exe -X utf8 -m overdub --batch queue.txt --subs-only
```

- It runs `translate` (a check), `assemble` writing the two srt tracks off the translation's source
  timings and running verify's completeness check, and `mux`: no `synthesize`, `verify` or
  `separate`, so the `.venv-demucs` and Silero preflights above are not needed. The drain runs each video's build and then its whole
  `--subs-only` run in the background, with no tail.
- The video is `ok` in the summary, `run.json` carries `subs_only: true` and no `no_dub`, the flag
  sets no `needs_triage`, and step 4's digest marks the video `[subtitles only, no dub]` with its
  own «только субтитры» line. Say so in the narrative; do not report it as dubbed, nor as degraded.
- The flag holds for that one call and leaves no mark: a later step 3 without it dubs the video.
- It refuses to write over an export that carries a dub (or whose mux stamp is unreadable), the
  shipped and cleaned ones included: the export is left as it was and the video FAILs with the
  way out on its line. It is not a planned run, so no `[skip]` applies. A second `--subs-only` run
  over its own export goes through.
- Not with `--only`, `--transcribe-only`, `--transcribe-file` or `--repair-asr` (usage error);
  `--force` re-runs its mux.

## Step 4 — Human-readable report

Once the resume (step 3) finishes, render the per-run digest, then write the user a concise
Russian triage summary from it. The script produces the DATA; **your job is the human narrative
in Russian.**

```powershell
.venv-asr\Scripts\python.exe -X utf8 scripts\run_report.py --queue queue.txt
```

Single video: pass `work\<id>` instead of `--queue queue.txt`. The script reads each
`work/<id>/run.json` (the pipeline wrote it on resume; it rebuilds any that is missing), prints a
per-video block (header + timings + flags + offenders), a batch table, and a totals line. It is
read-only and never crashes on a missing run.json — a dir with none is a skipped row.

Then summarize for the user in Russian, grounded ONLY in that output (do not invent numbers):

- **Per video:** clean vs needs-a-look (the `[TRIAGE]`/`[clean]` marker); RTF + wall time; the
  flag headline (translate / verify / completeness counts); and any speed offenders ≥ 1.8×
  (`n>1.8`, and the offender ids/reasons the block lists).
- **The narrative is the quality half only.** Say nothing about what a video is ABOUT rather than
  inventing it from the flags: nothing on this route writes a content summary, and re-deriving one
  from the transcript is not this step's job.
- **Source anomalies, when present:** name the video and the ids, quote the notes, and say the
  next action out loud. On the shipped Parakeet config there is none: `--repair-asr` refuses
  (step 1b), so report the anomalies and stop there. On `asr_engine = "whisper"` it is
  `--repair-asr <ids>` on that single video, then re-run step 2 for it
  (`explicit_seeds` range-checks the ids; a repair renumbers every later id and
  `invalidate_downstream` deletes `translation.draft.json` and `translation.json`,
  so explicit-id repair is NOT idempotent — re-derive ids before a second pass). Never fold them
  into the quality half of your narrative: they are a claim about the TRANSCRIPT, not about the
  dub. If the `src` column reads `-`, say "не проверялось", never "чисто".
- **Batch totals:** pipeline work across videos (translate left out, concurrent muxes counted
  once — see the throughput definition below), aggregate throughput, and WHICH video_ids need
  eyes (the `need triage` list) — so the user knows what to open first, not just that something
  is off. The videos without speech get a line of their own, in the words `run_report.py` prints
  («без речи (N): ids»), never inside the triage list: they shipped without a dub by design, and
  the digest prints that line only when there is at least one.
- **Capacity:** the audio-per-hour-of-machine-time ratio, computed from the step stamps and
  recorded by `scripts/record_batch.py` — see the subsection below. It is the only figure in the report that answers "how much fits in a
  night", and the digest's `throughput` is not it.

Keep it short and honest: name what the digest flags, don't soften a `TRIAGE` into "всё хорошо".
A clean batch is a one-liner ("N видео, все чистые, X ч звука за Y мин"); a flagged batch leads
with the videos and segments that need a listen.

### Capacity — how much video fits in a night (added 2026-08-02)

**The digest's `throughput` cannot answer that and must never be quoted as if it could.** It is
Σ(`video_sec`) / the batch's pipeline work as `queueview.batch_totals` computes it: every video's
`total_wall_s` minus its `stages["translate"]`, with the summed mux walls replaced by the clock
time the mux spans cover (their interval union — concurrent muxes overlap). A video's
`total_wall_s` is the SUM OF ITS STAGE TIMERS — verified by adding up `vWidan8ggGo`'s seven
stages, which reproduce its `total_wall_s` exactly. Everything between the timers is invisible to
it: process starts and the gaps between invocations.

**The translate wave used to be invisible in `total_wall_s` and no longer is (2026-08-05).**
`build_translation.py` now records it into `stages["translate"]`, so on a video translated since
that date the seam IS inside the per-video total — but not inside the digest's batch figure,
which has left it out since 2026-10-29. Two consequences, both load-bearing. A total from
before that date is not comparable with one from after — `overdub/CLAUDE.md` (corpus provenance)
carries the boundary. And the recording depends on `translate.started`: when the helper prints
`[warn] translate wave not timed`, that video's total silently means the OLD thing, so read the
helper's output before trusting a total. What is still outside every timer, always: process starts
and the human's gaps.

So compute the real ratio from the stamps, and record it. Pass the three `STEP_ELAPSED_S=` values (steps 1, 1b, 3; leave `--step1b` out when step 1b did not
run) and step 2's workflow `duration_ms` as it is; the script takes the queue's audio off the run
reports (`timings.video_sec` of each `work/<id>/run.json`):

```powershell
.venv-asr\Scripts\python.exe -X utf8 scripts\record_batch.py --step1 <s> --step1b <s> --step2-ms <ms> --step3 <s> @ids
```

It appends one row to `docs/batches.jsonl` (tracked, so it survives a `work/` cleanup and batches
can be compared with each other) and prints `аудио X ч / машина Y ч = ×Z` with the four addends
under it. Pass the batch's `$ids` — a video skipped as already shipped inflates the ratio, and the
script cannot tell one apart. A video that never reached mux (failed or held) keeps its id in the
row under `not_done` and its audio out of the sum, and the script names it under the addends:
say so beside the ratio, which then reads low. Exit 1 means nothing was recorded: stderr names
the reason (an id with no `run.json` or no `video_sec`, no video that reached mux, an empty list,
a step time that is not a finite number ≥ 0, zero machine time); report it and quote no
capacity. Then turn the line into the number the user actually plans with: **за 8-часовую ночь
пройдёт ~8×Z часов исходного видео.**

**List the four addends you summed** (the script's second line). A total with no addends is
indistinguishable from a remembered one, and this is the one figure in the report that no
artifact can contradict.

Say once what the ratio excludes: the human's pauses between steps and the orchestrator's own
thinking time between commands. It is therefore the MACHINE ceiling and reads slightly high for
an attended session. When the steps ran back to back, quote the session span (first start → last
end) beside it — the two agreeing within a few percent is the evidence that nothing idled.

Measured 2026-08-02 on a 2-video queue, 3.22 h of audio: digest `throughput ×4.13`, actual
machine time 4532 s = **×2.56** (session span 4618 s = ×2.51). Split: step 1 1148 s · step 1b
41 s · **step 2 1676 s** · step 3 1667 s — the translate wave was the largest single line item at
37% of the batch and appears in no existing number. Planning a night on ×4.13 overbooks it by
~60%. **That is one early 2-video sample, retired as a planning figure** — see below.

**The planning figure is ×10 of video time on a large batch** (user, 2026-10-29). It is the
user's figure, and no row in `work/runs.jsonl` confirms it: the drain's per-video rows
(`order: "single"`) bound the end-to-end factor only from ABOVE. Each drain child fast-skips
what step 1 already did, and the translate wave runs outside it, so a drain row holds neither
step 1 nor the wave, and how far below it the end-to-end factor sits is not in these rows. Read
them by era:

- **Before 2026-10-30, one row per video** — the whole resume, mux included. The 16 such rows of
  2026-10-22..2026-10-28 ran at ×11.8-13.9 audio per elapsed second.
- **From 2026-10-30, two rows per video** — the tail (every stage but mux), then its background
  mux (`--only mux`), each carrying the whole video's `audio_s`. A row names no stages, so join
  the pair by id in start order: the video's window runs from the tail row's `started` to the mux
  row's `finished`, and that mux overlaps the next video's tail. Either row alone overstates the
  factor.

Do not read it off a stage-major row in `runs.jsonl` either: those mix fast-skip resumes in,
which is how ×40-×140 rows appear there.

## Guardrails (the failure modes this skill exists to prevent)

The queue-wide ones live in [`docs/queue-contract.md`](../../../docs/queue-contract.md) and bind
here unchanged: never shorten the queue or forge a completion artifact (§3), a stale
`# playlist:` header is not freshness (§2), a derived artifact is not evidence (§5), never
hand-spawn a fan-out (§6). Route-B's own:

- **Never let a sub-agent write `text_tts`.** It MUST come from
  `normalize_for_tts` (the helper does this). Verify compares the ASR round-trip against
  `text_tts` through the same normalizer — a hand-spelled value silently breaks verification.
- **`src_en` must equal `sentences.json[i].text` verbatim** — the helper copies it, so never
  let the agent supply it. It is the resume/congruence key.
- **The helper is not optional.** It is the only thing validating the contract on the resume
  path (`TranslateStage.done()` only checks that the file exists — a malformed hand-written
  `translation.json` would sail straight into synthesize and produce garbage or crash there).
- **A truncated transcript read is silent on the agent's side.** `Read` returns 2000 lines by
  default and 28 of 152 `sentences.json` files exceed that (largest 5930 lines / 988 sentences),
  so a naive read hands the translator the first third of the video with no warning. Only
  `build_translation.py`'s missing-id exit catches it, one full respawn later. The workflow's
  prompt requires reading on to the last id; keep that requirement if you edit it.
- **A missing `translation.json` at step 3 means that video cannot be dubbed at all.** The seam is
  its only producer — hence the mandatory every-id check before resuming, and hence ids from the
  queue, never from `work/`.
- If `sentences.json` is re-transcribed (e.g. `--force transcribe`), the drafts are stale —
  re-run step 2 for that video (the `$todo` mtime clause catches this automatically).
- **Never let a sub-agent silently repair a garbled source.** DECISIONS 2026-07-19: on
  `RyvXxApfHkk` id11 Sonnet turned ASR garbage into plausible Russian on the first pass, hiding
  it from everything downstream — `rate_implausible` and `dup_adjacent` are blind to a semantic
  garble that carries no timing anomaly and no repeated span, so the reading pass is the only
  detector that sees it. A good translator is a defect BLEACHER by default; the better it is,
  the more reliably it hides source damage. It only helps when asked to REPORT rather than
  smooth — a prompt requirement, not a property of the model. This is compensation for an
  observability regression this route itself introduced, not a bonus detector. `src` is required
  on every record precisely so a skipped anomaly pass shows up as `not scanned` instead of as a
  clean-looking empty report.
- **Source anomalies gate nothing.** Do not add a `src` clause to the step-3 gate, do not let
  them delay a resume, and do not treat a `[warn]` from the helper as a failure — an
  informational artifact never gates a dub (DECISIONS 2026-07-20). They are advisory in v1 and do not move
  `needs_triage`; their action is `--repair-asr` (whisper only — the shipped Parakeet config has
  none), taken deliberately by a human. Promote them
  into `needs_triage` only after one batch has measured their fire rate — an unmeasured detector
  promoted early is how `entity_loss` came to mark 11 of 12 videos.
