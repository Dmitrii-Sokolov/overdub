# DECISIONS

One line per decision; the dated entries live in `docs/decisions-log.md` — cite as
"DECISIONS YYYY-MM-DD" and resolve the date there. An appended decision is two edits in one
change, the line here and the entry in the log, and `tests/test_decisions_index.py` keeps
the two files in sync. A line ENDING in a `→ <path>` link is one whose detail lives in a module
doc or `docs/measurements.md` instead of the log (a bare `→` inside a label is not a link). Deliberate deviation from the flat `DATE | decision | reason`
shape: grouped by topic, newest first inside a group — at 100+ entries the thematic grouping is
what makes the index scannable, and the labels carry the reasons (rationale: DECISIONS
2026-08-24, the split entry).

**Translate**
- `12-08` the chunk is sized in source CHARACTERS (10 000) and the cut is route B's own; an output-limit death goes to chunks at once
- `08-20` the translator writes in one pass, and the marker names the TOOL — 43 of 47 paid a blocked retry
- `08-11` the draft carries BOTH forms — subtitles get the spelling, the dub gets the reading
- `08-05` route B gets a chunked translator, as an escape hatch (chained chunks, not parallel)
- `07-28` route B step 2 fans out through a Workflow
- `07-18` Sonnet semi-automatic is the PRIMARY route
- `07-19` 4-way bake-off † · `07-15` translate stage BUILD †

**TTS / synthesize**
- `10-27` per-gender voice palette, timbre-matched; aidar back as 2nd male, xenia primary female
- `07-25` **Silero v5_5_ru is the ONLY engine** — user call on speed and hardware, ear-confirmed on finished videos
- `07-19` v5 audition: v4 was tested by mistake; the voice ear-ranking (eugene/kseniya, avoid aidar/baya)
- `07-16` the F5/ESpeech era † — cloning worked and was dropped by GOAL; fd-dup capture, single-writer manifest and `synth_key` outlive it
- `07-15` day-1 bake-off: Chatterbox rejected, XTTS rejected untested, Silero adopted

**ASR / transcribe**
- `12-09` findings on the whisper transcribe path are NOT fixed while the host stays the same — Parakeet is the engine here
- `12-08` phantom speaker names are deleted from the word stream — a fixed list under 0.15 s per word, on Parakeet ONLY
- `08-06` **Parakeet-TDT replaces whisper as the transcriber** — and what the switch costs
- `07-24` `condition_on_previous` survives measurement
- `07-24` transcribe-speed axis closed (fp16 large-v3 at its ceiling)
- `07-22` batched inference is a DIFFERENT decode, not a faster one
- `07-22` the decode config is a key, the verifier is not
- `07-20` isolated-window re-ASR has a measured cost · `07-20` `--repair-asr` exits 0
- `07-19` repairing a whisper hallucination · `07-19` collapsed alignment: guard the cause
- `07-17` segmentation cluster · `07-17` whisper punctuation is the ROOT fix
- `07-15` word-level sentence resegmentation

**Verify / completeness**
- `10-27` `num_loss` demoted to advisory (0 of 25 real); no completeness flag decides triage any more
- `08-01` `entity_loss` DELETED, not demoted again
- `07-27` `neg_loss` demoted to advisory
- `07-26` a mis-heard PRODUCT NAME is not sentence damage
- `07-19` `dup_adjacent` + `rate_implausible` · `07-19` completeness check, 4 detectors †
- `07-19` triage signal: narrow `refusal`
- `07-17` base similarity gate 0.8 → 0.9
- `07-16` verify is ASR-BLIND, confirmed on real content

**Mix / dead air**
- `08-06` the passthrough seam is inaudible by ear (and what that verdict does NOT cover)
- `08-06` uncovered speech plays the ORIGINAL; the seam is mux, not assemble
- `07-17` dead air CLOSED by ear (final) · `07-17` compression back to atempo, bed is the mode
- `07-16` dead-air elimination BUILD †

**Pipeline, batch, artifacts**
- `12-16` the dub track is Opus 128k: 1.4x faster to encode than aac-fast 192k on a free host and the same by ear; aac-fast 192k stays the fallback
- `12-13` the queue page is removed — the text digest is the one report; no preview image is fetched
- `12-09` exit code 1 also means a video HELD by `translate.pending`; 3 stays the accepted STOP
- `12-08` a planned run SKIPS a shipped video whose translation has not changed — the mux stamp carries the text's fingerprint
- `12-08` a cleaned video is rebuilt through a NEW DOWNLOAD, never out of `output.mkv` — the dub can outlast the original
- `12-08` `needs_triage` leaves out a no-speech video and holes under 30 s in total
- `11-24` open work moves to the Deck board (project `OVD`); `BACKLOG.md`, `INBOX.md`, `tasks/` and `/triage` leave
- `11-24` digests live in root `digests/` (gitignored, outside `work/`): a dated digest cannot be regenerated → .claude/skills/digest/SKILL.md
- `11-07` `AGENTS.md` is a POINTER to `CLAUDE.md`, never a copy — the copy drifted in three places at birth
- `11-05` everything gitignored is DISPOSABLE; what must survive is tracked (`fixtures/`) or kept outside
- `10-31` `--transcribe-only` is a READ: a finished dub is never re-cut (`keep_dub`, a transcript view instead) → overdub/CLAUDE.md
- `10-30` mux: fast AAC coder (94% of mux was the encode; ear: negligible), P-core pin, 4 at once under a RAM gate — the coder superseded: Opus since 12-16 → docs/measurements.md
- `10-27` a silent dub RAISES at the mux gate instead of degrading — a degrade would re-mux over the good export
- `08-24` routes C and D LEAVE the project; the audio-only fetch (`--transcribe-only`) and the queue page survive them
- `08-24` the log is PRUNED: dead-engine and dead-route entries deleted or trimmed
- `08-24` DECISIONS splits: the index stays at the root, the entries move to docs/decisions-log.md
- `08-24` agent-docs replaces the 4-file framework; PLAN dissolves into BACKLOG + tasks/ †
- `08-11` `separate` CHUNKS long audio; the length threshold hid a container wall and a memory wall
- `08-06` the per-video trigger is a WATCHER beside the wave; the pipeline did not move
- `08-06` Parakeet and htdemucs DO co-reside; a re-download is not transcript-neutral
- `08-06` the download prefetch is a PRE-PASS, not a parallel branch inside the sweep
- `08-06` `separate` is SCHEDULED, not positioned: its gate asks whether a dub is coming
- `08-06` the JS runtime is a WHEEL in the venv (deno), not a host binary and not Node
- `08-06` a no-speech video ships without a dub; the queue converges
- `08-06` verify round-trip ships OFF (2 real defects in 24 flags); completeness stays
- `08-03` CHANGELOG.md retired; measurements retire to DECISIONS
- `07-28` the tail DEGRADES instead of failing: a miss costs a track, not the artifact
- `07-25` `atempo_floor = 0.75` — under-filled units stretch toward their slot, the floor is an ear number
- `07-21` one queue page: triage merged onto one surface · `07-21` preview: 160px, inlined once, no 2x source †
- `07-20` audio-only fetch mode: its own flag; a promoted video re-downloads
- `07-19` stage-major is the default batch order · `07-19` the VRAM rule is a budget
- `07-17` batch queue + stop switch · `07-19` run report: two non-obvious `run.json` choices
- `07-15` pipeline tail design panel †

**Measurement & method** — the entries most likely to save you a day
- `08-24` RETIRED with PLAN: F5-era stage shares + pre-07-22 wall-clock figures
- `08-07` `utilization.gpu` is not a load signal; quote the SM CLOCK
- `08-06` **the batch gets an absolute clock**; the first honest baseline retires the ~1.7× estimate
- `07-25` retrospective: three times the arithmetic was right and the SHAPE was wrong
- `07-22` measuring ASR inverts the sweep's premise; and the HOST DRIFTS
- `07-22` overhead is SUBTRACTED per stage, never summed across kinds
- `07-22` the roadmap is named, not numbered, because the numbers were lying
- `07-21` an agent's report of what it DID is not evidence; the transcript is
- `07-20` two kinds of timing, kept apart; the filesystem does the stamping
- `07-19` measurement gotchas that will recur · `07-19` `no_repeat_ngram_size` REJECTED

**Scope & founding constraints**
- `10-28` single-speaker constraint LIFTED: diarization on by default, a dub voice per speaker
- `07-15` founding decisions · `07-15` PoC reframe
- `07-17` proper nouns: pronunciation chain
- `07-16` local-only constraint amended †

† carries a `SUPERSEDED` header — the code it describes is gone or changed. Read the header first.
