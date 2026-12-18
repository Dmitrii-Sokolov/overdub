---
name: audio-digest
description: "A digest → a spoken Russian mp3 in the pipeline's main TTS voice: takes a digest from digests/ (or runs digest first for anything else it takes: a YouTube URL, a video or audio link from another site such as Vimeo, a podcast episode or a direct .mp3 link, a media file, pasted text, a .txt / .md / .pdf file, an article link), retells the whole of it as connected prose a voice can read, and synthesizes it with scripts/narrate.py. Saves digests/<name>.narration.txt and digests/<name>.mp3. Trigger on '/audio-digest <digest file, URL, file or text>', 'озвучь выжимку', 'выжимка голосом', 'аудио-выжимка', 'сделай выжимку и озвучь', 'read the digest aloud'. For the written digest alone use digest; for a dub of the video itself use overdub-sonnet-batch."
---

# audio-digest — a digest → an mp3

Argument: a digest file under `digests/`, or anything the `digest` skill takes.

## Steps

1. **The digest.** A `digests/*.md` argument is used as it is. For anything else the `digest`
   skill takes (a YouTube URL; a video or audio link from another site: Vimeo, a podcast episode,
   a direct `.mp3` link; a media file; pasted text; a `.txt`, `.md` or `.pdf` file outside
   `digests/`; an article link) run that skill first, in full, its printed digest and footer
   included, and continue with the file it saved. A link the digest could not download is named
   in its footer with the next step; when it was the only input, there is no digest to narrate.
2. **Write the narration** with Write to `digests/<digest name>.narration.txt`. It is the digest
   retold for the ear, not a new text:
   - Source: the whole digest, in its own order, whatever headings it has. Nothing the digest
     does not say, and no idea of its list dropped. What is for the eye is left out: timecodes,
     frame marks (`[кадр 12:34]`, `[2, кадр 14:05]`; the idea a frame carries stays), page and
     heading marks (`[с. 12]`, `[§ Хранение]`, `[2, с. 5]`), links, source numbers,
     the «Опущено» line and a chronological outline with time ranges where an older digest has
     one.
   - Open with what the talk is and the date the digest was assessed on: its checks and caveats
     hold as of that date, not as of the day the narration is written. The date stands in the
     header line under the digest's title, before the link, as «оценка на ДД.ММ.ГГГГ». An older
     digest has another form: «оценка на YYYY-MM-DD», «оценено ДД.ММ.ГГГГ», «Оценка на …» or
     «Выжимка на …», sometimes on the header's second line. A header with no assessment date,
     or a digest with no header line: the date is the `<YYYY-MM-DD>` of the file name. The
     title and the publication date are spoken only when the digest itself has them; neither is
     looked up or worked out from anything else.
   - The listener hears the mp3 on another day, so nothing in the narration places a fact at
     the day the digest was written by a relative word. The assessment date is spoken as a
     date, never as «сегодня». Where the digest speaks in its own voice of its own day, in a
     check line, a conclusion or anywhere else («как обстоит дело на сегодня», «главный рычаг
     сейчас», «вышло вчера»), the narration names the assessment date or counts from it («на
     второе декабря», «на дату оценки», «за день до оценки»). A word that only leads the
     story on («теперь о рынке») is not such a word and stays.
   - The digest's opening points are told once, as the introduction; the list then develops
     them without saying them again word for word. Bullets become sentences, a group becomes a
     paragraph that names its theme in its first sentence, paragraphs are separated by a blank
     line.
   - What an idea rests on, the words in parentheses at the end of an item, is spoken only where
     it changes how far the listener should trust the claim: an opinion, a forecast, weak data,
     «общее место», or hard evidence worth naming («по его собственным данным за год»). «Опыт
     автора» after every sentence is noise; say once whose experience the talk is.
   - Every check line, and every «(устарело)», «(не сбылось)» and «(по памяти)» mark of an older
     digest, is spoken as a caveat beside the claim it concerns. A narration without them voices
     a stale claim as a fact. A check line is a nested item under its claim that opens with
     «Проверка на ДД.ММ.ГГГГ: …». An older digest has other forms: a bare «Проверка:», a check
     saying how things stand «на сегодня», or the checks gathered in a section «Проверка на
     сегодня» (`## Часть 3. Проверка на сегодня`) instead of under their claims. A check line's
     date is spoken only when it is a different day from the header's assessment date, whatever
     format either is written in: a check made on the assessment day holds as of the date the
     opening already said, and one added later is heard with its own day.
   - The text is what the voice says, letter for letter. Cyrillic only: no Latin, no digits, no
     markdown, no URLs. Numbers, years and dates in words, in the case the sentence needs. Names
     transliterated (Лекун, Мета), an abbreviation replaced by its Russian term or spelled as it
     is said.
   - Punctuation is the only pause control. The engine voices `. , ! ? : ; …` and a dash, and a
     dash pauses longer than a comma. A hyphen inside a word stays (кто-то). Anything else that
     is not a Russian letter it deletes without a trace: quotes, parentheses, `%`, `№`, `§`, `/`
     (measured 2026-11-24 and 2026-12-08: the audio is byte-identical with and without them).
     The script refuses a text that has one, so an aside goes between commas or into its own
     sentence, and a symbol is written as the word it stands for («сорок процентов»).
   - No sentence over 600 characters (`MAX_SENTENCE_CHARS` of `scripts/narrate.py`): the script
     refuses it, because the engine raises on a call whose audio would run past about a minute
     (measured 2026-12-08).
   - A `+` before the stressed vowel for a name or a rare word the engine may misplace
     (`Лек+ун`, `М+ета`).
3. **Synthesize**, from the repo root:

   ```powershell
   .venv-asr\Scripts\python.exe -X utf8 scripts\narrate.py digests\<digest name>.narration.txt
   ```

   The mp3 lands beside the text. The voice is `tts_voice` of `overdub.toml`, the same one the
   dub uses.
4. **Read the log.** `[refused]` names a chunk the script will not synthesize and says why. It
   lists the characters the engine does not say: a Latin letter, a digit, a quote, a parenthesis,
   a symbol such as `%`. It says that a sentence is over the length limit and has to be split. Or
   it shows what the normalizer would rewrite the chunk to. Every refusal comes before the first
   synthesis call, so there is no mp3 yet: fix the TEXT and run again, the script does not
   normalize or split on purpose.
   `SHORT` beside a chunk means the audio is well under the voice's duration model, so the engine
   dropped part of it: find what it could not say in that chunk, rewrite, run again.
5. **Hand over.** Send the mp3 with SendUserFile when the tool is there. Then report in the chat:
   the mp3 and the narration paths, the duration from the log's last line, and what the narration
   leaves out of the digest.

## Limits

- The log checks duration, not sound. Say in the report that nobody listened to the result: a
  wrong stress or a flat phrase is found by ear only.
- A digest is rewritten when the narration needs a claim it lacks, never the narration alone:
  the mp3 must not say more than the digest of record. A check or a caveat the rewrite adds is
  written as a check line, «Проверка на ДД.ММ.ГГГГ: …», with the day it was made, and
  the narration says that day beside it when it differs from the header's. The header's
  assessment date moves to the day of the rewrite only when the whole digest was checked
  again on that day: the same pass a new digest gets (section «ПРОВЕРКА НА ДАТУ ОЦЕНКИ» of the
  digest skill's `prompt.md`), over every checkable claim, not only over the check lines
  already written. An older digest's «(устарело)» and «(не сбылось)» marks count as check
  lines: within the pass's limits each check line and each mark is checked again and either
  rewritten as a check line of that day by the prompt's rules or removed, never carried to
  the new day unchecked. A pass whose limits did not reach every line and mark is not a
  full one. A digest that had no check line and gets one added caveat keeps its header's
  date: its other claims were not checked that day. After a full pass every check line
  carries that day, or the rechecked claims would be voiced as checked earlier. Otherwise the
  header's date and the older lines' and marks' dates stay as they were and the new line
  carries its own day, or the older checks would be voiced as fresh.
