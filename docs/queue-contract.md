# The queue contract — shared by every route

Everything routes B and E do **identically**: resolving the queue into an id list, deciding
whether that queue is still current, promoting a queue from one route to another, and fanning
sub-agents out. It lives here once because it used to live in four skills at once, and a rule
copied four times is a rule that drifts three ways: on 2026-07-28 the translate contract was
de-duplicated out of `overdub-sonnet-batch/SKILL.md` and PLAN's inventory of where it lived was
still naming that file five days later.

**This file is a MANDATORY READ before section 1 of any route skill.** An orchestrator that cannot
read it stops and says so rather than improvising the guards — every one of them exists because a
real run lost videos without it.

The route skills own what differs: the pipeline command, the artifacts, the gates, the report.

**Section numbers are a join key.** The route skills, workflows, scripts, tests and `docs/measurements.md` cite this file by
number, and renumbering breaks none of those references visibly — it just points them somewhere
else. Numbering is therefore APPEND-ONLY: a new section goes at the end. Renaming a heading is free.

Do not trust that list to be current — it was wrong in both directions on 2026-08-03, naming
CLAUDE.md (which cites this file by PATH, never by §) while missing PLAN.md. Before renumbering,
re-derive it: `git grep -n '§[0-9]'` over the repo, then check each hit resolves to the heading it
means.

---

## 1. `queue.txt` belongs to the RUN, and the id list comes from it

`queue.txt` is gitignored, hand-authored INPUT, rewritten every session by design. A leftover queue
from the previous run is **not context for this one and never a question to put to the user**:

- **The user named a new playlist, or handed over a list of videos** — overwrite it silently,
  carrying no id over. Back it up first, so overwriting costs nothing to be wrong about:
  ```powershell
  if (Test-Path queue.txt) { New-Item -ItemType Directory -Force work | Out-Null
    Copy-Item queue.txt work\queue-prev.txt -Force }
  ```
  That backup is a within-run undo, not an artifact — nothing reads it and a `work/` cleanup may
  take it. The freshness rule in §2 does NOT apply here: there is nothing to compare against, only
  a previous run's decision to discard.
- **The user named the SAME playlist, or named nothing at all** — keep the file and apply §2.

**And it is never deleted at the end.** Promotion (§4) is the human trimming this file to the
survivors, and the report script takes it as `--queue queue.txt`.

If the user handed over a PLAYLIST rather than a list of videos, expand it — the queue is a list of
videos, always — and record where it came from as the first line:

```powershell
$pl = @(.venv-asr\Scripts\yt-dlp.exe --flat-playlist --print "%(id)s" <playlist-url>)
```

```
# playlist: <название плейлиста> | <url плейлиста>
https://www.youtube.com/watch?v=...
```

The pipeline and the report skip it as a comment; it is there for whoever reads the queue next
(§2).

**The id list comes from the QUEUE, never from a `work/` listing.** `<id>` is the 11-char YouTube
id inside each URL. `$ytId` is the pattern of `overdub.workdir._YT_ID`, character for character —
the one `video_id()` names the workdir by and `queueview.queue_ids` reads the queue with — and
`tests/test_video_id.py` fails when the two strings differ. It is matched with `-cmatch` because
the Python side compiles it with no flags: `-match` would ignore case everywhere and read an id
out of a line `video_id()` hashes (`youtu.BE/…`, `?V=…`). The one part that ignores case says so
inside the string — the scheme and the host of the two forms below.
It knows `watch?v=` (the `v=` anywhere in the query), `youtu.be/`, `/shorts/`, `/embed/` and
`/live/` and `/v/`. The last two count only when the line's own host — at its start, after an
optional `http(s)://` — is `youtube.com`, `youtube-nocookie.com` or a subdomain of one, in any
letter case, and the path segment is exactly 11 id characters: `notyoutube.com/live/<id>`,
`example.com/go?to=youtube.com/v/<id>` and `youtube.com/live/streamname2026` match nothing.
The four older forms have neither bound:

```powershell
$lines = @([IO.File]::ReadAllLines((Join-Path $PWD 'queue.txt')) | ForEach-Object { $_.Trim() } |
  Where-Object { $_ -and -not $_.StartsWith('#') })
$ytId = '(?:v=|/shorts/|youtu\.be/|/embed/|^(?i:(?:https?:)?//)?(?:[A-Za-z0-9-]+\.)*(?i:youtube(?:-nocookie)?\.com)/(?:live|v)/(?=[A-Za-z0-9_-]{11}(?![A-Za-z0-9_-])))([A-Za-z0-9_-]{11})'
$ids = @($lines | ForEach-Object { if ($_ -cmatch $ytId) { $Matches[1] } })
if ($ids.Count -ne $lines.Count) {
  throw "queue: $($lines.Count) URLs, $($ids.Count) matched ids - unmatched line(s), see below" }
$lines | Where-Object { $_ -match '[?&]list=' }    # must print nothing — see below
$ids = @($ids | Select-Object -Unique)
```

All three guards are load-bearing:

- **A URL the regex misses** (e.g. a channel's `/@name/live` link, or another site's URL) is
  still PROCESSED by the pipeline —
  `video_id()` hash-fallbacks it into a `work/<sha1>` dir — but is invisible to every gate the
  route runs, so it silently never gets its sub-agent, its translation or its summary.
- **A line carrying `&list=` is the worse case, because the regex gate WAVES IT THROUGH** — the
  video id matches — and then `yt-dlp` follows the playlist unless told not to: `-o` is a fixed
  `source.*` path (`stages/download.py`), so dozens of videos are fetched over one workdir.
  Verified 2026-07-24 on a real `watch?v=…&list=…` URL. Since 2026-11-07 the download stage
  passes `--no-playlist`, so the fetch itself is safe; the guard stays because the line still
  reaches every other consumer of the queue as written.
- **Duplicate spellings** of one video share a workdir and the CLI dedupes them (`cli.py`); without
  `-Unique` two parallel sub-agents race on the same draft file.

Both bad-URL cases: normalize the line in `queue.txt` to a bare `watch?v=<id>` form and restart
from the route's first step.

**Do NOT enumerate `work/` directories.** `work/` persists across batches and holds stale and
baseline workdirs; processing those wastes tokens and overwrites their artifacts (experiment
baselines are unrecoverable).

---

## 2. The `# playlist:` header is PROVENANCE, not a live link

It records the playlist as it was when the queue was written. **A header URL matching the playlist
the user just named proves NOTHING about what is in `queue.txt` now** — the playlist may have grown
since. Whenever the user points at a playlist, by URL or by "тот же плейлист", re-expand it into
`$pl` and diff, right after the `$ids` block:

```powershell
Compare-Object $pl $ids | ForEach-Object {
  "{0}: {1}" -f $(if ($_.SideIndicator -eq '<=') { 'playlist only' } else { 'queue only' }),
               $_.InputObject }
```

Hand the difference to the USER; never resolve it yourself:

- **playlist only** — either the playlist grew, or a human deliberately dropped that video
  (promotion trims the queue to the survivors). Those two are indistinguishable from here. Name the
  ids, ask, wait for an answer.
- **queue only** — normal (removed or private upstream). Say it once and carry on; never drop the
  line by yourself.

Concluding from the header that the queue is current drops every video added since, with **no FAIL
row, no flag and no missing artifact to detect it** — those videos were never in `$ids` to begin
with. Measured on the real queue 2026-07-24: `queue.txt` held 6 ids while the playlist held 23.

---

## 3. Never shorten, lengthen or interrupt the queue by yourself

**A model silently dropping a video is indistinguishable, downstream, from the pipeline losing
it — and unlike a lost video, nothing reports it.**

- **A video that looks wrong for this route is still an ordinary queue entry.** A music video, an
  instrumental cut, a live set, a talk with almost no speech, a two-minute clip, something that
  turns out not to be in English: process it like the rest. Do not stop to ask about one. (Route E
  is the exception to the last of those, and only to that one: since 2026-08-14 it CLEANS Russian as
  Russian rather than coping with it, detecting the language per video. It still translates nothing,
  so route B is unchanged — a non-English video there is processed, reported and left to the human.)
  Measured 2026-07-26 on `VHRhSDawKVA` ("… (Instrumental)"): whisper returned a single hallucinated
  "Thank you." over the music, the translator sub-agent flagged it `src=garbled` with exactly that
  reason, and the video muxed clean in 11 s with `needs_triage: false` — the pipeline's own report
  already said everything the question to the user would have asked, and it said it in an artifact
  instead of in chat.
- What goes IN the queue is the human's decision, and no route takes it for them. The reports
  describe what the videos are; nothing in this repo ranks them or drops one.
- **Never hand-write a completion artifact** (a draft, a chunk, a `.done` marker) to clear a
  "pending" line. That line is the pass's only completion signal, and forging it is the silent
  failure in miniature.

---

## 4. Promotion — one route's queue entering another

No cleanup, ever. Nothing outside route B writes `translation.json`, so a transcribed or cleaned
video is **untranslated, not half-translated**.

- `transcribe` **fast-skips** on the existing `sentences.json` — the transcription pass is not
  repeated, which is the whole economic point of a cheap pre-pass.
- `translate` has nothing yet, so route B's Step 2 runs normally.
- `download` **does re-run** for the dubbing routes: the full contract needs `source.mkv` and no
  audio-only pass ever wrote one, so the audio bytes are re-fetched inside the merged container.
  ~5% extra traffic, accepted deliberately (DECISIONS 2026-07-20). **Do NOT try to save it by
  hand-assembling an MKV from `source.wav`.**
- Artifacts of the route being left behind (clean) survive untouched. They are also
  not refreshed by a `--repair-asr` pass — that is what each route's mtime cache check is for.

Videos the user dropped keep their artifacts in `work/<id>/` — a few MB each, and they make a
re-run free. Deleting them is the user's call.

---

## 5. A DERIVED artifact is never evidence that work happened

Every route has the same shape: a sub-agent writes a **draft**, a `build_*.py` helper assembles the
**built** artifact from it. The helper guarantees the built file is well-formed — which is exactly
why a well-formed built file proves nothing about whether the agent ran.

| route | the agent's draft (the evidence) | finished when | derived, proves nothing |
|---|---|---|---|
| B | `translation.draft.json`, each record's `en` matching its English | `translate.done` is not older than it | `translation.json` |
| B, chunked | `translate/<from>-<to>.json`, each record's `en` matching its English | `translate/<from>-<to>.done` is not older than it | `translation.draft.json`, `translation.json` |
| E | `clean/<from>-<to>.json` | the join covers its range (no marker) | `clean/<from>-<to>.src.json` (the agent's input, written by `--plan`), `clean.json`, `clean.md` |

**Route B's draft changes sides depending on which translator ran** — it is the evidence when one
agent translated the whole video, and a DERIVED artifact once `--join` assembled it from chunk
files. So on a long video a present `translation.draft.json` over an empty `translate/` proves
nothing at all: it is last run's, and the rule above applies to it unchanged.

**On route B a draft is evidence only once its agent has FINISHED it.** The agent writes the file
in batches, rewriting it whole each time, and may rewrite it again after reading it back — so a
draft that exists, and even one that covers every id, can still be about to change. Measured
2026-10-31: 2 of 7 chunked videos and 1 of 5 per-video drafts were rewritten 26-47 s after
`translation.json` had been built from them, and the superseded text reached the dub with no flag.
The signal is an empty marker the agent touches as its **last action**: `translate.done` for the
per-video translator, `translate/<from>-<to>.done` for a chunk. A marker older than its draft is a
previous attempt's, or the draft was written again after it; either way it does not count.

**A finished draft is evidence for its OWN video only where its lines start like their own
English.** Every record carries `en`, the first three words of the English it translates, and the
build compares them with `sentences.json` at that id. The id proves nothing here: on 2026-10-28
translators running in parallel kept same-named batch files in the scratchpad they all share,
merged batches the others had written over theirs, and two dubs shipped with most of their lines
taken from other videos at the same ids. So every agent writes its batches into its own draft (or
chunk file) and nowhere else. The build warns every line whose echo does not match, with its id,
and refuses a draft where 7 of them fall within 10 lines in a row — the shape of a foreign batch
or a shift — or where they are 20% of the video, foreign lines mixed in, naming every mismatched
id; an honest translator's scattered miscopies only warn. `--allow-echo-mismatch` builds it
anyway, by hand, after a human has read it. A draft with no `en` at all, one written before the
echo, builds with a warning that it was not checked.

- `build_translation.py` without a fresh `translate.done` exits non-zero, names the reason and
  writes nothing. The same holds for the echo refusal above, plain or `--join`, and in the drain's
  builds.
- `--join` wants a fresh `.done` on every chunk of the plan and otherwise lists every chunk that
  lacks one — a chunk with no file yet included — writing nothing. The draft it then assembles
  carries no `translate.done` — the script wrote it, and the chunk markers are what vouched for
  it — so a plain build over a joined draft is refused: on a chunked video the build is always
  `--join`.
- `drain.py` reads a draft without a fresh marker as not ready, however complete it looks. A
  video translated on an earlier run — its `translation.json` current and not older than its
  draft — goes to the tail, whatever markers that run left or did not leave: a workdir from
  before the markers has none and is just as finished. What holds such a video back is
  `translate.pending`, the orchestrator's "being translated again" mark (§7). With the mark
  present, the draft newer than the translation, or no draft at all, the video waits. The one
  exception is an empty transcript: a no-speech video has no agent and no draft, and the `[]`
  `TranslateStage` wrote for it goes to the tail as it is.
- The drain rebuilds a finished video before its tail whenever the build would accept the draft
  (a fresh `translate.done`): the build re-derives `text_tts` with the current normalizer and
  dictionary, so a queue drained again after either changed is not synthesized from the old
  reading. The rebuild is skipped only where it would be refused — a draft joined from chunks or
  written before the markers existed, and the no-speech `[]` — and those videos keep the
  `text_tts` of their last build.
- A video whose dub already shipped is not dubbed again while its translation is unchanged. The
  mux that ships a dub and cleans the workdir records in its stamp in `report.json` a fingerprint
  of the content of the `translation.json` that dub was synthesized from (`synthesize` names it
  in its manifest and `assemble` in its stamp; a mux that finds none there, a dub not assembled
  from that manifest, or subtitles written from another translation than the unit wavs, records
  `null`, and that video is rebuilt); after the build above, the drain compares it with
  the file on disk (`mux.shipped_unchanged`) and on a match starts neither the tail nor a mux,
  counts the video drained and prints exactly one line for it, `[skip] <id>` (a video whose
  tail runs prints `[drain] <id> built — running its tail` instead, once the build went
  through). It decides after the build because the
  build rewrites the file every time: same records, same fingerprint, whatever the mtime. A
  planned pipeline run (no `--only`, no `--force`) applies the same rule before its first stage
  and counts the video `ok`; it prints `[skip] <id>` and, when it puts the export back into
  `out/`, its `[out ]` lines after it — the drain restores no export and prints no `[out ]`.
  `translate.pending` outranks it in both.
- The pipeline reads the same mark (`pipeline.check_retranslate`): while it stands, `translate`,
  `synthesize`, `verify`, `assemble` and `mux` do not run for that video in any mode — single
  video, either batch order, `--only`, `--force` — and no `done()` is consulted, because a
  finished dub of the old translation is exactly what must not be taken for the result. The
  video gets a `[hold]` line, the batch counts it `unfinished` and exits 1 while the other videos
  go on. `separate` is not held: it reads only the source video, and it is the stage that runs
  beside the wave, when the mark stands on every video being translated.
- A successful build, plain or `--join`, removes `translate.pending`; a refused one leaves it.
- `invalidate_downstream` deletes the markers and the mark with the drafts.

**Never touch a `.done` yourself to get a build through** — that is the forged completion artifact
§3 forbids. A draft whose agent finished the text and skipped the marker stays unbuilt until that
agent (or that chunk) is run again.

**A missing draft OUTRANKS a present built artifact. Always. Never the reverse.** Do not resolve
the contradiction by opening the built file and finding it consistent — it will always be
consistent. Re-run the agent. The built artifacts are also NOT in `invalidate_downstream`'s target
list, so nothing upstream clears them for you.

MEASURED 2026-07-21, on the since-deleted scout route, and this is why the rule is written this
hard: a run was set up for a controlled re-measurement by deleting the agents' draft files and
markers while leaving the derived artifact in place. The orchestrator noticed the contradiction,
investigated the builder and the invalidation logic, concluded the derived files were
"консистентны и полны", skipped the agent step entirely, rebuilt the report from the stale
artifacts and **published a flawless-looking six-video report representing zero work**. The
diligence was real; the tie-break was the only thing missing.

---

## 6. Fan out through a `Workflow`, never by hand

**Hand fan-out is not a slower alternative, it is the failure mode the workflows exist to remove.**
Two independent measurements, from opposite ends:

The since-deleted scout route, three runs over one 6-video queue on 2026-07-21 — six `Agent`
calls in six separate messages every time:

```
run 1  prompt 21,507 chars   spawn gap 103 s   spawn total 514 s   wave 842 s
run 2  prompt 19,329 chars   spawn gap  86 s   spawn total 428 s   wave 647 s
run 3  prompt 23,689 chars   spawn gap 123 s   spawn total 614 s   wave 774 s
```

Run 3 settles it: the orchestrator explicitly reasoned *"spawning six sub-agents in a single
message"*, announced it out loud, and then emitted six messages anyway. **Read, understood,
acknowledged, not executed — so no wording fixes this.** The cadence tracks PROMPT SIZE at roughly
8.5 s per 1000 characters, because the orchestrator generates the whole prompt token by token once
per video; and the wave came to `spawn total + the last agent's own window`, so making the agents
faster bought nothing.

Route B, the 117-video batch of 2026-07-27:

```
translator prompts   87 spawns   403,364 chars   (median 4.5k, generated token by token)
inbound reports     123 msgs     270,832 chars   (mean 2.4k, worst 13,547 for a 9-line fix)
SendMessage out      40 calls     92,460 chars
idle_notification   133 blocks    15,794 chars
orchestrator context  60k -> 893k tokens, ~350k of it the traffic above
```

That run died at 89% of a 1M window. Step 4 never ran, and **84 of 117 summaries were silently
never written** — no FAIL row, no flag, nothing in chat. A sub-agent isolates its OWN context, but
its prompt and its final report stay in the orchestrator's history forever, so hand fan-out makes
the orchestrator pay TWICE per video (~9.6k tokens) instead of not at all.

`Workflow` removes both costs: `parallel()` is deterministic fan-out that does not depend on a
model emitting N blocks, and the script assembles the prompt instead of generating it.

**This needs a session that HAS the `Workflow` tool.** It is not available to sub-agents (verified
three ways, 2026-07-21), so a sub-agent — and presumably a headless or scheduled run — cannot
perform a fan-out step. **If you do not have the tool: stop and say so.** Do not substitute
anything; the only fallback available is the hand fan-out above, and a slow path that looks like
success is worse than an honest refusal.

Pass list arguments as **real JSON arrays, not a stringified list** (`args: {ids: [...]}`, never
`args: "{\"ids\": …}"`). The scripts parse a string anyway, so it costs nothing — do it right
regardless, because the guard is a net and not a contract. Always pass the RESUME-FILTERED list,
never the whole queue.

The whole queue goes in ONE call — the runtime caps concurrency (~16 agents) and queues the rest,
so per-wave barriers only add idle time. Route B spawns one agent per VIDEO, so a queue past
~900 videos would approach the 1000-agent-per-workflow backstop; split it there, not before. Route E
spawns per CHUNK — count chunks, not videos, and the ceiling arrives far sooner.

**The prompts live in `.claude/workflows/*.js`, not in the skills.** Edit the script — two copies
of one prompt drift, and re-typing a prompt per video is exactly the cost the workflow removes.

---

## 7. Verify from disk, not from the run's account

On route B the fan-out sub-agents touch an empty marker file as their **first action**
(`translate.started`). **Route E has none and needs none** — its
drafts are per-chunk already, so E3 verifies the chunk file itself and collects no per-video
timing, and everything below is about route B. Two checks, the first of which goes missing
quietly:

```powershell
# 1. every spawned video got a marker — its absence means that agent never started
$spawned | Where-Object { -not (Test-Path "work\$_\<marker>") }     # must print nothing
# 2. the markers are SECONDS apart, not ~100 s — gaps near 100 s mean the fan-out did not happen
$spawned | Where-Object { Test-Path "work\$_\<marker>" } |
  ForEach-Object { (Get-Item "work\$_\<marker>").LastWriteTime } | Sort-Object
```

**Delete stale markers for the videos about to be respawned**, or a re-run pairs a fresh draft with
the previous attempt's timestamp and reports the gap between runs as work. That covers the
last-action markers too, by the same unit as the respawn: `translate.done` for a video going back
to the per-video translator, and for a `translate-chunks` call `translate/<from>-<to>.done` of
**every chunk in its job list**, a whole chain or a single link alike, plus that video's
`translate.done` if an earlier per-video attempt left one. Until the new agent's first write
lands, a previous attempt's file and its marker still read as a finished pair: a drain started
beside the wave would build from that draft, and `--join` — or a loop waiting on the `.done`
files to call it — would take last attempt's chunks for this one's and build `translation.json`
from the old text. Never sweep the whole `translate/` directory instead: the markers of the
chunks left OUT of the job list are what let a half-finished chain resume.

**In the same step, create `translate.pending` in the workdir of every video about to be
respawned** — per-video translator and `translate-chunks` alike. One command does both halves,
the mark first and then exactly the deletions above, and nothing is typed by hand:

```powershell
# a video going back to the per-video translator
.venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\<id>" --respawn
# a translate-chunks call: the <from>-<to> names in ITS job list for this video
.venv-asr\Scripts\python.exe -X utf8 scripts\build_translation.py "work\<id>" --respawn-chunks 0-371 372-810
```

`--respawn` deletes `translate.started` and `translate.done` and leaves every chunk marker.
`--respawn-chunks` deletes the `.done` of the named chunks and `translate.done`, leaves the
markers of every other chunk and leaves `translate.started`, which only the first chunk of a
chain touches. It refuses, writing nothing, a name that is not in the video's cut — the cut
`--plan` prints, at the same `--chunk-chars` — and an empty list is a usage error, so a job list
that came out empty can never pass for the per-video form.

The mark is an empty file the ORCHESTRATOR sets through that command, never the agent, and it
means "this video is being translated again". Deleting
markers cannot say that: a video with a current `translation.json` is, until the new agent's first
write, file for file a finished one — a workdir from before the markers has none to delete, and a
video once joined from chunks keeps its chunk markers when it goes back to the per-video
translator. So the drain and the pipeline read the positive signal instead: with the mark present
both hold the video back, without it a current translation not older than its draft goes to the
tail (§5). A re-translate spawned WITHOUT the mark is dubbed from the old translation.

The mark's life ends in code: `build_translation.py` removes it when it writes the new
`translation.json` (plain and `--join`), and `invalidate_downstream` removes it with the
translation it describes. A mark still there after a wave means that video's build has not gone
through — the agent died, returned `INCOMPLETE`, or its build was refused — and until one does
the video stays `pending` in every drain, whose summary names the mark as the reason and not a
missing draft, and held in every resume. That covers a video translated for the FIRST time as
well: its mark stands over no `translation.json` at all, and the resume reports it held, not
failed on the missing file. The mark holds work back and finishes nothing,
so creating it is not the forged completion artifact §3 forbids; deleting it by hand to release a
video is the operator's call for a re-translate that was called off, never the orchestrator's
shortcut.

This check exists because on 2026-07-20 an orchestrator's own account of a wave was wrong in both
specifics it offered — it reported one call with six blocks, and a blocked `Write` the transcript
did not contain — while the completion times it reported were accurate. **An agent's report of what
it OBSERVED is worth more than its report of what it DID.** The same rule settles an ambiguous
status line: run the helper and let the artifact answer.

**A missing marker is not a failure to re-run.** The agent wrote the real artifacts and skipped its
first instruction; the work is good and only that video's timing is gone. The `build_*` helper
warns per video — but nothing re-runs
an agent for a timing, and doing so by hand would discard valid work to recover a number. Measured
2026-07-21: 1 of 6 agents did this.

**That leniency is for the first-action marker only.** The agents also touch a marker as their
**last action** — `translate.done`, or `translate/<from>-<to>.done` per chunk — and that one is a
gate, not a timing: it is the only signal that the agent has stopped writing its draft, and
nothing is built from a draft without it (§5). The two are symmetric in form and opposite in
weight: a missing `translate.started` costs a number, a missing `.done` holds the video back.

The **wave start** (`$waveStart`, stamped before spawning anything and unrecoverable afterwards) is
NOT the per-video time: it is shared by every agent in the spawn, so for an agent that waited behind
the concurrency cap it measures the queue, not the work. The per-video number comes from that
agent's own marker. The two are different measurements and the reports keep them apart.
