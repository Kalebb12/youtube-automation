"""
Runs ON YOUR LAPTOP. One command from an approved story to a finished video:

    images (Agnes; Kaggle as fallback) -> narration + pronunciation check -> video

    python make_episode.py david_goliath
    python make_episode.py moses_part02 --backend kaggle          # images from the Kaggle GPU instead of Agnes
    python make_episode.py moses_part02 --backend kaggle --retries 4 --wait 45     # patient with Kaggle

Each stage is the normal script (make_images.py, voice.py, assemble.py), so anything can still be
rerun alone. What it adds:
  - only renders what's needed: no images -> the whole story; some missing or out of date (prompt or
    seed changed) -> just those scenes (--scenes); all current -> skipped;
  - on Kaggle, if it cancels or drops the job from its queue, waits --wait minutes and tries again
    (--retries times) instead of giving up;
  - stops for the human steps instead of guessing: a draft story, scenes rendered with takes that
    still need choosing (pick.py), character portraits missing when references are on (refs.py).
Watching the finished video before it goes anywhere is still yours.
"""
import argparse, glob, json, os, subprocess, sys, time
from common import IMAGES_DIR, SCENES_DIR, load_channel, ref_problems, scenes_to_render, uses_references
from make_images import EXIT_CANCELLED

HERE = os.path.dirname(os.path.abspath(__file__))


def run(*args):
    print(f"\n$ python {' '.join(args)}", flush=True)
    return subprocess.run([sys.executable, *args], cwd=HERE).returncode


def unpicked(story):
    """Scenes rendered with several takes whose choice hasn't been made (pick.py records a seed)."""
    d = os.path.join(IMAGES_DIR, story["story"], "takes")
    return [s["id"] for s in story["scenes"]
            if int(s.get("takes", 1)) > 1 and "seed" not in s
            and glob.glob(os.path.join(d, f"scene_{s['id']:02d}_s*.png"))]


def render(sid, scenes, retries, wait, takes=1, backend=None):
    """make_images.py for a story (some scenes / several takes). backend None = the default (IMAGE_BACKEND,
    else agnes). Agnes retries inside agnes.py and never falls back to Kaggle by itself; Kaggle
    cancellations are retried here."""
    if backend is None:
        from make_images import default_backend
        backend = default_backend()
    args = ["make_images.py", sid] + (["--scenes", *map(str, scenes)] if scenes else []) \
        + (["--takes", str(takes)] if takes > 1 else []) + ["--backend", backend]
    for attempt in range(1, retries + 2):
        code = run(*args)
        if code == 0:
            return
        if code != EXIT_CANCELLED or attempt > retries:
            sys.exit(f"Image step failed (exit {code}) - see above. Fix it, then run make_episode.py again.")
        print(f"\nKaggle cancelled the job (attempt {attempt}/{retries + 1}). Trying again in {wait} min "
              f"(Ctrl+C is safe; rerun make_episode.py later).", flush=True)
        time.sleep(wait * 60)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("story")
    ap.add_argument("--retries", type=int, default=3, help="times to retry when Kaggle cancels (default 3)")
    ap.add_argument("--wait", type=int, default=30, help="minutes between retries (default 30)")
    ap.add_argument("--no-music", action="store_true")
    ap.add_argument("--backend", choices=("kaggle", "agnes"),
                    help="where images are rendered: agnes (API, default) or kaggle (GPU job); "
                         "default from IMAGE_BACKEND in .env, else agnes")
    a = ap.parse_args()
    if a.backend is None:
        from make_images import default_backend
        a.backend = default_backend()

    path = os.path.join(SCENES_DIR, f"{a.story}.json")
    if not os.path.exists(path):
        sys.exit(f"No such story: scenes/{a.story}.json")
    story = json.load(open(path))
    channel = load_channel(story["channel"])
    if story.get("status") != "approved":
        sys.exit(f"{a.story} is still a draft. Read it against the source, then set \"status\": \"approved\".")

    print(f"=== {a.story}: {story['title']} ===")
    if uses_references(story, channel):
        missing, stale = ref_problems(story, channel)
        if missing:
            sys.exit(f"References are on but {', '.join(missing)} have no portrait yet.\n"
                     f"  python refs.py make {a.story}    then pick one per character, then run this again.")
        if stale:
            print(f"  WARNING: portraits of {', '.join(stale)} predate their current description "
                  f"(python refs.py make {a.story} --redo {' '.join(stale)})")

    todo = scenes_to_render(story)
    if todo is None:
        print(f"\n[1/3] Images: rendering the whole story on {a.backend.capitalize()}")
        render(a.story, None, a.retries, a.wait, backend=a.backend)
    elif todo:
        print(f"\n[1/3] Images: scenes {todo} are missing or out of date - rendering just those ({a.backend})")
        render(a.story, todo, a.retries, a.wait, backend=a.backend)
    else:
        print("\n[1/3] Images: all current - skipped")
    story = json.load(open(path))          # pick.py / downloads may have changed it
    wait_for = unpicked(story)
    if wait_for:
        sys.exit(f"\nScenes {wait_for} were rendered with several takes - choose one each, then run this again:\n"
                 + "\n".join(f"  python pick.py {a.story} {i}" for i in wait_for))

    print("\n[2/3] Narration + word timings + pronunciation check")
    if run("voice.py", a.story) != 0:
        sys.exit("Narration step failed - see above.")

    print("\n[3/3] Video")
    if run("assemble.py", a.story, *(["--no-music"] if a.no_music else [])) != 0:
        sys.exit("Video step failed - see above.")
    print(f"\nDone: images/{a.story}/{a.story}.mp4 - watch all of it before it goes anywhere "
          f"(and listen for any names voice.py listed above).")


if __name__ == "__main__":
    main()
