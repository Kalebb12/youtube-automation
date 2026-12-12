"""
Runs ON YOUR LAPTOP. Character portraits for FLUX.2 klein reference images: one approved portrait
per character keeps faces and clothes the same in every scene and every episode of a series.

    python refs.py list <story>                   # each character: portrait ok / missing / stale
    python refs.py make <story>                   # 3 portrait takes per character still missing (Agnes)
    python refs.py make <story> --backend kaggle  # ... on the Kaggle GPU (FLUX.2 klein) instead
    python refs.py make <story> --redo DAVID      # remake these too (e.g. after changing a description)
    python refs.py pick <story> DAVID 41234       # approve a take -> refs/<channel>/DAVID.png

Portraits live in refs/<channel>/<NAME>.png (+ .json with the description they were made from) and are
committed, so later episodes reuse them. Takes are in refs/<channel>/takes/ (not committed).
Variants that only change a body state or clothing (GOLIATH_FALLEN, JOSEPH_STRIPPED) use the base
character's portrait; others (MOSES_BABY, PHARAOH_DAUGHTER) get their own.

Turn references on per channel or story with "references": true; each scene is then drawn with its
characters' portraits as reference images (Agnes sends them with the request; Kaggle uploads them for
FLUX.2 klein).
"""
import argparse, glob, json, os, shutil, sys, zlib
from common import REFS_DIR, char_desc, image_model, load_channel, ref_base, ref_info, ref_path, ref_problems, SCENES_DIR
import make_images as rk

TAKES = 3


def load(sid):
    p = os.path.join(SCENES_DIR, f"{sid}.json")
    if not os.path.exists(p):
        sys.exit(f"No such story: scenes/{sid}.json")
    story = json.load(open(p))
    return story, load_channel(story["channel"])


def bases(story):
    chars = story.get("characters", {})
    return sorted({ref_base(n, chars) for n in chars})


def portrait_prompt(desc, channel):
    # Head to knees, not head to feet: in a full figure the face is tiny and the model guesses it
    # (a "beardless sixteen-year-old" came out bearded in all three full-figure takes).
    return (f"Character reference portrait: {desc.rstrip('. ')}. Three-quarter figure from the head down to "
            f"the knees, face large and clearly visible, standing upright and facing the viewer, arms relaxed, "
            f"calm neutral expression, alone on a plain light grey background, soft even light. "
            f"{channel['style'].rstrip('.')}.")


def cmd_list(sid):
    story, channel = load(sid)
    missing, stale = ref_problems(story, channel)
    print(f"{sid} [{channel['name']}] - references {'ON' if story.get('references', channel.get('references')) else 'off'}")
    for name in bases(story):
        state = "MISSING" if name in missing else "STALE (description changed)" if name in stale else "ok"
        takes = sorted(glob.glob(os.path.join(REFS_DIR, channel["name"], "takes", f"{name}_s*.png")))
        print(f"  {name:22} {state}" + (f"   takes: {', '.join(t.rsplit('_s', 1)[1][:-4] for t in takes)}"
                                        if takes and state != "ok" else ""))


def make_agnes(jobs, channel):
    """Portrait takes from the Agnes image API (3:4, so the face is drawn large)."""
    import agnes
    key = agnes.api_key()
    model, size = agnes.settings()
    takes_dir = os.path.join(REFS_DIR, channel["name"], "takes")
    for j in jobs:
        body = {"model": model, "prompt": j["prompt"], "size": size, "ratio": "3:4",
                "extra_body": {"response_format": "b64_json"}}
        for k in range(j["takes"]):
            seed = j["seed"] + k * 1000
            label = f"{j['name']} take {k + 1}/{j['takes']}"
            try:
                raw, secs = agnes.generate(key, body, label)
                wh = agnes.save_png(raw, os.path.join(takes_dir, f"{j['name']}_s{seed}.png"))
            except agnes.AgnesError as e:
                sys.exit(f"Agnes failed on portrait {label}: {e}\n"
                         f"  Takes made so far are kept in refs/{channel['name']}/takes/. Try again later, "
                         f"or: python refs.py make <story> --backend kaggle")
            print(f"  saved {label} ({wh[0]}x{wh[1]}, {secs:.0f}s)", flush=True)


def cmd_make(sid, redo, backend=None):
    story, channel = load(sid)
    if story.get("status") != "approved":
        sys.exit(f"{sid} is a draft - approve it first (portraits use its character descriptions)")
    backend = backend or rk.default_backend()
    model = image_model(story, channel)
    if backend == "kaggle" and model != "flux2-klein":
        sys.exit(f"{sid} uses {model}; reference images need flux2-klein")
    missing, stale = ref_problems(story, channel)
    unknown = set(redo) - set(bases(story))
    if unknown:
        sys.exit(f"Not characters of {sid} (or variants that share a portrait): {', '.join(sorted(unknown))}")
    names = sorted(set(missing) | set(redo))
    if stale and not set(stale) <= set(names):
        print(f"  NOTE: {', '.join(sorted(set(stale) - set(names)))} changed description since the portrait - "
              f"add --redo to remake")
    if not names:
        print("Every character has a portrait - nothing to make. (--redo NAME to remake one.)")
        return
    chars = story["characters"]
    jobs = [{"channel": channel["name"], "name": n, "prompt": portrait_prompt(char_desc(chars[n]), channel),
             "seed": 10000 + zlib.crc32(n.encode()) % 80000, "takes": TAKES} for n in names]
    print(f"Portraits to make: {', '.join(names)} ({TAKES} takes each, {backend})")
    if backend == "agnes":
        make_agnes(jobs, channel)
        return done_message(sid, channel, jobs)
    rk.require_kaggle()
    shutil.rmtree(rk.UPLOAD_DIR, ignore_errors=True)
    os.makedirs(rk.UPLOAD_DIR)
    for p in glob.glob(os.path.join(rk.CHANNELS_DIR, "*.json")):
        shutil.copy(p, os.path.join(rk.UPLOAD_DIR, "channel__" + os.path.basename(p)))
    json.dump({"refs": jobs, "model": model}, open(os.path.join(rk.UPLOAD_DIR, "render_job.json"), "w"), indent=2)
    user = rk.username()
    rk.write_metadata(user, [model])
    rk.require_cache(user, [model])
    rk.upload_scenes(user)
    rk.sh(rk.KAGGLE, "kernels", "push", "-p", rk.KERNEL_DIR)
    print("Portrait job started.")
    rk.time.sleep(20)
    rk.wait_for_kernel(f"{user}/{rk.KERNEL_SLUG}")
    rk.download(user)
    got = 0
    takes_dir = os.path.join(REFS_DIR, channel["name"], "takes")
    os.makedirs(takes_dir, exist_ok=True)
    for f in glob.glob(os.path.join(rk.IMAGES_DIR, "refs", channel["name"], "*.png")):
        shutil.move(f, os.path.join(takes_dir, os.path.basename(f)))
        got += 1
    shutil.rmtree(os.path.join(rk.IMAGES_DIR, "refs"), ignore_errors=True)
    print(f"\n{got} portrait takes from Kaggle.")
    done_message(sid, channel, jobs)


def done_message(sid, channel, jobs):
    print(f"\nPortrait takes are in refs/{channel['name']}/takes/. Look at them, then approve one per character:")
    for j in jobs:
        seeds = [str(j["seed"] + k * 1000) for k in range(TAKES)]
        print(f"  python refs.py pick {sid} {j['name']} <{' | '.join(seeds)}>")


def cmd_pick(sid, name, seed):
    story, channel = load(sid)
    if name not in story.get("characters", {}):
        sys.exit(f"{name} is not a character of {sid}")
    if ref_base(name, story["characters"]) != name:
        sys.exit(f"{name} uses {ref_base(name, story['characters'])}'s portrait - pick that one instead")
    src = os.path.join(REFS_DIR, channel["name"], "takes", f"{name}_s{seed}.png")
    if not os.path.exists(src):
        have = [os.path.basename(p) for p in glob.glob(os.path.join(REFS_DIR, channel["name"], "takes", f"{name}_s*.png"))]
        sys.exit(f"No take {src}. Available: {', '.join(have) or 'none - run python refs.py make ' + sid}")
    dst = ref_path(channel["name"], name)
    old = ref_info(channel["name"], name)
    shutil.copy(src, dst)
    json.dump({"description": char_desc(story["characters"][name]), "seed": int(seed), "story": sid},
              open(dst[:-4] + ".json", "w"), indent=2, ensure_ascii=False)
    print(f"{name}: portrait approved -> {os.path.relpath(dst)}" + (" (replaced the old one)" if old else ""))
    print(f"Re-render scenes to use it: python make_images.py {sid} --only <ids>   (or make_episode.py {sid})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").add_argument("story")
    m = sub.add_parser("make")
    m.add_argument("story")
    m.add_argument("--redo", nargs="+", default=[], metavar="NAME", help="remake these portraits too")
    m.add_argument("--backend", choices=("agnes", "kaggle"), help="default IMAGE_BACKEND from .env, else agnes")
    p = sub.add_parser("pick")
    p.add_argument("story")
    p.add_argument("name")
    p.add_argument("seed")
    args = ap.parse_args()
    if args.cmd == "list":
        cmd_list(args.story)
    elif args.cmd == "make":
        cmd_make(args.story, args.redo, args.backend)
    else:
        cmd_pick(args.story, args.name, args.seed)
