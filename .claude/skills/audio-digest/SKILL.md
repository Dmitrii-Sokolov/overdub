---
name: audio-digest
description: "A digest → a spoken Russian mp3 in the pipeline's main TTS voice: takes a digest from digests/ (or runs digest first for a URL or media file), turns Parts 1-3 and the closing summary into connected prose a voice can read, and synthesizes it with scripts/narrate.py. Saves digests/<name>.narration.txt and digests/<name>.mp3. Trigger on '/audio-digest <digest file, URL or media file>', 'озвучь выжимку', 'выжимка голосом', 'аудио-выжимка', 'сделай выжимку и озвучь', 'read the digest aloud'. For the written digest alone use digest; for a dub of the video itself use overdub-sonnet-batch."
---

# audio-digest — a digest → an mp3

Argument: a digest file under `digests/`, or anything the `digest` skill takes.

## Steps

1. **The digest.** A `digests/*.md` argument is used as it is. For a URL or a media file run the
   `digest` skill first, in full, its printed digest and footer included, and continue with the
   file it saved.
2. **Write the narration** with Write to `digests/<digest name>.narration.txt`. It is the digest
   said aloud, lightly reworked, not a new text:
   - Source: Parts 1-3 and the closing summary, in the digest's order. Nothing the digest does not
     say. Part 4 and the links are left out: an outline with time ranges is for the eye.
   - Open with what the talk is, its publication date and today's date. Bullets become sentences,
     groups become paragraphs separated by a blank line.
   - Every «(устарело)», «(не сбылось)» and «(по памяти)» mark is spoken as a caveat beside its
     claim. A Part 3 item goes next to the topic it corrects. A narration without them voices a
     stale claim as a fact.
   - The text is what the voice says, letter for letter. Cyrillic only: no Latin, no digits, no
     markdown, no URLs. Numbers, years and dates in words, in the case the sentence needs. Names
     transliterated (Лекун, Мета), an abbreviation replaced by its Russian term or spelled as it
     is said.
   - Punctuation is the only pause control. The engine voices `. , ! ? : ; …` and a dash, and a
     dash pauses longer than a comma. Quotes and parentheses it deletes without a trace (measured
     2026-11-24: the audio is byte-identical with and without them), and the script does not
     check for them, so an aside goes between commas or into its own sentence.
   - A `+` before the stressed vowel for a name or a rare word the engine may misplace
     (`Лек+ун`, `М+ета`).
3. **Synthesize**, from the repo root:

   ```powershell
   .venv-asr\Scripts\python.exe -X utf8 scripts\narrate.py digests\<digest name>.narration.txt
   ```

   The mp3 lands beside the text. The voice is `tts_voice` of `overdub.toml`, the same one the
   dub uses.
4. **Read the log.** `[refused]` names a chunk with a Latin letter, a digit or anything else the
   normalizer would rewrite: fix the TEXT and run again, the script does not normalize on purpose.
   `SHORT` beside a chunk means the audio is well under the voice's duration model, so the engine
   dropped part of it: find what it could not say in that chunk, rewrite, run again.
5. **Hand over.** Send the mp3 with SendUserFile when the tool is there. Then report in the chat:
   the mp3 and the narration paths, the duration from the log's last line, and what the narration
   leaves out of the digest.

## Limits

- The log checks duration, not sound. Say in the report that nobody listened to the result: a
  wrong stress or a flat phrase is found by ear only.
- A digest is rewritten when the narration needs a claim it lacks, never the narration alone:
  the mp3 must not say more than the digest of record.
