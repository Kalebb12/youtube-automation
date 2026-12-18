"""
Runs ON YOUR LAPTOP. Choose between takes of a scene (rendered with make_images.py --takes N,
or with "takes": N on the scene).

Usage:
    python pick.py fiery_furnace              # list scenes that have takes, and their seeds
    python pick.py fiery_furnace 5 2239       # use the take with seed 2239 as scene 5

Picking copies images/<story>/takes/scene_05_s2239.png to scene_05.png and records
"seed": 2239 on the scene in scenes/<story>.json, so any later re-render reproduces it.
Then rerun python assemble.py <story>.
"""
import argparse, glob, json, os, re, shutil, sys
from common import IMAGES_DIR, SCENES_DIR

TAKE = re.compile(r"scene_(\d+)_s(\d+)\.png$")


def takes_of(story):
    out = {}
    for p in sorted(glob.glob(os.path.join(IMAGES_DIR, story, "takes", "scene_*_s*.png"))):
        m = TAKE.search(p)
        out.setdefault(int(m.group(1)), []).append(int(m.group(2)))
    return {k: sorted(v) for k, v in out.items()}      # by seed (take order), not as text: "s10501" < "s9501"


def set_seed(path, scene_id, seed):
    story = json.load(open(path))
    for s in story["scenes"]:
        if s["id"] == scene_id:
            s["seed"] = seed
    with open(path, "w") as f:
        json.dump(story, f, indent=2, ensure_ascii=False)
        f.write("\n")


def choose(story, scene, seed):
    """Make the take with `seed` the scene's image, and record the seed so re-renders reproduce it."""
    src = os.path.join(IMAGES_DIR, story, "takes", f"scene_{scene:02d}_s{seed}.png")
    shutil.copy(src, os.path.join(IMAGES_DIR, story, f"scene_{scene:02d}.png"))
    # Record the choice in the story (source of truth) and in the rendered copy (so the
    # stale-image check in voice.py/assemble.py agrees the image matches the story).
    set_seed(os.path.join(SCENES_DIR, f"{story}.json"), scene, seed)
    set_seed(os.path.join(IMAGES_DIR, story, "story.json"), scene, seed)
    for s in json.load(open(os.path.join(SCENES_DIR, f"{story}.json")))["scenes"]:     # a loop ending follows it
        if s.get("same_image_as") == scene:
            shutil.copy(src, os.path.join(IMAGES_DIR, story, f"scene_{s['id']:02d}.png"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("story")
    ap.add_argument("scene", nargs="?", type=int)
    ap.add_argument("seed", nargs="?", type=int)
    args = ap.parse_args()

    takes = takes_of(args.story)
    if args.scene is None or args.seed is None:
        if not takes:
            sys.exit(f"No takes for {args.story}. Render some: "
                     f"python make_images.py {args.story} --scenes <id> --takes 3")
        for sid, seeds in sorted(takes.items()):
            print(f"scene {sid}: " + "  ".join(
                f"{seed} (images/{args.story}/takes/scene_{sid:02d}_s{seed}.png)" for seed in seeds))
        print(f"\nChoose one: python pick.py {args.story} <scene> <seed>")
        return

    if args.seed not in takes.get(args.scene, []):
        sys.exit(f"No take with seed {args.seed} for scene {args.scene}. "
                 f"Have: {takes.get(args.scene) or 'none'}")
    choose(args.story, args.scene, args.seed)
    print(f"Scene {args.scene} now uses seed {args.seed} (recorded in scenes/{args.story}.json).\n"
          f"Rebuild the video: python assemble.py {args.story}")


if __name__ == "__main__":
    main()
