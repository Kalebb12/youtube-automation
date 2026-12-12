# Story video pipeline

Brief in, narrated YouTube Short (2-3 min) out. An LLM drafts the story: Gemini `gemini-3.5-flash` by default
(free tier), Agnes or Groq (free), Claude (paid), or any chat LLM by copy and paste (no API key). You read and
approve it. The Agnes image API paints the images (free for now; Kaggle's free GPU is the fallback), and your
laptop adds narration, parallax camera moves, crossfades, captions, title / name / verse overlays, a colour grade
and music, plus scene atmospheres (storm, underwater, heat...) with sound effects. Niche-agnostic: each channel is a profile in `channels/`.

Everything can be driven from a local web page (`python web.py`) or from the command line; both run the same
scripts with the same checks.

## First run after cloning

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt                 # plus ffmpeg: sudo apt install ffmpeg
cp .env.example .env                            # add AGNES_API_KEY and a GEMINI_API_KEY (or GROQ_API_KEY)
cp channels/example.json channels/mychannel.json   # then edit name, narrator, style, voice, angle...
python library.py build                         # the public-domain source library (once, ~a few minutes)
python web.py                                   # the control panel: http://127.0.0.1:8765
```

Your own content - `channels/*.json` (except the example), `scenes/`, `stories/`, `ideas/`, `examples/`,
`refs/`, `library/notes/`, `prompts/` - is gitignored: it stays on your machine, so **back it up yourself**
(a lost `channels/<name>.json` can't be restored from git). Music goes in `music/<channel>/` (royalty-free
tracks only).

## Starting a faceless channel

The repo ships no channel of its own: everything that makes a channel yours lives in one gitignored profile, so
pulling new code never touches it.

1. **YouTube:** make a Brand Account channel (so it can have managers later) and give it a name, picture and banner.
   No face or real voice is needed: the narrator is a Kokoro TTS voice and every picture is generated.
2. **Profile:** `cp channels/example.json channels/<name>.json`, then set `name` (same as the file), `display_name`
   (the channel name viewers see), `narrator`, `voice` (`python voice.py --voices` lists them), the `visual` style,
   `captions.colors`, `playlists`, `angle` and the story rules. See [`docs/channels.html`](docs/channels.html).
3. **End card:** set `end_card` in the profile (`{"short": "endcards/<name>_short.mp4", "tagline": "..."}`) and run
   `python endcard.py --channel <name>`. Every short then ends with a 3 s subscribe card in your colours (title =
   `display_name`); a story skips it with `"end_card": false`. Leave `end_card` out for no card.
   **Fonts:** nothing to install. Captions and the end card use the profile's `captions.font` (any installed family,
   e.g. `"Georgia"` on a Mac); a missing font falls back to a system serif.
4. **Music:** royalty-free tracks in `music/<name>/` (see `docs/music.html`). **Names:** words the voice gets wrong go
   in the profile's `pronounce` map (IPA in slashes).
5. **Each episode:** draft or write the story, read it against the source, `python checks.py <story> --approve`,
   `python make_episode.py <story>`, watch all of it, then upload. Keep shorts under 3:00 *including* the end card
   (assemble.py warns).

## Day to day

### In the browser

```bash
python web.py            # http://127.0.0.1:8765 - restart it after pulling new code
```

Stories (filter, progress, thumbnails), each story (edit narration, prompts and characters; click a take to use it;
re-render a scene; approve; voice, assemble or make the whole episode; watch the mp4), new stories (copy-paste chat,
API draft or the story engine), portraits, ideas, the source library, channel profiles and live job progress.
Stories, images, takes and videos can be deleted with a button; they go to `.trash/` for 7 days first.
It listens on 127.0.0.1 only and has no login. See [`docs/web.html`](docs/web.html).

### On the command line

```bash
python script.py --channel mychannel --passage "Daniel 3:13-28" --brief "the fiery furnace"   # 0. draft (API)
#   or, with any chat LLM and no key:
#   python chat_draft.py prompt --channel mychannel --passage "Daniel 3:13-28" --brief "the fiery furnace"
#   python chat_draft.py import <name> answer.json
#   read scenes/<id>.json against the source, fix it, set "status": "approved"            #    you review
python refs.py make <id>     # optional: one portrait per character, then refs.py pick <id> NAME <seed>
python make_episode.py <id>  # 1-3 in one go: images -> narration -> video
#   or step by step:  python make_images.py <id>   python voice.py <id>   python assemble.py <id>
```

The video lands in `images/<id>/<id>.mp4`. Clips and encoded parts are cached in `images/<id>/.work/`, so assembling
again only redoes what changed and long videos don't need more memory than shorts (`--fresh` rebuilds everything).

## The story engine

For gripping, honestly sourced scripts: research file -> beat sheet -> script, with every sentence labelled
scripture / history / tradition / drama and checked by `checks.py`.

```bash
python ideas.py --channel mychannel --n 20                 # ideas with a hidden angle -> ideas/mychannel.md
python script.py init hidden/jabez --channel mychannel --idea 2   # or --passage "..." --title "..."
python script.py research hidden/jabez     # drafts stories/hidden/jabez/research.md from the library - READ it
python script.py beats hidden/jabez        # the beat sheet -> beats.json
python script.py write hidden/jabez        # the script -> scenes/hidden_jabez.json
python checks.py hidden_jabez --approve    # you've read it: approves only if every check passes
```

Each story type has its own shape (a hidden story: cold open -> rewind -> stakes -> turn -> payoff; a myth:
the myth -> what the text actually says -> what that changes; a question: the question -> assumptions -> the text
-> what ancient writers guessed -> the answer). Long beats are split so a new image appears about every
`seconds_per_scene` (bible: 2.5 s in a short, 8 s in a long video). Stories can join a channel playlist
(`python playlists.py`), which sets their closing line. See
[`docs/making-an-episode.html#story-engine`](docs/making-an-episode.html#story-engine).

## Backends

Images can be rendered in two places; everything after (voice, video) is the same.

| `--backend` | Where | Cost | Notes |
|---|---|---|---|
| `agnes` (default) | Agnes image API, `agnes-image-2.5-flash` | free | `AGNES_API_KEY` in `.env`; no seeds (re-renders differ) |
| `kaggle` | Kaggle's free T4 GPU, FLUX.2 klein / SDXL | free (~30 GPU h/week) | batch job; seeds reproduce images |

```bash
python make_images.py david_goliath                 # Agnes: missing / out-of-date scenes only
python make_images.py david_goliath --only 3,5      # re-render these
python make_images.py david_goliath --only 4 --takes 3   # 3 takes of scene 4, then: python pick.py david_goliath 4 <seed>
python make_images.py david_goliath --backend kaggle   # Kaggle instead (or IMAGE_BACKEND=kaggle in .env)
```

Agnes retries 429/5xx with backoff; after 3 failures on a scene it stops and suggests
`--backend kaggle` (it never switches by itself). See `agnes.py`.

Drafting providers: `--provider gemini | agnes | groq | claude` on `script.py`, or `LLM_PROVIDER` in `.env`.
When Gemini's free daily quota runs out, the error says so; switch provider or use `chat_draft.py`.

## Documentation

**Open [`docs/index.html`](docs/index.html) in a browser.** It covers setup, a full worked episode, the web
interface, images, motion, music, channel profiles, troubleshooting and how it all works.

Licensed under Apache 2.0 (see `LICENSE`).
