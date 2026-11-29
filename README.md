# Story video pipeline

Brief in, narrated YouTube Short out: an LLM (Gemini free tier or Claude) drafts the story, you
approve it, Kaggle's free GPU paints the images (FLUX.2 klein), and your laptop adds narration,
parallax camera moves, crossfades, subtitles and music. Niche-agnostic: each channel is a profile
in `channels/`.

```bash
python script.py --channel bible --passage "Daniel 3:13-28" --brief "the fiery furnace"   # 0. draft
#   read scenes/<id>.json, fix it, set "status": "approved"                                #    you review
python run_kaggle.py                                                                       # 1. images
python voice.py                                                                            # 2. narration
python assemble.py                                                                         # 3. video
```

## Backends

Images can be rendered in two places; everything after (voice, video) is the same.

| `--backend` | Where | Cost | Notes |
|---|---|---|---|
| `kaggle` (default) | Kaggle's free T4 GPU, FLUX.2 klein / SDXL | free (~30 GPU h/week) | batch job; seeds reproduce images |
| `agnes` | Agnes image API, `agnes-image-2.5-flash` | billed per image | `AGNES_API_KEY` in `.env`; no seeds (re-renders differ) |

```bash
python run_kaggle.py david_goliath --backend agnes            # missing / out-of-date scenes only
python run_kaggle.py david_goliath --backend agnes --only 3,5 # re-render these
python make_episode.py david_goliath --backend agnes
```

Agnes retries 429/5xx with backoff; after 3 failures on a scene it stops and suggests
`--backend kaggle` (it never switches by itself). See `agnes.py`.

**Documentation: open [`docs/index.html`](docs/index.html) in a browser.** It covers setup, a full
worked episode, images, motion, music, channel profiles, troubleshooting and how it all works.

Instructions for Claude Code working in this repo live in [`CLAUDE.md`](CLAUDE.md).
