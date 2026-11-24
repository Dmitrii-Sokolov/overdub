# INBOX

Tags: `[bug] [feature] [chore] [?]` — one line per entry, processed weekly.

<!-- processed 2026-07-19: 54 entries → PLAN (roadmap 3/6, backlog, deferred) / already in DECISIONS / deleted -->
<!-- processed 2026-07-20: 6 entries → PLAN roadmap 4 (the two renderer-divergence bugs merged into
     one item; they were one root cause) + PLAN roadmap 5 (repair destroys the anomaly worklist) +
     PLAN deferred (measure n_src precision first) / fixed in place (repair_window_min_sec docs) /
     DECISIONS 2026-07-20 (exit 0 on all-rejected) -->
<!-- processed 2026-07-22: both queue-page entries BUILT the same day —
     neither needed a roadmap slot: the thumb was a missing yt-dlp flag plus a glob one character
     too narrow, and the «о чём» was a fallback over prose already on disk. -->
<!-- processed 2026-07-24: the STACK.md drift entry FIXED IN PLACE, no roadmap slot — it was pure
     doc-vs-code skew in the Stage-1 skeleton. verify compute_type int8→float16 corrected (code
     ships float16 both roles since the asr role-split), an int8-is-24%-slower gotcha added, and
     the cond skeleton flipped False→True with a dedicated gotcha carrying the _guard mechanic;
     STACK is now internally consistent on both cond and int8. Code was already correct — the
     document was the only thing wrong. -->
<!-- processed 2026-07-25: 17 entries → 0. Route: 4 to PLAN (subtitle drift → item 1(c); src!=ok
     seeds, Sonnet-limit accounting, work/ cleanup → "Next after the blocker"); 4 already in PLAN
     when written and deleted as echo (voice post-processing = item 3, stress audit = item 4,
     open-class rules = item 2, 166 truncated = the rebuild item); 2 merged into existing PLAN items
     (the aVwxzDHniEw#67 broken slot is the same root as 166 truncated; neg_loss keeps its own entry
     as a decision the user owes DECISIONS); 4 were already shipped on 2026-07-25 the
     same day and needed no slot (Silero 8.1×, Step 1b dry-run — since APPLIED to both videos, the
     silero-breaks verify gap, git LF on cmudict — FIXED IN PLACE via .gitattributes); 3 deleted as
     dead with the transcribe axis (beam-probe cell naming, asr_probe git-HEAD mode, asr_key
     back-fill — a documented limitation, not a bug). Two number-groups that were being quoted
     interchangeably are now fenced in PLAN under "Numbers to re-measure". -->
<!-- processed 2026-10-27: 28 entries → 0. New BACKLOG items (8, task file each): silent-dub
     guard, needs_triage recalibration (the no-speech padding entry, opened as a task on the
     user's verdict that translations read correct; num_loss measured 0/25 the same day), drain
     deadline, repair-asr language + empty
     transcript (2 entries), video_id URL shapes, route-E diagnostics (4 entries), route-E
     triggered routing, §-citation test (the inventory entry narrowed — 3 of its 4 instances died
     with route C and PLAN.md). Findings into existing tasks (11 entries): transcribe-wall-variance
     (both Parakeet-determinism entries), chunk-threshold-on-chars (stall + 64k cap),
     record-sonnet-cost (both token datapoints), slot-fit (slot_silence overstatement + Terra
     Nil), cmudict-transliteration, pipeline-batch-latency (mux), multi-speaker-detector (panel
     anomaly rate; file created to hold it). Fixed in place: Tee-Object →
     redirect line in the route-B skill step 3. Deleted (5): scout_report embed size and the
     summary.md bypass (dead with route C / the summarizer), route-B empty-transcript gate and
     wasted no-speech agents (closed 2026-08-06), unlisted Vimeo URLs (outside YouTube→RU). -->
<!-- processed 2026-10-28: 2 entries → 0. Multi-speaker: DECISIONS 10-28 (single-speaker lifted)
     + 10-27 (voice palette), tombstones on the founding and 07-19 entries, BACKLOG [x] line,
     narrator-gender-f0 and multi-speaker-detector absorbed and deleted (the panel finding moved
     into the multi-speaker task), the constraint dropped from CLAUDE.md / AGENTS.md / README.
     Silero rounding: overdub/CLAUDE.md fact + silero.py docstrings fixed in place; the
     thread-pinning lever not queued (inaudible, changes nothing in the tool). -->
<!-- processed 2026-11-24: 57 entries → 0. New BACKLOG lines (7, no task files — created at
     pickup): the `web_embedded` SABR download class (7 entries), the agent-still-editing draft
     race (2), phantom speaker names (7), diarize turn cuts (2), the repaired-transcript diarize
     guard (2), queue_report size, transcript-route papercuts (2). BACKLOG: `--no-playlist`
     ticked; the work-exp archive-policy line and task file deleted (premise reversed by
     DECISIONS 11-05). DECISIONS (5 lines, 7 entries): 11-24 digests/, 11-07 AGENTS.md pointer,
     11-05 gitignored is disposable (+ fixtures/), 10-31 --transcribe-only is a read, 10-30 mux.
     Findings into existing tasks (11 entries): pipeline-batch-latency (mux measurements, formant
     passes, two-process GPU crash, mux disk peak; its mux step ticked and State rewritten),
     needs-triage-recalibration (interview queues, the 1201 s holes outlier),
     translation-audit-remainders (english_echo), drain-deadline (default timeout, no single-URL
     form), transcribe-wall-variance (the 88.7 s outlier), multi-speaker-dubbing (speaker count
     moved). overdub/CLAUDE.md facts: web_embedded shapes, phantom names, --transcribe-only,
     timings moved by a transcript pass + the mux union's remaining overlap, Silero punctuation.
     Fixed in place: route-B skill step 4 no longer names `--repair-asr` as the action on Parakeet
     (2 entries); repair-fixture.md and the stamp_repaired docstring said "refuses" where the code
     warns. Deleted (10): the lever-2 proposal (echo of BUILT), the two dub-destroying
     `--transcribe-only` entries (fixed 7566471 / 05b5f49), two correction entries (applied), the
     single digest miss, the microsecond STOP window, work-exp citations of a closed task, the
     cli.py length note, the `.agents/skills/` mirror (the owner removes the directory). -->
