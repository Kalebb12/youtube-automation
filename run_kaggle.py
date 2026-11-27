"""
Runs ON YOUR LAPTOP. Uploads APPROVED stories in ./scenes (plus the channel profiles
in ./channels) to Kaggle, starts the GPU job, waits for it, and downloads the images.

Usage:
    python run_kaggle.py --setup-model   # ONE TIME per model: cache the image models the channels use
    python run_kaggle.py --setup-model flux2-klein    # (or a specific one: sdxl | flux2-klein)
    python run_kaggle.py                 # all approved stories: upload, run, download
    python run_kaggle.py joseph_part1    # only these (must be approved)
    python run_kaggle.py --download      # just download the latest finished run
    python run_kaggle.py fiery_furnace --scenes 4 5 --takes 3
                                         # re-render only scenes 4 and 5, 3 takes each to choose
                                         # from (python pick.py); the other images are kept

Video clips (image-to-video, Wan2.2 TI2V-5B; images must exist first):
    python run_kaggle.py --setup-model wan22-5b        # ONE TIME: two cache notebooks (~13 + ~11 GB)
    python run_kaggle.py --animate moses_part01        # a clip per scene -> images/<story>/clips/
    python run_kaggle.py --animate moses_part01 --scenes 1   # just these (always re-made)
    python run_kaggle.py --animate --download          # re-download the last finished clip run
  Clips already up to date (same image, prompt and settings) are skipped.

Stories with "status": "draft" are skipped - review them and set "status": "approved".
"""
import argparse, glob, json, os, re, shutil, subprocess, sys, time
from common import (CHANNELS_DIR, IMAGE_MODELS, VIDEO_MODELS, VIDEO_RENDER_KEYS, clip_prompt, file_sha,
                    image_model, image_problems, load_channel, validate_story, video_settings)

HERE = os.path.dirname(os.path.abspath(__file__))
SCENES_DIR = os.path.join(HERE, "scenes")
KERNEL_DIR = os.path.join(HERE, "kaggle_sd")
IMAGES_DIR = os.path.join(HERE, "images")
UPLOAD_DIR = os.path.join(HERE, ".kaggle_upload")   # rebuilt each run; what the dataset contains
DATASET_SLUG = "bible-scenes"
KERNEL_SLUG = "bible-scene-generator"
CACHE_SRC = os.path.join(HERE, "kaggle_cache", "cache_model.py")
CACHE_BUILD = os.path.join(HERE, ".kaggle_cache")   # one generated notebook folder per model
CACHE_SLUGS = {"sdxl": "sdxl-model-cache", "flux2-klein": "flux2-klein-cache",
               "wan22-5b": "wan22-5b-cache", "wan22-5b-text": "wan22-5b-text-cache"}
CACHE_SIZES = {"sdxl": "~7 GB, ~10 min", "flux2-klein": "~16 GB, ~15-25 min",
               "wan22-5b": "~13 GB, ~30-40 min (downloads 23 GB, converts to fp16)",
               "wan22-5b-text": "~11 GB, ~15-20 min"}
# A model whose weights exceed one notebook's 20 GB output is cached in several notebooks
CACHE_PARTS = {"wan22-5b": ["wan22-5b", "wan22-5b-text"]}
ANIM_KERNEL_DIR = os.path.join(HERE, "kaggle_video")
ANIM_UPLOAD_DIR = os.path.join(HERE, ".kaggle_animate")      # staged clip job (images + job file)
ANIM_DOWNLOAD_DIR = os.path.join(HERE, ".kaggle_animate_out")
ANIM_DATASET_SLUG = "scene-animator-inputs"
ANIM_KERNEL_SLUG = "scene-animator"
ANIM_ACCELERATOR = "NvidiaTeslaT4"    # Kaggle's "GPU T4 x2": animate.py runs one clip per GPU (None = default T4)
CACHE_MARKER = "CACHE_OK.json"


def find_kaggle():
    """Locate the Kaggle CLI even when the project's .venv isn't activated."""
    exe = "kaggle.exe" if os.name == "nt" else "kaggle"
    for c in (os.path.join(os.path.dirname(sys.executable), exe),          # same env as this Python
              os.path.join(HERE, ".venv", "Scripts" if os.name == "nt" else "bin", exe),
              shutil.which("kaggle")):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    sys.exit("Kaggle CLI not found. Either activate the venv (source .venv/bin/activate) "
             "or install it: pip install kaggle")


KAGGLE = find_kaggle()


def sh(*args, check=True):
    print("$", " ".join(args))
    r = subprocess.run(args, capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    if check and r.returncode != 0:
        sys.exit(f"Command failed: {' '.join(args)}")
    return out


def username():
    if os.environ.get("KAGGLE_USERNAME"):
        return os.environ["KAGGLE_USERNAME"]
    cfg = os.path.expanduser("~/.kaggle/kaggle.json")
    if os.path.exists(cfg):
        return json.load(open(cfg))["username"]
    sys.exit("Kaggle username not found: put kaggle.json in ~/.kaggle/ (see README)")


def stage_upload(names, scenes=None, takes=1):
    """Copy approved (and valid) stories + all channel profiles into UPLOAD_DIR.
    Profiles are flattened to channel__<name>.json because the dataset upload can't
    keep sub-folders as folders. Returns the story ids staged."""
    approved, skipped, bad = [], [], []
    for path in sorted(glob.glob(os.path.join(SCENES_DIR, "*.json"))):
        sid = os.path.splitext(os.path.basename(path))[0]
        if sid == "dataset-metadata" or (names and sid not in names):
            continue
        story = json.load(open(path))
        if story.get("status") != "approved":
            if story.get("status") != "draft":
                print(f"  {sid}: status is {story.get('status')!r} - only \"approved\" is rendered "
                      f"(typo?)")
            skipped.append(sid)
            continue
        errs = validate_story(story)
        if errs:
            bad.append((sid, errs))
        else:
            approved.append((sid, path))
            # Not blocking (it's approved), but worth knowing before spending GPU time
            for w in image_problems(story, load_channel(story["channel"])):
                print(f"  WARNING {sid}: {w}")
    if skipped:
        print(f"Skipping drafts (not approved): {', '.join(skipped)}")
    if bad:
        sys.exit("These approved stories are invalid - fix them first:\n" + "\n".join(
            f"  {sid}: " + "; ".join(e) for sid, e in bad))
    missing = sorted(set(names or []) - {sid for sid, _ in approved} - set(skipped))
    if missing:
        sys.exit(f"No such story in scenes/: {', '.join(missing)}")
    if not approved:
        sys.exit("No approved stories to generate - nothing sent to the GPU.\n"
                 "Review a draft in scenes/, set \"status\": \"approved\", and run again.")
    shutil.rmtree(UPLOAD_DIR, ignore_errors=True)
    os.makedirs(UPLOAD_DIR)
    for sid, path in approved:
        shutil.copy(path, os.path.join(UPLOAD_DIR, f"{sid}.json"))
    for path in glob.glob(os.path.join(CHANNELS_DIR, "*.json")):
        shutil.copy(path, os.path.join(UPLOAD_DIR, "channel__" + os.path.basename(path)))
    job = {}
    if scenes:
        sid, path = approved[0]
        ids = {s["id"] for s in json.load(open(path))["scenes"]}
        if set(scenes) - ids:
            sys.exit(f"{sid} has no scene(s) {sorted(set(scenes) - ids)}")
        if not os.path.exists(os.path.join(IMAGES_DIR, sid, "story.json")):
            sys.exit(f"--scenes needs the rest of {sid} rendered first: run python run_kaggle.py {sid}")
        job["only"] = {sid: sorted(scenes)}
    if takes > 1:
        job["takes"] = takes
    if job:
        json.dump(job, open(os.path.join(UPLOAD_DIR, "render_job.json"), "w"))
        n = sum(len(json.load(open(p))["scenes"]) if not scenes else len(scenes) for _, p in approved)
        print(f"Render job: {job}  (~{n * max(takes, 1) * 1.5:.0f} min of GPU on FLUX.2 klein)")
    return [sid for sid, _ in approved]


def models_for(story_ids):
    """Image models needed by these stories (story override, else channel profile)."""
    out = []
    for sid in story_ids:
        story = json.load(open(os.path.join(SCENES_DIR, f"{sid}.json")))
        m = image_model(story, load_channel(story["channel"]))
        if m not in out:
            out.append(m)
    return out


def write_metadata(user, models=()):
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    json.dump({"title": DATASET_SLUG, "id": f"{user}/{DATASET_SLUG}",
               "licenses": [{"name": "CC0-1.0"}]},
              open(os.path.join(UPLOAD_DIR, "dataset-metadata.json"), "w"), indent=2)
    json.dump({"id": f"{user}/{KERNEL_SLUG}", "title": KERNEL_SLUG,
               "code_file": "generate.py", "language": "python", "kernel_type": "script",
               "is_private": True, "enable_gpu": True, "enable_internet": True,
               "dataset_sources": [f"{user}/{DATASET_SLUG}"], "competition_sources": [],
               "kernel_sources": [f"{user}/{CACHE_SLUGS[m]}" for m in models]},
              open(os.path.join(KERNEL_DIR, "kernel-metadata.json"), "w"), indent=2)


def write_cache_notebook(user, model):
    """A folder with cache_model.py (MODEL line set) + metadata. CPU only: it just downloads."""
    d = os.path.join(CACHE_BUILD, model)
    os.makedirs(d, exist_ok=True)
    src = open(CACHE_SRC).read()
    src, n = re.subn(r'^MODEL = ".*?"', f'MODEL = "{model}"', src, count=1, flags=re.M)
    assert n == 1, "cache_model.py lost its MODEL line"
    open(os.path.join(d, "cache_model.py"), "w").write(src)
    json.dump({"id": f"{user}/{CACHE_SLUGS[model]}", "title": CACHE_SLUGS[model],
               "code_file": "cache_model.py", "language": "python", "kernel_type": "script",
               "is_private": True, "enable_gpu": False, "enable_internet": True,
               "dataset_sources": [], "competition_sources": [], "kernel_sources": []},
              open(os.path.join(d, "kernel-metadata.json"), "w"), indent=2)
    return d


def cache_ready(user, model):
    """True if that model's cache job finished and its output contains CACHE_OK.json."""
    r = subprocess.run([KAGGLE, "kernels", "files", f"{user}/{CACHE_SLUGS[model]}",
                        "--page-size", "200", "-v"], capture_output=True, text=True)
    return r.returncode == 0 and CACHE_MARKER in r.stdout


def require_cache(user, models):
    missing = [m for m in models if not cache_ready(user, m)]
    if not missing:
        print(f"Model cache found: {', '.join(models)}")
        return
    lines = []
    for m in missing:
        status = subprocess.run([KAGGLE, "kernels", "status", f"{user}/{CACHE_SLUGS[m]}"],
                                capture_output=True, text=True).stdout.strip()
        lines.append(f"  {m}: {status or 'not created yet'}  ->  python run_kaggle.py --setup-model {m}")
    sys.exit("Model cache not found, so the GPU job was NOT started.\n" + "\n".join(lines) +
             "\n  (If a cache job is still running, wait for it to finish and try again.)")


def setup_model(user, model):
    for part in CACHE_PARTS.get(model, [model]):
        setup_cache(user, part)


def setup_cache(user, model):
    if cache_ready(user, model):
        print(f"{model}: cache already exists - nothing to do.")
        return
    d = write_cache_notebook(user, model)
    sh(KAGGLE, "kernels", "push", "-p", d)
    print(f"{model}: cache job started (CPU only, {CACHE_SIZES[model]}).")
    time.sleep(20)
    wait_for_kernel(f"{user}/{CACHE_SLUGS[model]}")
    print("Waiting for Kaggle to publish the output...")
    for _ in range(20):
        if cache_ready(user, model):
            print(f"{model}: cache ready.")
            return
        time.sleep(15)
    sys.exit(f"Job finished but {CACHE_MARKER} isn't in its output - "
             f"check the log at kaggle.com/code/{user}/{CACHE_SLUGS[model]}")


def upload_scenes(user, upload_dir=UPLOAD_DIR, slug=DATASET_SLUG):
    ref = f"{user}/{slug}"
    exists = subprocess.run([KAGGLE, "datasets", "status", ref],
                            capture_output=True, text=True).returncode == 0
    if exists:
        sh(KAGGLE, "datasets", "version", "-p", upload_dir,
           "-m", time.strftime("upload %Y-%m-%d %H:%M"))
    else:
        sh(KAGGLE, "datasets", "create", "-p", upload_dir)
    print("Waiting for Kaggle to process the dataset...")
    for _ in range(40):
        out = sh(KAGGLE, "datasets", "status", ref, check=False).lower()
        if "ready" in out:
            return
        time.sleep(15)
    sys.exit("Dataset never became ready - check kaggle.com/datasets")


STALE_STATUS_MIN = 3   # minutes during which an old run's cancel/error status is ignored


def wait_for_kernel(ref):
    start, warned = time.time(), False
    while True:
        out = subprocess.run([KAGGLE, "kernels", "status", ref],
                             capture_output=True, text=True).stdout.lower()
        m = re.search(r'status "?([a-z_.]+)', out)
        status = m.group(1) if m else out.strip()
        mins = (time.time() - start) / 60
        print(f"  [{mins:4.1f} min] {status}", flush=True)
        if "complete" in status:
            return
        if "queued" in status and mins > 10 and not warned:
            warned = True
            print("  NOTE: still waiting for a free GPU. Either Kaggle's T4s are busy (try off-peak)\n"
                  "  or this week's GPU quota is used up (kaggle.com -> Settings -> Accelerator usage).\n"
                  "  Ctrl+C is safe; the job keeps its place - run --download later.", flush=True)
        if ("cancel" in status or "error" in status) and mins < STALE_STATUS_MIN:
            # Right after a push Kaggle can still report the PREVIOUS version's end state
            pass
        elif "cancel" in status:
            sys.exit(f"Job was cancelled (on kaggle.com, or Kaggle dropped it from the queue). "
                     f"Nothing was generated - just run again.")
        elif "error" in status:
            sys.exit(f"Run failed - open kaggle.com/code/{ref} and check the log")
        time.sleep(30)


def download(user):
    os.makedirs(IMAGES_DIR, exist_ok=True)
    # A partial run (--scenes) only brings back some scenes: keep the record of the others as they
    # were rendered, so the stale-image check in voice.py/assemble.py stays truthful.
    before = {}
    for p in glob.glob(os.path.join(IMAGES_DIR, "*", "story.json")):
        before[os.path.basename(os.path.dirname(p))] = json.load(open(p))
    sh(KAGGLE, "kernels", "output", f"{user}/{KERNEL_SLUG}", "-p", IMAGES_DIR, "--force")
    manifest_path = os.path.join(IMAGES_DIR, "manifest.json")
    manifest = json.load(open(manifest_path)) if os.path.exists(manifest_path) else {}
    for sid, done in manifest.items():
        new_path = os.path.join(IMAGES_DIR, sid, "story.json")
        if sid not in before or not os.path.exists(new_path):
            continue
        rendered = {d["id"] for d in done}
        new = json.load(open(new_path))
        old = {s["id"]: s for s in before[sid]["scenes"]}
        if rendered != {s["id"] for s in new["scenes"]}:
            new["scenes"] = [s if s["id"] in rendered else old.get(s["id"], s) for s in new["scenes"]]
            json.dump(new, open(new_path, "w"), indent=2, ensure_ascii=False)
        for d in done:
            if len(d.get("takes", [])) > 1:
                print(f"  {sid} scene {d['id']}: {len(d['takes'])} takes in images/{sid}/takes/ - "
                      f"choose with: python pick.py {sid} {d['id']} <seed>")
    print(f"\nImages saved in {IMAGES_DIR}")


# ---------- Video clips ----------
def clip_specs(sid, scenes=None):
    """What the clip job should make for one approved, rendered story. Skips scenes with
    "animate": false and clips already up to date, unless the scene is named in `scenes`."""
    path = os.path.join(SCENES_DIR, f"{sid}.json")
    if not os.path.exists(path):
        sys.exit(f"No such story in scenes/: {sid}")
    story = json.load(open(path))
    if story.get("status") != "approved":
        sys.exit(f"{sid} is not approved - review it and set \"status\": \"approved\" first")
    channel = load_channel(story["channel"])
    errs = validate_story(story)
    if errs:
        sys.exit(f"{sid} is invalid:\n  " + "\n  ".join(errs))
    ids = {s["id"] for s in story["scenes"]}
    if scenes and set(scenes) - ids:
        sys.exit(f"{sid} has no scene(s) {sorted(set(scenes) - ids)}")
    v = video_settings(story, channel)
    have = load_clip_manifest(sid)
    specs, skipped = [], []
    for s in story["scenes"]:
        if scenes and s["id"] not in scenes:
            continue
        if s.get("animate") is False and not scenes:
            continue
        img = os.path.join(IMAGES_DIR, sid, f"scene_{s['id']:02d}.png")
        if not os.path.exists(img):
            sys.exit(f"Missing {img} - make the images first: python run_kaggle.py {sid}")
        spec = {"story": sid, "scene": s["id"], "image": f"{sid}__scene_{s['id']:02d}.png",
                "prompt": clip_prompt(s, story, channel, v), "negative": v["negative"],
                "seed": s.get("seed", 1234 + s["id"]), "image_sha": file_sha(img),
                **{k: v[k] for k in VIDEO_RENDER_KEYS}}
        old = have.get(s["id"])
        if not scenes and old and all(old.get(k) == spec[k] for k in spec if k != "image") \
                and os.path.exists(os.path.join(IMAGES_DIR, sid, "clips", old["file"])):
            skipped.append(s["id"])
            continue
        specs.append((img, spec))
    if skipped:
        print(f"  {sid}: clips for scenes {skipped} are up to date - skipped")
    return specs


def load_clip_manifest(sid):
    p = os.path.join(IMAGES_DIR, sid, "clips", "clips.json")
    return {int(k): v for k, v in json.load(open(p)).items()} if os.path.exists(p) else {}


def animate(user, names, scenes=None):
    if not names:
        sys.exit("Name the stories to animate: python run_kaggle.py --animate <story> [...]")
    if scenes and len(names) != 1:
        sys.exit("--scenes needs exactly one story: python run_kaggle.py --animate <story> --scenes 1 2")
    specs = [x for sid in names for x in clip_specs(sid, scenes)]
    if not specs:
        print("Every clip is up to date - nothing sent to the GPU.")
        return False
    models = sorted({sp["model"] for _, sp in specs})
    shutil.rmtree(ANIM_UPLOAD_DIR, ignore_errors=True)
    os.makedirs(ANIM_UPLOAD_DIR)
    for img, sp in specs:
        shutil.copy(img, os.path.join(ANIM_UPLOAD_DIR, sp["image"]))
    json.dump({"model": models[0], "clips": [sp for _, sp in specs]},
              open(os.path.join(ANIM_UPLOAD_DIR, "animate_job.json"), "w"), indent=2, ensure_ascii=False)
    json.dump({"title": ANIM_DATASET_SLUG, "id": f"{user}/{ANIM_DATASET_SLUG}",
               "licenses": [{"name": "CC0-1.0"}]},
              open(os.path.join(ANIM_UPLOAD_DIR, "dataset-metadata.json"), "w"), indent=2)
    parts = [p for m in models for p in CACHE_PARTS.get(m, [m])]
    json.dump({"id": f"{user}/{ANIM_KERNEL_SLUG}", "title": ANIM_KERNEL_SLUG,
               "code_file": "animate.py", "language": "python", "kernel_type": "script",
               "is_private": True, "enable_gpu": True, "enable_internet": True,
               "dataset_sources": [f"{user}/{ANIM_DATASET_SLUG}"], "competition_sources": [],
               "kernel_sources": [f"{user}/{CACHE_SLUGS[p]}" for p in parts]},
              open(os.path.join(ANIM_KERNEL_DIR, "kernel-metadata.json"), "w"), indent=2)
    first = specs[0][1]
    print(f"Clips to make: {len(specs)}  ({first['width']}x{first['height']}, {first['frames']} frames, "
          f"{first['steps']} steps). GPU time per clip is printed in the log after the first one.")
    require_cache(user, parts)
    upload_scenes(user, ANIM_UPLOAD_DIR, ANIM_DATASET_SLUG)
    sh(KAGGLE, "kernels", "push", "-p", ANIM_KERNEL_DIR,
       *(["--accelerator", ANIM_ACCELERATOR] if ANIM_ACCELERATOR else []))
    print(f"Clip job started on {'T4 x2' if ANIM_ACCELERATOR else 'the default GPU'} "
          f"(model load ~5 min, then one clip per GPU at a time).")
    time.sleep(20)
    wait_for_kernel(f"{user}/{ANIM_KERNEL_SLUG}")
    return True


def download_clips(user):
    """Fetch the clip job's output into a scratch folder, then move clips into images/<story>/clips/
    and merge their records into clips.json (a partial run keeps the other scenes' clips)."""
    shutil.rmtree(ANIM_DOWNLOAD_DIR, ignore_errors=True)
    os.makedirs(ANIM_DOWNLOAD_DIR)
    sh(KAGGLE, "kernels", "output", f"{user}/{ANIM_KERNEL_SLUG}", "-p", ANIM_DOWNLOAD_DIR, "--force")
    mpath = os.path.join(ANIM_DOWNLOAD_DIR, "clips_manifest.json")
    if not os.path.exists(mpath):
        sys.exit(f"No clips in the job output - check the log at kaggle.com/code/{user}/{ANIM_KERNEL_SLUG}")
    for sid, entries in json.load(open(mpath)).items():
        dest = os.path.join(IMAGES_DIR, sid, "clips")
        os.makedirs(dest, exist_ok=True)
        have = load_clip_manifest(sid)
        for e in entries:
            src = os.path.join(ANIM_DOWNLOAD_DIR, sid, "clips", e["file"])
            if os.path.exists(src):
                shutil.move(src, os.path.join(dest, e["file"]))
                have[e["scene"]] = e
                print(f"  {sid}/clips/{e['file']}  ({e.get('seconds_gpu', 0) / 60:.1f} min of GPU)")
        json.dump({str(k): have[k] for k in sorted(have)}, open(os.path.join(dest, "clips.json"), "w"),
                  indent=2, ensure_ascii=False)
    log = glob.glob(os.path.join(ANIM_DOWNLOAD_DIR, "*.log"))
    if log:
        shutil.copy(log[0], os.path.join(IMAGES_DIR, os.path.basename(log[0])))
    print(f"\nClips saved in images/<story>/clips/ - python assemble.py uses them")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("stories", nargs="*", help="only these approved stories (default: all approved)")
    ap.add_argument("--download", action="store_true", help="only download the last run")
    ap.add_argument("--scenes", nargs="+", type=int, metavar="ID",
                    help="re-render only these scene ids (one story; its other images are kept)")
    ap.add_argument("--takes", type=int, default=1,
                    help="render each (selected) scene N times with different seeds, to pick from")
    ap.add_argument("--setup-model", nargs="?", const="__channels__",
                    choices=list(IMAGE_MODELS) + list(VIDEO_MODELS) + ["__channels__"],
                    metavar="MODEL", help="one-time: cache a model on Kaggle "
                    f"({' | '.join(IMAGE_MODELS + VIDEO_MODELS)}; default: every image model the channels use)")
    ap.add_argument("--animate", action="store_true",
                    help="make video clips from the stories' images (Wan2.2 image-to-video)")
    args = ap.parse_args()

    user = username()
    if args.setup_model:
        wanted = [args.setup_model] if args.setup_model != "__channels__" else sorted(
            {load_channel(os.path.splitext(os.path.basename(p))[0]).get("image_model", "sdxl")
             for p in glob.glob(os.path.join(CHANNELS_DIR, "*.json"))})
        for m in wanted:
            setup_model(user, m)
        print("Now run:  python run_kaggle.py" + (" --animate <story>" if args.setup_model in VIDEO_MODELS else ""))
        sys.exit(0)
    if args.animate:
        if args.takes != 1:
            sys.exit("--takes is for images; clips are made once per scene")
        if args.download or animate(user, args.stories, args.scenes):
            download_clips(user)
        sys.exit(0)
    if not args.download:
        if args.scenes and len(args.stories) != 1:
            sys.exit("--scenes needs exactly one story: python run_kaggle.py <story> --scenes 4 5")
        if not 1 <= args.takes <= 6:
            sys.exit("--takes must be 1-6 (each take costs ~1.5 min of GPU on FLUX.2 klein)")
        stories = stage_upload(args.stories, args.scenes, args.takes)  # refuses if none approved
        models = models_for(stories)
        write_metadata(user, models)
        print(f"Stories to generate: {', '.join(stories)}  (models: {', '.join(models)})")
        require_cache(user, models)
        upload_scenes(user)
        sh(KAGGLE, "kernels", "push", "-p", KERNEL_DIR)
        print("GPU job started (model loads from the cache, ~1-2 min).")
        time.sleep(20)
        wait_for_kernel(f"{user}/{KERNEL_SLUG}")
    download(user)
