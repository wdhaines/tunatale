# Lesson Authoring — Story-JSON round-trip (design)

Status: **implemented** (2026-07-01) — `app/storage/lesson_io.py` + `GET /api/story/{id}/source` /
`POST /api/story/import`; the build step is the module-level `build_lesson_from_story`
(`app/generation/story.py`). One deliberate deviation from decision #4's mechanism: the exact
Story JSON is persisted inside `generation_metadata["story"]` (stashed by the build step itself)
rather than a new `lessons.story_json` column — no schema migration, and *both* generated and
imported lessons carry their exact source, so export is byte-exact for anything built after
2026-07-01; reconstruction remains the fallback for older rows. Validation additionally requires
`lines[].translation` (build_translated_section hard-accesses it), and import responses carry
`warnings` for speakers missing from the voice map.

## Motivation

Two forces converge:

1. The free Groq models we can use (gpt-oss-120b, llama-4-scout, qwen) all have
   real quality gaps — most importantly **scrambled speaker logic** (the clerk asks
   the price, the customer answers it) and occasional EN/NO mixing. gpt-oss-120b is
   the best of them but not perfect.
2. We want Claude Code (or any model in the editor) to be able to **edit a generated
   day, or author one from scratch**, without a Groq call.

If lessons live in an **editable file format**, both problems shrink: the LLM
produces a *first draft*, and a human or Claude polishes the file by hand. Model
choice stops being load-bearing.

## Core principle: Story JSON is source, the Lesson blob is a build artifact

There are already two representations of a lesson in the codebase:

| Representation | Where it lives today | Shape | Role |
|---|---|---|---|
| **Story JSON** | *thrown away* after generation | compact dialogue | the thing you'd hand-write |
| **Lesson blob** | `lessons.data_json` in `tunatale_<lang>.db` (`Lesson.to_json()`) | expanded: 4 sections, per-phrase `voice_id`, tokenized glosses | playable artifact, consumed by audio + review + sync |

The Lesson blob is *derived* from Story JSON by `StoryGenerator._parse_response()`
(`backend/app/generation/story.py`), which:
- expands each scene into the NATURAL_SPEED / SLOW_SPEED / TRANSLATED sections,
- resolves each line's `speaker` → a TTS `voice_id` via `language.tts_voice_map`,
- runs the **lemmatizer** (classla) over every L2 line to build the word→lemma map
  used for word-state coloring and glosses.

So the design is: **treat Story JSON as source code and the Lesson blob as a
compiled artifact.** Author/edit the source; rebuild the artifact.

## The Story JSON schema (authoring contract)

This is exactly what `_parse_response` consumes and what `build_*_section`
(`section_builder.py`) reads — verified against the code, not invented:

```json
{
  "title": "Buying a Train Ticket and Finding the Platform",
  "key_phrases": [
    { "phrase": "Hvor er billettautomaten?", "translation": "Where is the ticket machine?" }
  ],
  "scenes": [
    {
      "label": "At the Ticket Counter",
      "lines": [
        { "speaker": "female-1", "text": "Jeg vil ha en billett til Bergen, takk.", "translation": "I would like a ticket to Bergen, please." },
        { "speaker": "male-1",   "text": "Enveis eller tur-retur?", "translation": "One-way or round-trip?" }
      ]
    }
  ],
  "dialogue_glosses": [
    { "word": "billettautomaten", "translation": "the ticket machine" }
  ],
  "morphology_focus": []
}
```

Field notes (all load-bearing):
- **`scenes[].label`** — English scene header, spoken by the narrator voice. Required
  by `build_natural_speed_section` (`scene["label"]`, hard key access).
- **`lines[].speaker`** — role string (`female-1`, `male-1`, `female-2`, …). Mapped to
  a voice by `_resolve_voice`; unknown speakers fall back to the narrator voice. This
  is the field to get *right* for coherent two-speaker flow — the free models'
  weak spot.
- **`lines[].text`** — the L2 (Norwegian/Slovene) line.
- **`lines[].translation`** — English; becomes `generation_metadata.sentence_translations[text]`
  (the Anki Back Extra / interlinear source).
- **`dialogue_glosses[].word`** — an L2 surface (conjugated form ok); `.translation` its
  gloss. Surface + lemma both keyed (lemma via the sentence-aware lemmatizer).
- **`morphology_focus`** — optional list, passed through to metadata.
- **`dialogue_glosses[].kind`** — optional: `"name"` or `"loan"`. Such a word is never
  broken into syllables in the key phrases' build-up (tunatale-lat6). Names a story does
  not mark are found by their capitals (any capital that does not start a sentence).
- **`buildup`** — optional: `{"min_syllables": 3}` breaks only words of 3+ syllables in
  the key phrases' build-up (a Wolff lesson). Without it, 2-syllable words break too.

#### What the key phrases' build-up keeps (tunatale-lat6)

The owner tuned these rules on 2026-11-09 (Wolff 2b's key phrases ran 10:14 under the
full build). Every story-built lesson, generated or imported, gets them
(`app/generation/buildup_rules.py`):

- the backward build always stays (`baay`, `ilang baay?`, `niy ilang baay?` … the phrase);
- a word is broken only from `min_syllables`, never if it is a name or a loan, and at
  most once per lesson; an unbroken word is said only in the backward rungs, except the
  phrase's last word, where the build starts;
- a broken word of 3+ syllables is built root first when the language's `prefix_fn`
  splits it cleanly (`lisod`, `maglisod`), else two syllables at a time from the end
  (`ila`, `ilaila`, `ipailaila`).

Words the learner knows well are trimmed later, at publish (`known_buildups.py`), and so is
a word made of a prefix the learner has (`pattern_gate.taught_prefixes`: a passed pattern, or
on the owner's deck one brought from Tagalog, ma-/na- and mag-/nag-) and a well-known root.
Export does not write `buildup` or `kind` back, so a re-imported export is built with
the defaults.

### `cards`: the lesson's own card list (optional, tunatale-h0q3.43)

A course lesson (Wolff's *Beginning Cebuano*) says which cards it adds, in the
order they should reach the deck:

```json
"cards": {
  "set": "wolff-01b",
  "items": [
    { "kind": "word", "form": "nagdali", "translation": "am (is, are) in a hurry" },
    { "kind": "sentence", "line": 15, "speaker": "Ínting", "role": "male-1",
      "text": "Kay nagdalî man ko.", "spoken": "Kay nagdali man ko.",
      "english": "Because I'm in a hurry.",
      "glosses": [{ "word": "kay", "gloss": "because" }],
      "cue": { "speaker": "Ínting", "role": "male-1", "text": "Aa, ayáw na lang.",
               "spoken": "Aa, ayaw na lang.", "english": "No thank you!", "glosses": [] },
      "whole": true,
      "blanks": [{ "form": "man", "gloss": "here: giving a reason" }] }
  ]
}
```

- **`set`** — a slug that stays the same across re-imports. Card keys use it
  (`sent:<set>:<line>[:<start>-<end>]`), never the lesson id, so a re-import
  mints nothing twice.
- **Order is the author's**: the words a sentence uses come before it, and within a
  sentence the blank cards come before the whole-sentence card (one unknown at a time).
- **`text`** is what the card shows (Wolff's accents); **`spoken`** must be one of the
  story's own lines, because its take is the card's audio. `role` and `cue.role`
  must be in the voice map.
- **When cards mint**: all of them, NEW, when the lesson is marked studied ("I
  listened"); at import if that curriculum day was studied already. The deck's
  new-card limit paces them, and the Anki writer places course notes (tag
  `tt-course`) first-in-first-out ahead of the frequency deck
  (`sync_writer.py::_next_course_position`).
- Format rules and their messages: `tests/test_lesson_card_list.py`;
  `app/srs/lesson_cards.py::validate_cards`.

### `drills`: the story's own drills (optional, tunatale-h0q3.3)

A story may author the drills its lesson ends on. They become ONE section — the
type the affix drill already uses, so the player's Drill phase and the hands-free
run play them unchanged — after the dialogue sections:

```json
"drills": [
  { "kind": "substitution", "speaker": "female-1", "model": "Jeg skal hjem.",
    "steps": [{ "cue": "hun", "answer": "Hun skal hjem." },
              { "cue": "vi",  "answer": "Vi skal hjem." }] },
  { "kind": "question_answer", "speaker": "female-1", "answer_speaker": "male-1",
    "steps": [{ "cue": "Hvor skal du?", "answer": "Jeg skal hjem." }] },
  { "kind": "true_false",
    "steps": [{ "cue": "Hun skal hjem.", "answer": "Nei." }] }
]
```

- **`kind`** — `substitution`, `question_answer`, `true_false` or
  `transformation`. A substitution drill needs its **`model`**, the sentence the
  learner changes; the other kinds have none. A transformation drill is Wolff's
  a/b pairs: each step's `cue` is a sentence and its `answer` the same sentence
  changed (active to passive, singular to plural), in one voice.
- **`instruction`** — the narrator's English line before the drill, instead of
  the kind's own. Required on a transformation drill, which has no line of its
  own because what changes differs from step to step (`"Make it passive."`).
- **`instruction_note`** — a grammar hint the narrator says in English right after
  the instruction, on any kind of drill (`"Words like I and this go right before the
  verb."`), or after the steps the drill shows (below). Optional. Keep it out of
  `instruction`, so the instruction can switch language (below).
- **`steps`** — non-empty, each with a `cue` (what the learner hears, then
  answers into the pause) and its `answer` (always given, then repeated).
- **A step's card** (optional, tunatale-h0q3.63) — **`english`**, shown on the back
  of the drill card and never on its front or in the audio; **`cue_written`** and
  **`answer_written`** (and the drill's **`model_written`**), the accented spelling
  the card shows instead of the plain text. The audio says the plain text.
- **`speaker`** — the role that says the cue and the model; optional. Without it
  the drill goes to the dialogue's first character. **`answer_speaker`** — the
  role that says the answer, on a question-and-answer drill only; without it the
  answer is the first character who is not asking. The other kinds answer in the
  cue's voice and ignore `answer_speaker`. Every role must be in the language's
  voice map, or the import is refused by name.
- **What the narrator says** — "Drill" once, then one short English line at the
  start of each drill: "Change the sentence.", "Answer the question.", "True or
  false?", or the drill's own `instruction`. Nothing between steps.
- **`shown`** (optional, tunatale-h0q3.109) — how many of the first steps the drill
  does for the learner, as Wolff's informant does at the blackboard: at least 1,
  fewer than the steps. The drill then opens: instruction, model, its English
  (**`shown_english`**, a substitution drill only), "Listen.", the shown cues and
  answers in the drill's voice ("Next" between two of them, and room after each to
  think and say it), the note on what was just heard, "Now you.", on a substitution
  drill the last shown answer once more (the sentence the first cue changes,
  tunatale-3rhp), and the steps from the next one on. It goes on from there rather than starting again: each
  step changes the one before it. `shown_english` is the model's English as the
  narrator says it, not `model_english`, which is the card's ("(near you)" and all).
  The shown steps stay on the drill card; Read lists them first, marked as examples.
- **A word of the lesson's language in an English line** (tunatale-h0q3.109) — the
  narrator's voice reads one as English (the owner heard "ako" as A-K-O). In an
  `instruction`, `instruction_note` or `shown_english`, name one only when the line
  is about that word, and mark it: `"Make it positive, with {may}."`. One mark a line,
  one word. The word is said in the key-phrase voice (Kore for Cebuano), joined to the
  English around it as one sentence; every screen shows it without the braces. An
  unmarked one is refused at import by name: a word at least 100 times more frequent
  in the language's written text than in English's (`ako`, `og`, `wala`;
  `app/generation/english_lines.py`), or one the language lists because English has
  it too (Cebuano `may`: write "can"). `to`, `say`, `pay`, `lay` and the lesson's own
  names read as English.
- **Wolff 4 onward** (design-drill-openings-2026-12.md):
  - every substitution and transformation drill gets `shown: 1`; `shown_english` is
    the English Wolff prints over the step;
  - raise `shown` until the shown steps hold the contrast the step's heading names
    (a name against a pronoun, with and without *may*);
  - write a note only when something moves or changes form: one or two short
    sentences, at most 22 words, about what was just heard, in plain words (I, he, the
    verb, a name), true of every step;
  - a Cebuano word only when the line is about that word, marked, one a line;
  - the check is part of the build: each note comes with a test over its drill's
    steps, as `~/Books/wolff/tt/l03_teach.py` does.
  "Listen." and "Now you." stay English, like the note: no source in the library has
  a Cebuano "now you".
- **A story of drills alone** — a story may have `drills` and no `key_phrases`
  and no `scenes` (a Wolff Practice lesson, tunatale-h0q3.58). Its lesson is the
  drill section alone: no empty key-phrase or dialogue tracks are rendered, the
  player draws no phase row, and the page offers no Read mode, as for an affix-drill
  grammar lesson. Its drills speak in female-1 unless they name a `speaker`.
- Export writes `drills` back verbatim (they are part of the persisted source),
  and their target-language text is normalised like every other L2 field.

### `instructions_l2`: the narrator's instructions in Cebuano (optional, tunatale-h0q3.16)

`"instructions_l2": true` lets a lesson say its instructions in the learner's
language. Absent, the lesson builds exactly as before. Cebuano only so far: a
language with no `drill_instructions.json` refuses it.

- **Which lines switch**: "Say it with the new word." (also what a substitution
  drill says by default here, in place of "Change the sentence."), "Answer the
  question.", "Listen to each sentence. Is it true or false?", and the
  take-a-role line. Everything else the narrator says stays English: an
  `instruction_note`, a one-off `instruction`, titles, speakers' names.
- **When**: each line by itself, once the learner knows its words: the rule the
  screens' labels follow (`app/srs/ui_switch.py`; the words are listed per line in
  `drill_instructions.json`). English until then, the Cebuano alone after, never
  both (owner, 2026-12-21). It is asked when the lesson is made
  (`app/generation/drill_instructions.py::switch_instructions`) and stays in the
  recording: making a day again can switch it, learning a word later does not.
- **`take_role.instructions_l2`** — required beside it when the story has
  `take_role`: each speaking character's line, `{ "Perla": "Ikaw si Perla.",
  "Driver": "Ikaw ang drayber." }`.
- **Refused**: an `instruction` that says one of these lines and goes on (put the
  rest in `instruction_note`), and a drill cued by the voice that says the
  instructions (the key-phrase voice, Kore for Cebuano), which a drill with no
  `speaker` in a story with no dialogue would be.
- **On the screens** the instruction shows as said; a long-press shows its English.

### A Take a Role lesson: `take_role.scenes` (tunatale-h0q3.110)

From Wolff 3 on, Take a Role is its own lesson, at the end of each part's block,
after the practices and just before the next part (owner, 2026-12-17). Wolff 1
and 2 keep it as the last pass of the dialogue lesson. A role lesson keeps the
dialogue's lines inside `take_role` and has **no top-level `scenes`**:

```json
{ "title": "Take a Role: Looking for a Room (Wolff 3, part 1)", "gemini_model": "gemini-3.8-flash-tts",
  "take_role": { "scenes": [ ...the part's scenes, unchanged... ], "instructions": { ... }, "names": { ... } } }
```

- **Why inside `take_role`**: Grade's sentence lines, the lesson card list and the
  card part of a price read `story["scenes"]`. A role lesson that carried them would
  offer every dialogue line again on Grade, under a new card set, with no error. Its
  lines are already the dialogue lesson's cards, so Grade offers nothing here.
- **Built**: the TAKE_ROLE sections alone, phrase for phrase the ones the same scenes
  give a dialogue lesson, so every clip is already rendered (0 new Cebuano clips for
  Wolff 3's three). No words are measured or glossed: no `dialogue_glosses`.
- **Refused**: top-level `scenes`, `key_phrases`, `drills`, `cards` or `exercises`
  beside `take_role.scenes`, by name. Its lines are checked like a dialogue's, each
  with its `character`, and named by their place (`take_role.scenes[0].lines[1]`).
- **On the screens**: the curriculum row says "Take a Role"; the Listen player opens
  on the role track with no phase row (the Role, English and Names chips work); the
  rotation counts the role lesson's own studies, the biggest part first; hands-free
  plays it even on a device that turned the Take a Role pass off, since it is the
  lesson's one pass. It is Listen only: no Read/Listen switch, no transcript, no
  word counts.
- **The dialogue lessons it comes from** lose `take_role`, so their Role tab and last
  hands-free pass go with it. Two dialogue lessons of one part join into one role
  lesson (Wolff 3 part 1: days 17 and 19). Wolff's files: `tt/make_l03_roles.py`.

### A role on a story lesson: the day's `practice` (tunatale-frl5.4)

A lesson the model writes can end on Take a Role too. The choice is the **day's**, not
the story's: a day of the plan file with `"practice": "take_role"` (beside `pattern`,
which wins if both are named).

- **The prompt** then asks for a `character` on every spoken line, and for no verb
  pattern: one practice a lesson. A day with no choice sends the prompt it always did.
- **At publish** (`app/generation/story_role.py::add_role`) the neighbouring scenes with
  the most lines are played: 15 to 40 lines, 2 to 4 characters, one of whom says 5.
  Narration lines are left out. A character with fewer than 5 lines is heard and not
  offered. The narrator says "Take Kari's part." Every line is the dialogue's own clip.
- **No role, and `PRACTICE_ROLE_REFUSED` in the log** when a spoken line has no
  `character` or no English, when one character speaks in two voices, or when no scenes
  fit. The lesson is published without it.
- **Left alone**: a story with its own `take_role` or `drills`, or `"closing_drill": false`.
- What was picked is in `generation_metadata["practice"]`, never in the story, and a day
  made again keeps its role.

## File format & location

**Recommendation: JSON**, 1:1 with the schema above (no transform, no new
dependency, identical to the LLM's own output). Claude edits JSON fine; the escaping
cost is low because lines are short.

Proposed layout (one file per curriculum-day, language-scoped):

```
lessons/
  no/
    at-the-train-station/day-01.json
  sl/
    <curriculum-slug>/day-01.json
```

A sidecar or a top-of-file block carries the binding metadata the DB row needs:
`curriculum_id`, `day`, and (on export) the source `lesson_id`. Options:
- **(a)** wrap: `{ "curriculum_id": "...", "day": 1, "story": { ...schema... } }`
- **(b)** keep the file pure Story JSON and pass `curriculum_id`/`day` as import args.

Lean toward **(a)** — self-describing files are easier for Claude to pick up cold and
re-import without remembering CLI args. (Decision for the user — see Open questions.)

## Export path (lesson → file)

`export_lesson(lesson_id) -> Story-JSON file`

Story JSON isn't persisted today, so export **reconstructs** it from the stored
Lesson (fully recoverable — checked against the model):
- `title` ← `Lesson.title`
- `key_phrases` ← `Lesson.key_phrases` (`KeyPhraseInfo.phrase/translation`)
- `scenes` ← walk the NATURAL_SPEED section: each `role="narrator"` English phrase
  starts a new scene (`label`); following L2 phrases become `lines` with
  `speaker=phrase.role`, `text=phrase.text`,
  `translation=generation_metadata.sentence_translations[text]`
- `dialogue_glosses` ← `generation_metadata.token_glosses`
- `morphology_focus` ← `generation_metadata.morphology_focus`

(The first NATURAL_SPEED phrase is the section title "Natural Speed" — skip it.)

## Import path (file → rebuilt Lesson)

`import_lesson(file) -> saves a new Lesson`

1. Read the file, split metadata (`curriculum_id`, `day`) from the `story` payload.
2. Feed the story payload straight into `StoryGenerator._parse_response(story, language)`
   — **the exact same build step generation uses**, so authored and generated
   lessons are byte-identical in shape (this is the whole point: one build path).
3. `store.save_lesson(new_lesson_id, curriculum_id, day, lesson)`.

Because import reuses `_parse_response`, it inherits the **lemmatizer requirement**
(classla). Two consequences:
- Import must run in a process where the lemmatizer is available (same as the backend).
- Word-state coloring is **regenerated from the edited text** — edit a line and its
  coloring/glosses update on import, for free. No stale coloring.

Downstream (audio, `/review`, Anki sync) already consumes `save_lesson` output, so an
imported day flows through unchanged. New collocations still enter Anki only via the
existing `/listen` → `sync_create_new` contract (`.claude/rules/anki-sync.md`), which
this feature doesn't touch.

*Current state (2026-11):* every import now goes through `publishing.py::publish_lesson`,
so a story imported into a curriculum day of a language with affix patterns (Cebuano)
ends on the same closing affix drill a generated one does: it is appended at publish by
`CurriculumDayTarget.prepare`, not by the import path (walkthrough §6.8, §6.12).
`"closing_drill": false` in the story keeps it off, on import and on every rebuild. Wolff's
lessons say so from Lesson 4 on: his Pattern Practices drill the verbs (owner, 2026-12-21,
tunatale-h0q3.122).

## Workflows this unlocks

- **Fix a bad generation.** Generate on gpt-oss → export → I edit the `speaker`
  fields / rewrite an incoherent line → import. No re-roll, no lost good lines.
- **Author a day from scratch.** I write `day-03.json` by hand against the schema →
  import → playable lesson with correct coloring. Zero Groq calls.
- **Version lessons.** Story-JSON files are diffable and can be committed; the DB blob
  is a build artifact you can regenerate.

## Validation & round-trip fidelity

- **Schema validation on import** — reject missing `scenes[].label`, `lines[].speaker/text`,
  `key_phrases[].phrase/translation` with a clear error (today `_parse_response` does
  hard `[]`-key access and would `KeyError`; import should validate first and message
  well).
- **Round-trip test** — `export(import(f)) == f` (modulo key ordering) for a known file,
  and `import(export(lesson))` produces a Lesson equal to the original for a
  generated lesson. This pins reconstruction fidelity.
- **Speaker coverage** — warn if a `speaker` isn't in `language.tts_voice_map` (it will
  silently fall back to the narrator voice = mono-voice audio).

## Surface: API (+ trivial CLI wrapper)

Two endpoints under the existing `/api/story` router (language resolved from the
`X-TT-Language` header, like every other content route):

- `GET /api/story/{lesson_id}/source` → the self-describing Story-JSON file body
  (reconstructed from the stored Lesson, or the persisted raw source when present).
- `POST /api/story/import` → body is a self-describing file; rebuilds the Lesson via
  `_parse_response` and `save_lesson`; returns the new `lesson_id`.

### Story prompt export (manual mode)

`GET /api/story/prompt?curriculum_id={id}&day={day}&strategy={WIDER|DEEPER}` returns
`{system_prompt, user_prompt}` — the exact prompts the Groq story generator would send.
No LLM call, no persistence. Used by the manual copy/paste flow: the user copies the
prompts into Claude chat and pastes the reply back via the `raw` import variant.

### Raw paste import

`POST /api/story/import` accepts an optional `raw` field (string) instead of `story`
(dict). Exactly one of `story` or `raw` must be provided (Pydantic model validator
→ 422 otherwise). When `raw` is set, the text is parsed through `parse_json_object()`
(`app/generation/json_parsing.py`) which strips think-blocks, fences, and surrounding
prose — the single hygiene path for pasted text. The parsed dict then flows through the
existing `import_lesson` path unchanged.

**Lemmatizer-on-request-path is already the norm** — `POST /api/story/generate` runs
`_parse_response` (and thus classla) on the request path today, with a background
`_prewarm_lesson` task. Import mirrors that exactly, so it adds no new architectural
concern. The import/export logic lives in a plain module (`app/storage/lesson_io.py`)
that the routes are thin wrappers over, so a `python -m app.storage.lesson_io`
CLI is a trivial add if the editing loop ever wants it offline.

## Settled decisions (2026-06-30)

| # | Decision | Choice |
|---|----------|--------|
| 1 | File wrapper | **Self-describing** `{curriculum_id, day, story}` |
| 2 | Format | **JSON**, pretty-printed (2-space indent, `ensure_ascii=false`) |
| 3 | Surface | **API** (`GET …/source`, `POST …/import`); logic in `lesson_io.py`, CLI is a trivial later add |
| 4 | Source of truth | **Both** — reconstruct-from-Lesson now; persist raw Story JSON at generation time as a fast-follow so new lessons have an exact source, reconstruction is the fallback for legacy |
| 5 | Location | Repo **`lessons/<lang>/<curriculum>/day-NN.json`**, export-on-demand (generation still writes the DB; you export only days you choose to curate) |

## Testing plan (TDD, when we build)

- Unit: reconstruct Story JSON from a hand-built `Lesson` (export); rebuild `Lesson`
  from a Story-JSON dict (import) — assert sections/metadata match.
- Round-trip: `import(export(lesson))` equality on a generated fixture.
- Validation: each required-field omission raises a clear error, not `KeyError`.
- Integration: imported day appears in `/review-queue` / audio like a generated one.
- No new mock boundaries; the lemmatizer is real (uses the existing test lemmatizer
  path). Follows `.claude/rules/tdd.md` red-green-refactor.
