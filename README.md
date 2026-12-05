# Story video pipeline

Brief in, narrated YouTube Short (2-3 min) out: an LLM (Gemini `gemini-3.5-flash` by default, free tier;
Agnes or Groq, free; Claude, paid) drafts the story, you approve it, the Agnes image API paints the images (free for now; Kaggle's free GPU is the fallback),
and your laptop adds narration,
parallax camera moves, crossfades, subtitles and music. Niche-agnostic: each channel is a profile
in `channels/`.

## First run after cloning

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt                 # plus ffmpeg: sudo apt install ffmpeg
cp .env.example .env                            # add AGNES_API_KEY and a GEMINI_API_KEY (or GROQ_API_KEY)
cp channels/example.json channels/mychannel.json   # then edit name, narrator, style, voice, angle...
python library.py build                         # the public-domain source library (once, ~a few minutes)
python script.py --channel mychannel --passage "Daniel 3:13-28" --brief "the fiery furnace"
```

Your own content - `channels/*.json` (except the example), `scenes/`, `stories/`, `ideas/`, `examples/`,
`refs/`, `library/notes/` - is gitignored: it stays on your machine. Music goes in `music/<channel>/`
(royalty-free tracks only).

## Day to day

```bash
python script.py --channel mychannel --passage "Daniel 3:13-28" --brief "the fiery furnace"   # 0. draft
#   read scenes/<id>.json, fix it, set "status": "approved"                                #    you review
python run_kaggle.py                                                                       # 1. images
python voice.py                                                                            # 2. narration
python assemble.py                                                                         # 3. video
```

## Backends

Images can be rendered in two places; everything after (voice, video) is the same.

| `--backend` | Where | Cost | Notes |
|---|---|---|---|
| `agnes` (default) | Agnes image API, `agnes-image-2.5-flash` | free | `AGNES_API_KEY` in `.env`; no seeds (re-renders differ) |
| `kaggle` | Kaggle's free T4 GPU, FLUX.2 klein / SDXL | free (~30 GPU h/week) | batch job; seeds reproduce images |

```bash
python run_kaggle.py david_goliath                 # Agnes: missing / out-of-date scenes only
python run_kaggle.py david_goliath --only 3,5      # re-render these
python make_episode.py david_goliath               # images -> voice -> video
python run_kaggle.py david_goliath --backend kaggle   # Kaggle instead (or IMAGE_BACKEND=kaggle in .env)
```

Agnes retries 429/5xx with backoff; after 3 failures on a scene it stops and suggests
`--backend kaggle` (it never switches by itself). See `agnes.py`.

For gripping, honestly-sourced scripts (research file -> beat sheet -> script with every sentence labelled
scripture / history / tradition / drama, checked by `checks.py`), use the story engine:
`python script.py init joseph/part1 --channel mychannel --passage "Genesis 37:1-11"`, then `beats` and `write`
(see docs/making-an-episode.html#story-engine). Long beats are split into 2-3 scenes so a new image appears
about every `seconds_per_scene` (bible: 6 s in a short, 20 s in a long video).

**Documentation: open [`docs/index.html`](docs/index.html) in a browser.** It covers setup, a full
worked episode, images, motion, music, channel profiles, troubleshooting and how it all works.

