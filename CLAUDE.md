# CLAUDE.md — story pipeline

> Brief in, YouTube Short out. A free, automated pipeline that turns stories into
> narrated, illustrated videos: images from the Agnes image API (free for now; Kaggle's free GPU
> is the fallback) and a laptop for everything else. Niche-agnostic: each channel is a profile file.

## What this is

A faceless YouTube channel engine. A **channel profile** (`channels/<name>.json`)
holds everything niche-specific; the code is generic. Each video is a **story**
(`scenes/<id>.json`): storytelling narration + one image prompt per scene. An LLM
(Agnes, Gemini or Groq free tier, or Claude) drafts the story, a human approves it, Agnes renders the images (Kaggle if Agnes is unavailable or
becomes paid), the laptop
narrates, animates and captions it (upload is next).

The first channel is `bible` (Bible stories); `horror` exists as a second example.

Two ways to draft: the **one-pass drafter** (`script.py --channel ... --brief ...`, v1) and the **story engine**
(`script.py init|beats|write <series>/<ep>`): a hand-written research file, a beat sheet, then a script whose
narration is split into **segments labelled by source tier** (scripture / history / tradition / drama), checked by
`checks.py`. The engine's goal: the most gripping version of the story that never contradicts scripture, with
everything from outside the Bible attributed out loud.

**Guiding constraint: it costs ₦0 to run.** No paid APIs, no paid GPUs. If a change adds a
recurring cost, flag it before making it. **Exception, chosen by the user:** `script.py
--provider claude` is paid (~$0.05-0.10 per draft, billed to the user's Anthropic org via the
`ant auth login` profile); Gemini's free tier stays available and is the default unless
`LLM_PROVIDER=claude` is set in `.env`. `--provider groq` (free tier, `GROQ_API_KEY`) is also ₦0. `--provider agnes` (`agnes-3.0-flash` via `AGNES_API_KEY`, free for
now) was the `.env` default 2026-12-01; since 2026-12-02 it is `LLM_PROVIDER=gemini` (`gemini-3.5-flash`, best free quality), and the story engine + ideas.py fall back gemini -> agnes -> groq on failure (`story_engine.FALLBACK_ORDER`; never to paid Claude; none when `--provider` is given). `agnes-3.0-pro` is paid per token - never default to it. **Images: Agnes is the renderer** (`--backend agnes`, the default; free
per the user as of 2026-11-30) **until its free API becomes paid**; then switch to the Kaggle GPU (`IMAGE_BACKEND=kaggle`
in `.env`), the weaker but free substitute. Keep the Kaggle path working, but don't put new effort into it.

## Architecture

```
LAPTOP                                          AGNES API (default)  /  KAGGLE (fallback, free GPU)
──────                                          ────────────────────────────────────────────────────
script.py  ── Gemini/Groq/Claude────▶ scenes/<id>.json  "status": "draft"
                                         │
                        HUMAN REVIEW → "status": "approved"
                                         │
run_kaggle.py ─┬─ agnes.py: one POST per scene (portraits as data URIs) ──▶ images/<story>/scene_XX.png
               │
  --backend kaggle:
               └─ approved stories + channels/*.json ──▶ bible-scenes dataset
              ── kaggle kernels push ─────────────────▶ bible-scene-generator (T4)
                                                          ├─ attaches bible-scenes
                                                          ├─ attaches <model>-cache output(s)
                                                          └─ writes /kaggle/working/<story>/*.png
images/<story>/ ◀── kaggle kernels output ────────────────┘
      ├─▶ voice.py     Kokoro TTS (CPU)        → images/<story>/audio/scene_XX.wav
      ├─▶ assemble.py  parallax moves + crossfades + subtitles + music → images/<story>/<story>.mp4
      └─▶ [next] upload
```

(`run_kaggle.py` is the image controller for both backends - the name is historical. The Kaggle
dataset/kernel slugs still say "bible"; they carry every channel's stories.)

Kaggle jobs are **batch jobs, not servers**: each push boots a fresh machine, runs,
saves outputs, shuts down. GPU quota (~30 h/week) is only spent while running.

## Layout

| Path | Runs on | Role |
|---|---|---|
| `channels/<name>.json` | — | Channel profile: narrator persona/tone, story rules, quote policy, image `style`/`negative`, voice, format, target duration, music mood. |
| `script.py` | laptop | Stage 0. Agnes, Gemini, Groq or Claude (`--provider`, schema-constrained JSON) drafts `scenes/<id>.json` from a brief, optional `--passage` (KJV via bible-api.com), `--source-file`, `--continue-from <prev episode>`. Validates (incl. word budget); retries with the errors. |
| `run_kaggle.py` | laptop | Image controller for both backends. Picks **approved**, valid stories; `agnes` (default) hands them to `agnes.py`; `kaggle` stages them + channel profiles, uploads, pushes the GPU job, polls, downloads. `default_backend()` = `IMAGE_BACKEND` or agnes. |
| `agnes.py` | laptop | The default image renderer (Agnes API, `agnes-image-2.5-flash`): same outputs as Kaggle (`scene_XX.png`, takes, `story.json`, `images/manifest.json`), retries, skips current scenes. |
| `ideas.py` | laptop | `--channel bible --n 20 [--type T]`: hidden-angle story ideas from the profile's `angle` block -> `ideas/<channel>.md` table (# \| title \| angle type \| hook line \| why people won't know it \| sources to check; first source = passage). Drops repeats of `stories/`, `scenes/` or existing rows (similar title / overlapping passage). |
| `story_engine.py` | laptop | Story engine behind `script.py init/research/beats/write`: hidden-angle storytelling (profile `angle`; `init --idea N` from `ideas/<channel>.md`); pass 1 starts from the research `hook`, beats carry `section` + open loops (checked: order, all closed); pass 2 = one scene per beat, long beats split into up to 3 (a new image every `seconds_per_scene`: bible short 6 s, long 20 s), `open_loops`, channel-wide character/place registry, repeated placeholders collapsed by `script.once_each()`; `stories/<series>/<ep>/research.md` (drafted by `script.py research` from `library.py`: model picks searches, every tradition/history line quotes its library passage word for word - checked by code, which also computes the cite; numbers in a note must be in its quote; then checked by the human) + `sources.json` (passage cache, bible-api.com - the library's KJV only if it's unreachable: Gutenberg's has typos, e.g. Judges 9:54 "A women"; `passage:` may hold several refs separated by `;`) + `library.json` (passages the research step saw) -> pass 1 `beats.json` -> pass 2 `scenes/<series>_<ep>.json` with tiered `segments`. LLM_PROVIDER (gemini), falling back to Agnes, then Groq. Validation + `checks.py` + an LLM source critic + the picture critic, retried with the errors. |
| `library.py` | laptop | The source library: public-domain texts listed in `library/sources.json` (KJV, KJV Apocrypha, Josephus x3, Jasher 1840, 1 Enoch Charles 1917, Ginzberg vols 1-4) + your fact cards `library/notes/*.md` (history tier), cut into citable units (verse / numbered section / paragraph under a heading), SQLite FTS5 index `library/library.db`. `build`, `list`, `search`, `show "<cite>"`. Its KJV checks verse refs (`verse_exists`, `canon_ref`) and is the offline backup for passages (`passage()`). `library/raw/` + `library.db` gitignored. |
| `checks.py` | laptop | Automatic checks for engine stories (rules from the profile's `engine` block). Block rendering (`run_kaggle.py`, both backends) and gate `--approve`. |
| `prompting.py` | laptop | Prompt builder from the profile's `visual` style bible: scene + era + people + style + positive "forbidden" text, numbered refs (max 4) and a reference instruction line -> `images/<story>/render_jobs.json`. Job list only; not yet read by a renderer. |
| `kaggle_sd/generate.py` | Kaggle GPU | Groups stories by image model (`flux2-klein` / `sdxl`), loads each once from its cache, renders every scene with its channel's style. |
| `kaggle_cache/cache_model.py` | Kaggle CPU | One-time job **per model**: downloads only the files that model needs (FLUX.2 klein ~16 GB, SDXL ~7 GB) and saves them as job output. `run_kaggle.py` pushes a copy with the `MODEL` line set as `<model>-cache`. |
| `clip_tokens.py` | laptop | Exact CLIP token counter (stdlib BPE + SDXL's merges.txt) for SDXL's 77-token window. |
| `pick.py` | laptop | Choose between takes of a scene (`takes/scene_XX_s<seed>.png`); records the seed in `scenes/`. |
| `takes.py` | laptop | N takes (default 3) of every/some scenes via `run_kaggle.py --takes` (default backend; `--backend kaggle`), one contact sheet (`takes/sheet.jpg`), choose by number (interactive or `--choose 4=2`); uses `pick.choose()`. |
| `refs.py` | laptop | Character portraits used as reference images: `make` (3 takes; Agnes at 3:4 by default, `--backend kaggle` = FLUX.2 klein), `pick`, `list`. Approved portraits in `refs/<channel>/<NAME>.png` + `.json` (description it was made from) - committed; takes in `refs/<channel>/takes/` (ignored). |
| `make_episode.py` | laptop | Approved story -> video: renders only missing/stale scenes (default backend; on Kaggle retries cancellations: `run_kaggle.py` exits 3), stops for human steps (draft, unpicked takes, missing portraits), then voice.py + assemble.py. |
| `voice.py` | laptop | Kokoro TTS (kokoro-onnx, CPU) per scene, voice from the profile, `pronounce` respellings applied for the voice only. Cached by text+voice+speed. Then listens back (faster-whisper base.en, CPU): word timings -> `audio/scene_XX.words.json` for captions, and lists words that sound different (compared by consonant skeleton). |
| `assemble.py` | laptop | Per scene a silent moving clip (`motion.py`), xfade crossfades, fade in/out, burned-in subtitles, narration + music (`music.py`), loudness-normalised mp4. |
| `motion.py` | laptop | Depth parallax (Depth Anything V2 Small, ONNX, CPU; cached per image) + eased camera moves, frames piped into ffmpeg. |
| `music.py` | laptop | Music: track pool/moods/rotation, layered mix settings, ducking. CLI: `list`, `preview` (audio-only, ~20 s), `set`. |
| `common.py` | laptop | Shared: `.env` loading, channel loading, story schema validation, story loading, scene timing constants, ffmpeg helpers. |
| `scenes/*.json` | — | Stories. Source of truth for narration. |
| `images/` | — | All outputs per story: images, `audio/`, final mp4. Gitignored. |
| `models/`, `music/` | — | Kokoro model (~350 MB, auto-downloaded); royalty-free music in `music/<channel>/`. Gitignored. |

**Docs are HTML:** `docs/*.html` + `docs/style.css` (open `docs/index.html`). Pages: index (overview &
setup), making-an-episode, images, motion, music, channels, troubleshooting, how-it-works. When
behaviour, commands, defaults or timings change, update the matching page in the same change -
edit the HTML directly, reuse the existing structure (`<h2 id=...>` sections, `.table-wrap`
tables), keep the sidebar list identical on every page, and check internal links still resolve.
`README.md` is only a short pointer to the docs.

Generated, never hand-edited or committed: `kaggle_sd/kernel-metadata.json`,
`kaggle_cache/kernel-metadata.json`, `.kaggle_upload/` (the staged dataset).

## Commands

```bash
source .venv/bin/activate
# keys come from .env (gitignored): GEMINI_API_KEY, GROQ_API_KEY; Claude uses ANTHROPIC_API_KEY or `ant auth login`
python script.py --channel bible --passage "Genesis 37:12-24" --brief "Joseph part 2: the pit"
python script.py --provider claude --channel bible --passage "Genesis 37:25-36" \
    --continue-from joseph_part2 --brief "Joseph part 3: sold to the Ishmeelites"
python script.py --channel horror --brief "a lighthouse keeper hears knocking from below"
#   → read scenes/<id>.json, fix it, set "status": "approved"
python run_kaggle.py [story ...]         # approved stories → images (Agnes; missing/stale scenes only)
python run_kaggle.py <story> --only 3,5 [--takes 3]   # redo some scenes (--scenes 3 5 = --only 3,5)
python run_kaggle.py <story> --backend kaggle         # fallback: the Kaggle GPU job (or IMAGE_BACKEND=kaggle in .env)
python run_kaggle.py --setup-model [flux2-klein|sdxl]   # Kaggle only, ONE TIME per model: cache it
python run_kaggle.py --download          # Kaggle only: re-download the last finished run
python pick.py <story> [scene seed]      # list takes / choose one
python takes.py <story> [--scenes 4 6] [--takes 3] [--no-render] [--choose 4=2]   # contact sheet, choose by number
python refs.py list|make|pick <story> [NAME seed] [--redo NAME]   # character portraits (references)
python make_episode.py <story>           # images (only what's needed) -> voice -> video  [--backend kaggle --retries 3 --wait 30]
python voice.py [story]                  # narration → images/<story>/audio/
python assemble.py [story]               # → images/<story>/<story>.mp4
python music.py list | preview <story> | set <story> [--track f.mp3 --volume-db -16 --start 10 --no-duck]
python library.py build                 # source library: download public-domain texts + index (once; again after editing library/notes/)
python library.py search "Melchisedec" | show "Josephus, Antiquities 1.10.2"
python ideas.py --channel bible --n 20   # hidden-angle ideas → ideas/bible.md
python script.py init hidden/man_of_god --channel bible --idea 2   # from a row: title, angle_type, hook, passage
python script.py init joseph/part3 --channel bible --passage "Genesis 37:25-36" --title "..." [--format long] [--continue-from joseph_part2]
python script.py research joseph/part3  # drafts research.md from the source library [--provider gemini --force] - READ it
#   → check/edit stories/joseph/part3/research.md (what people think / what the text says / history / tradition with sources / surprising detail / myths to avoid)
python script.py beats joseph/part3     # pass 1 → stories/joseph/part3/beats.json (read, edit)
python script.py write joseph/part3     # pass 2 → scenes/joseph_part3.json (DRAFT); [--redo-beats --no-critic --provider ...]
python checks.py joseph_part3 [--approve]   # automatic checks; --approve only if they pass (after YOU read it)
python prompting.py joseph_part3 [--print]  # style-bible prompts + refs → images/joseph_part3/render_jobs.json
python script.py --list-models [--provider claude]   # if a default model is retired
kaggle kernels status <user>/bible-scene-generator   # check a job manually
```

Logs for a failed run: kaggle.com → Your Work → Code → `bible-scene-generator`.

## Backends

Where images are rendered: `--backend agnes|kaggle` on `run_kaggle.py`, `make_episode.py`, `takes.py` and
`refs.py make` (default `agnes`, or `IMAGE_BACKEND=agnes|kaggle` in `.env`; `--download`/`--setup-model` are always
Kaggle). **Agnes is the renderer while its API is free; Kaggle is the fallback for when it becomes paid.**

- **kaggle** (fallback): the GPU job above. Free; same seed + prompt + style = same image. Weaker results than Agnes.
- **agnes** (`agnes.py`, the default): `POST https://apihub.agnes-ai.com/v1/images/generations`, `AGNES_API_KEY` from `.env`,
  model `agnes-image-2.5-flash` (`AGNES_MODEL`), `size` tier `1K` (`AGNES_SIZE`), `ratio` `9:16`/`16:9` from the
  format. `response_format` and reference `image` (data URIs) go **inside a literal `extra_body` object** - top
  level is an error (per agnes-ai.com/en/docs/agnes-image-25-flash). No seed or negative prompt: the scene seed is
  only recorded (it names takes for `pick.py`), so a re-render gives a different picture.
  Retries 408/429/5xx/network errors (backoff 10 s, 20 s; `Retry-After` honoured), 3 attempts per image, then
  exits 4 with a message suggesting `--backend kaggle --only <id>`. **Never fall back to Kaggle silently.**
  Skips scenes that are rendered and current (`common.scenes_to_render`); `--only 3,5` forces them. It writes
  `story.json` + manifest after every scene, so a failure keeps the finished ones.
  Portraits (`refs.py make`) use ratio `3:4` (864x1152 at 1K).
- `images/manifest.json` is cumulative across runs and backends: entries per story, per scene id, with `prompt`,
  `refs`, `model`, `backend`, `seconds`, `seed`, `takes` (agnes adds `size`, `ratio`). `download()` merges each
  Kaggle run into it instead of letting the job's last-run manifest replace it.
- `run_kaggle.py` only needs the kaggle CLI on Kaggle paths (`require_kaggle()`), so agnes works without it.

## Channel profiles

`channels/<name>.json` — everything that makes a channel *that* channel:

| Key | Used by | Meaning |
|---|---|---|
| `name`, `display_name` | all | id (= file name) and human name |
| `narrator.persona`, `narrator.tone` | script.py | who is telling the story and how |
| `story_rules` | script.py | content rules the draft must follow (faithfulness, rating, hooks, endings) |
| `max_quotes`, `quote_translations` | script.py, validation | how many direct quotes a story may contain, from which public-domain texts |
| `passage_translation` | script.py | translation fetched for `--passage` (bible-api.com id, e.g. `kjv`) |
| `image_model` | generate.py, script.py, checks | `flux2-klein` (default for both channels) or `sdxl` |
| `style`, `negative` | generate.py | style appended to every prompt (and SDXL-only negative prompt) — **the channel's visual brand** |
| `image_guidance` | script.py | niche rules for the pictures (period accuracy, what stays unseen, ...) |
| `voice.engine/id/speed/lang` | voice.py | TTS voice (only `kokoro` for now) |
| `format` | generate.py, assemble.py | `short` (9:16) or `long` (16:9) |
| `target_duration_s` | script.py, voice.py | word budget for drafts; warning if narration runs long |
| `motion` | motion.py, assemble.py | `parallax`, `strength`, `zoom`, `transition` (xfade name), `transition_s`, `fade_in`, `fade_out` |
| `music_mood` | assemble.py (hint) | what to put in `music/<channel>/` |
| `music` | music.py, assemble.py | house mix: `pick` (rotate/first), `volume_db`, `fade_in`/`fade_out`, `duck`, `start`, `mood`, `track` |
| `pronounce` | voice.py | how names are said, voice only: IPA `"/əbˈɪməlɛk/"` (exact, spliced in as phonemes), a respelling, or the name itself (= checked). Unlisted non-dictionary names stop `voice.py` (exit 2; `--names-ok`). Story `pronounce` adds to it |
| `captions` | assemble.py | `{"words": 6, "highlight": false}`; `highlight` true = gold current word (or an ASS colour) |
| `angle` | ideas.py, story_engine.py | `promise`, `story_types` [{type, desc, examples, avoid?, rules?, formats?}] (bible: hidden_story, world_behind, real_question, tradition, perspective_flip), `avoid`. A type's `formats` {short/long: structure, sections, min_turns} replaces `engine.formats`' structure for that type (`story_engine.fmt_of`); its `rules` join the engine prompts, its `avoid` the ideas prompt. bible `real_question`: question -> assumption -> text -> guesses -> answer -> payoff; facts only (who/where/what happened), no sin/salvation/denomination/end-times questions |
| `engine` | story_engine.py, checks.py | story engine: `system_rule`, `rules` (replace `story_rules` for engine drafts), `tiers` {name: {means, needs: ref\|cite, attribution: [phrases]}}, `divine_names` + `speech_verbs` (drama may not put words in God's mouth), `min_avg_sentence_words` (choppiness check, bible 8), `critic_rules` (bible: the clarity check), `faceless` (names/placeholders whose face is never shown, `hidden_phrases`, `face_words`), `banned_terms` {kid, style_names}, `no_opening_patterns` (regex), `beat_jobs`, `formats` {short/long: seconds, words, seconds_per_scene, turn_every_s, structure, sections, min_turns}, |
| `visual` | prompting.py, story_engine.py | style bible: `style_text`, `people_text`, `forbidden_text` (positive wording), `era_text` {era: material culture}, `default_era`, `era_by_book` {book: era}, `default_refs` + `era_refs` {era: [paths]} (relative to `refs/<channel>/`), `max_refs`. Separate from `style`/`negative`, which the renderers still use |
| `references` | run_kaggle.py, make_episode.py | `true` = draw scenes with characters' approved portraits as FLUX.2 klein reference images (`refs.py`) |

Adding a niche = adding a profile. Code changes should never hard-code a niche.

## Story file format

```json
{
  "story": "joseph_part1",                 // id → file and folder name; unique
  "channel": "bible",                      // → channels/bible.json
  "title": "Joseph and His Brothers (Part 1)",
  "status": "draft",                       // "draft" | "approved" - only approved reach the GPU
  "source": { "passage": "Genesis 37", "translation": "KJV", "brief": "..." },
  "characters": { "JOSEPH": "a beardless 17-year-old ... robe of many colours" },
  "places": { "WELL": "a dry stone well ..." },  // optional
  "scenes": [
    { "id": 1, "refs": ["Genesis 37:3"],
      "narration": "One gift tore a family apart. ... “a coat of many colours.”",
      "quote": { "text": "a coat of many colours", "ref": "Genesis 37:3", "translation": "KJV" },
      "image_prompt": "{JOSEPH} holding up a beautiful new coat ...", "seed": 555 }
  ]
}
```

- `{NAME}` placeholders are replaced with the exact `characters` text. **This is how
  character consistency works**, so never inline a character description in a prompt.
  When a character's look changes mid-story, add a second entry (e.g. `JOSEPH_STRIPPED`).
- Optional `places` works the same way for recurring locations (`{FURNACE}`); places don't count
  toward the per-image character limit. Each image is drawn from its prompt alone, so a visible
  listed character must always be its placeholder (never "the king"), and descriptions must be exact
  (age, colours), not vague. Names written without braces are a validation error.
- `seed` is optional; default is `1234 + id`. Same seed + prompt + style = same image.
- `takes` (1-6) renders the scene N times (seeds `seed + 1000*k`); `pick.py` chooses. `script.py` sets
  `takes: 3` on shots the drafter flags `difficult` (rules in `common.HARD_SHOTS`: people inside
  fire/water, counts over two, shots through openings, precise hands). A partial run (`--scenes`)
  only replaces those scenes; `download()` keeps the others' entries in `images/<story>/story.json`.
- `quote` is optional and only for words quoted directly from the source (see Content rules).
- **Story-engine fields** (all optional, so v1 stories stay valid): `series`, `passage`, `era`, `research`
  (the `stories/<series>/<ep>` folder), `sources_used` [{tier, cite}], `angle_type`, `hook`, `open_loops`
  [{question, opened_scene, answered_scene (0 = next episode, long only)}]; per scene `segments` [{text, tier, ref?, cite?}]
  (narration must equal the segment texts joined, so edit both), `beat`, `era`, `image_refs` [paths]. A character
  may be `{"desc": "...", "refs": ["JOSEPH.png"]}` instead of a string - use `common.char_desc()`/`char_texts()`,
  never `story["characters"][n]` as a string. Deliberate differences from the original plan: scene `refs` stays the
  *verse* list (v1), image references are `image_refs`; `seed` is left out (not `null`) for the default; the story
  is `scenes/<id>.json`, not a copy in `stories/`.
- `previous` (set by `--continue-from`) names the prior episode. Recurring characters keep the
  prior episode's exact description - that's what makes a series look like one series.
  All of the prior episode's characters and places are carried forward, even ones this episode
  doesn't show, so a character who sits out one part keeps their look in the next. Use
  `--continue-from` for every episode after the first.
- Scenes are drafted as a structured `shot` (pose, subject, action, setting, camera, lighting, avoid) and
  composed into `image_prompt` in priority order, pose first; on SDXL `avoid` becomes the scene's `negative`.
  Character descriptions start with exact age and sex; body states (fallen, asleep, dead) get their own
  entry (`GOLIATH_FALLEN`). Names written as plain words ("David") are an image error.
- After a draft passes validation, `script.py` runs a critic pass (same model, `CRITIC_SYSTEM`): each
  prompt vs its narration + source, only real contradictions (roles reversed, wrong body state, wrong look).
  Its problems go back as retry errors; leftovers are printed, the draft still saved. `--no-critic` skips it.
- A scene may pin its camera move: `"move": "zoom_in" | "zoom_out" | "pan_left" | "pan_right"`
  (default: that cycle, so neighbours never match).
- Optional per-story overrides of the profile: `image_model`, `motion`, `references`, `captions`, `pronounce`, `style`, `negative`, `format`, `voice`, `speed`,
  `music` (same keys as the profile's `music`; `"track": "none"` = silent). Precedence:
  defaults < channel `music` < story `music` < `assemble.py` flags.
- `common.validate_story()` is the schema. `script.py` and `run_kaggle.py` both enforce it.
- `voice.py`/`assemble.py` read narration from `scenes/` (not the copy in `images/`), so
  narration edits don't need a GPU re-run. They warn if image prompts changed since render.

## The draft → approved gate

1. `script.py` always writes `"status": "draft"` and refuses to overwrite an `approved`
   story unless `--force`.
2. A human reads the draft **against the source**, edits it, and sets `"status": "approved"`.
3. `run_kaggle.py` uploads only approved, valid stories; drafts are listed as skipped.
   No approved stories → nothing is sent to Kaggle.
4. `voice.py`/`assemble.py` work on drafts too (for previewing) but print a DRAFT note.

Never flip a story to `approved` on the user's behalf.

## Rules for working in this repo

**Content**
- Narration is **storytelling**, not verse-by-verse reading, and **clear before fast**: a first-time listener must
  follow it (people introduced, reasons given, no fragment chains). Bible shorts are 2-3 min (300-400 words) since 2026-12-01.
  Retellings must be **faithful
  to the source**: no invented events, dialogue, motives, names, numbers or doctrine.
- **Direct quotes** must come from **public-domain translations/texts only** (Bible: KJV,
  ASV or World English Bible — never NIV/ESV/NLT) and must be **marked as quotes**: inside
  quotation marks in the narration *and* recorded in the scene's `quote` field.
  With `--passage`, quotes are checked word for word against the fetched text. Any words in
  quotation marks in narration must be the recorded quote - a paraphrase in quotes is an error.
- Per-channel rules (quote limits, rating, tone) live in the profile's `story_rules`.
- **Story engine tiers** (bible): `scripture` (the passage; needs `ref`), `history` (research notes; needs `cite`),
  `tradition` (outside the Bible, e.g. Book of Jasher; needs `cite` AND an attribution said aloud: "According to..."),
  `drama` (storyteller's colour: setting, senses, tension - never a new event, number, name or dialogue, never words
  for God). Nothing may contradict scripture. History/tradition only from the human's research file.
- **Source library** (`library/`): public-domain texts only (anything in it may be quoted aloud on a monetized
  channel) - no modern commentaries, Sefaria's CC-BY-NC Talmud, Britannica pages etc. Modern history goes in as the
  user's own fact cards in `library/notes/`. The research step never lets the model type a citation: it is computed
  from where the checked quote sits. A real quote doesn't make a note right - the human still checks each line. The faithfulness
  rules above still hold for every `scripture` segment.
- Narrator voice only. No AI avatar posing as a pastor or giving spiritual counsel
  (YouTube won't monetize AI personas on sensitive topics).
- No copyrighted characters or film/TV likenesses in prompts; no real people or real
  crimes presented as true in fiction channels.

**Look and feel**
- A profile's `style` and `negative` are that channel's brand. Don't change them
  casually: it breaks visual consistency across episodes. Ask first.
- bible `style` = the user's own "high-detail 2D animated feature film concept art" text (chosen 2026-12-01,
  after rejecting a fresco cartoon and an ink caricature). Episodes before moses_part03 used the old storybook style.

**Image models**
- **FLUX.2 klein 4B** (`flux2-klein`, default): 4 distilled steps, `guidance_scale=1.0`, bf16 +
  `enable_model_cpu_offload()` (transformer 7.8 GB + Qwen3 text encoder 8 GB don't fit one T4 together).
  512-token prompts, natural language. **No negative prompt** - write avoidances positively.
  Up to 2 named characters per image. Supports reference images (`image=`) - not used yet.
- **SDXL** (`sdxl`): fp16, 30 steps, VAE slicing on (`pipe.vae.enable_slicing()`; the pipeline-level
  `enable_vae_slicing()` was removed from diffusers). **77-token CLIP window**: everything past it is
  silently dropped (the style goes last, so it's what gets lost). `script.py` budgets prompts exactly
  with `clip_tokens.py`; 1 named character per image; character descriptions ≤ 20 tokens.
- `common.image_problems()` holds the per-model rules (`MODEL_RULES`); `script.py` treats them as
  errors (retry), `run_kaggle.py` as warnings.

**Kaggle / GPU** (fallback backend - keep it working, no new features)
- Target hardware is a **T4 (16 GB, no native bf16)**. Test anything bigger than FLUX.2 klein 4B for
  memory first.
- Load each model **once** per job and batch all its stories through it (`generate.py` groups by model).
- Never download weights inside `generate.py` in the normal path. Cache them via the
  `<model>-cache` job and attach with `kernel_sources` (only the models the approved stories need).
  `HF_HUB_OFFLINE=1` enforces this. Kaggle job output is capped at ~20 GB per notebook, so one
  cache notebook per model.
- Only files in `/kaggle/working/` come back to the laptop.
- `/kaggle/input` is fetched lazily; `generate.py` pre-reads the weights sequentially before
  loading (8 min → ~30 s). Don't remove that.
- Channel profiles are uploaded flattened as `channel__<name>.json` (dataset uploads don't
  keep sub-folders). `generate.py` checks every story's channel before loading the model.

**Models and licences** (channels are monetized)
- OK: SDXL 1.0, Z-Image Turbo (Apache 2.0), FLUX.2 klein 4B (Apache 2.0).
- Not OK: FLUX.1 dev, FLUX.2 dev, or anything else with a non-commercial licence.
- Swapping models should only touch `generate.py` + a matching cache job.

**Secrets**
- `~/.kaggle/kaggle.json`, `.env` (`GEMINI_API_KEY`, `GROQ_API_KEY`, `ANTHROPIC_API_KEY`) and the `ant` profile are
  credentials. Never copy them into the repo, print them, or commit them. `.env` is gitignored.

## Gotchas

- `ModuleNotFoundError: six` after `pip install kaggle`: run `pip install six`.
- GPU or internet errors on Kaggle: the account's phone number isn't verified.
- Dataset "not ready": Kaggle needs a minute after upload. `upload_scenes()` waits for it.
- Black images: fp16 VAE overflow. That's why we use `madebyollin/sdxl-vae-fp16-fix`.
- Faces drift / characters blend: SDXL merges people in one image (FLUX.2 copes with two). Prefer
  one character per image; tighten `characters` before reaching for reference images or LoRAs.
- SDXL log line `truncated because CLIP can only handle sequences up to 77 tokens`: the prompt
  overflowed - the style was lost. `common.image_problems()` catches this before rendering.
- Gemini 404: the default model was retired. `python script.py --list-models`, then
  `--model <name>` or `GEMINI_MODEL=<name>` in `.env`. 429/503 = free tier busy; `script.py`
  retries for ~2 min; the engine then falls back to Agnes, then Groq. The 3.8-flash default was overloaded for days
  (Dec 2026), so the default is `gemini-3.5-flash`.
- Music: tracks are loudness-levelled before `volume_db`, so never "fix" a quiet track by
  editing the file. Keep `music/` gitignored; only royalty-free tracks (channels are monetized).
- Groq: stdlib HTTP to its OpenAI-compatible API, default `openai/gpt-oss-120b` (`GROQ_MODEL`).
  JSON schema output (non-strict: `quote` is optional); falls back to JSON mode if the model lacks it.
  Free tier ~8000 tokens/minute and one draft uses ~8000 (~4000 of them reasoning), so a retry or the
  critic right after gets 413 "tokens per minute": `call_groq` waits 60 s and retries. The critic runs
  with `reasoning_effort: low`. Groq drafts break image rules most (plain names, swapped roles).
- faster-whisper's own audio decoder breaks on some PyAV versions (`metadata_errors`); `voice.py`
  decodes with ffmpeg to 16 kHz floats instead. Whisper spells rare names by sound ("Shifra"), so the
  pronunciation check compares consonant skeletons (`voice.sound_key`), not spellings.
- Reference images: the portrait's face is what the model copies. A vague age ("a shepherd youth")
  gave a bearded David in every portrait; "a sixteen-year-old boy, beardless, ..." fixed it. Portraits
  render at 896x1152 (face larger than at 768x1344).
- T4 + bf16 has no memory-efficient attention: PyTorch builds the whole attention matrix. With two
  reference images that OOMed (5.2 GB extra). `generate.py` slices attention by queries on GPUs with
  compute < 8 (exact; same result). Don't remove `_sliced_attention()`.
- Agnes text: OpenAI-style `POST /v1/chat/completions`, `response_format` json_schema at **top level** (unlike the image
  API's `extra_body`). Fast (~10 s/try), no token cap, so 5 tries; every retry (all providers but Groq) revises its previous answer
  (`script.AGNES_ATTEMPTS`; the story engine too, via `LLM.attempts()`/`LLM.retry_msg()`). Writes long: the retry
  error lists words per scene. Its engine drafts come out with too few beats/scenes for a short and invented
  settings - check them as closely as Groq's.
- Claude: default `claude-opus-5-5` (`CLAUDE_MODEL` to change), effort `high`, server-side
  refusal fallback on. Don't send `temperature` (rejected on current Claude models).

## Roadmap

- [x] Image generation on Kaggle with cached model
- [x] `voice.py`: Kokoro TTS per scene → `images/<story>/audio/scene_XX.wav`
- [x] `assemble.py`: depth-parallax camera moves, crossfades, fade in/out, music bed
- [x] Music tools: pools/moods/rotation, levelling, ducking, fades, `music.py preview`/`set`
- [x] Captions: burned-in subtitles timed from Whisper word timings (optional current-word highlight)
- [x] Pronunciation check (listen-back) + per-channel `pronounce` respellings
- [x] `make_episode.py` (one command, Kaggle retries) and `takes.py` (contact sheet, choose by number)
- [x] Channel profiles; `script.py` drafts stories (Gemini or Claude); draft → approved gate
- [x] Series continuity: `--continue-from` reuses characters across episodes
- [x] Agnes API image backend: the default since 2026-11-30 (images, takes, portraits); Kaggle kept as the fallback
- [x] Story engine: research file, beat sheet, tiered segments, `checks.py`, style-bible `prompting.py`
- [ ] Renderers read `render_jobs.json` (style bible + 4 refs) - test T4 memory with 4 reference images first
- [-] Agnes text-to-video clips per scene (`agnes-video-2.5-flash`): built 2026-11-30, REMOVED 2026-12-01 - the user
  preferred stills + parallax in their own style; ~5 min queue per clip, 4-12 s, image inputs need public URLs.
- [ ] Upload via YouTube Data API (private by default, human approves publish)
- [x] Image model switch: FLUX.2 klein 4B (per-channel `image_model`, per-model caches); SDXL kept
- [x] Image-focused drafting: structured shots, per-model budgets/rules, channel `image_guidance`
- [x] Character reference images with FLUX.2 klein (`image=`): `refs.py` portraits, `"references": true`
- [-] AI video clips per scene (Wan2.2 TI2V-5B): built and run, then DROPPED (2026-11-27) - 10 min of GPU per
  clip even on T4 x2 (six clips 33.5 min, peak 13.9/15 GB), motion too subtle to beat depth parallax.
  Kept in git history at `c69ce33` (see docs/motion.html). Don't re-propose without a new model or GPU.
- [ ] Try Z-Image Turbo (needs fp32→fp16 conversion: 33 GB repo exceeds the 20 GB cache limit)
- [ ] Narration in Nigerian Pidgin / Yoruba / Igbo

**The human review step is not optional.** Every script gets read before it renders
and every video gets watched before it goes public. Accuracy is the channel's moat.

## Style for code changes

- Python 3.12, standard library first, few dependencies.
- Laptop scripts shell out to the `kaggle` CLI rather than the Python API.
- Print progress plainly; the user watches the terminal.
- Keep each stage a separate script that reads and writes files in `images/<story>/`,
  so any stage can be rerun alone.
- Nothing niche-specific in code: it belongs in a channel profile.
