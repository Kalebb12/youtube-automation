"""
Runs ON YOUR LAPTOP. Render several pictures of every scene and choose the one to keep.

    python takes.py david_goliath                 # 3 takes of every scene (Agnes), then choose
    python takes.py david_goliath --scenes 2 5    # just these scenes
    python takes.py david_goliath --takes 4       # 2-6 takes
    python takes.py david_goliath --backend kaggle   # render the takes on the Kaggle GPU instead
    python takes.py david_goliath --no-render     # choose again from takes already rendered
    python takes.py david_goliath --choose 1=2 4=3   # no questions: scene 1 take 2, scene 4 take 3

After rendering it builds one contact sheet, images/<story>/takes/sheet.jpg (a row per scene with
its narration, takes numbered 1, 2, 3...), opens it, and asks for each scene which number to keep
(Enter keeps take 1). Choosing records the take's seed in scenes/<story>.json (like pick.py); on Kaggle a
later re-render reproduces it, on Agnes (no seeds) the seed only names the take. Kaggle cancellations are
retried like make_episode.py.
Then: python make_episode.py <story>   (or voice.py + assemble.py).
"""
import argparse, json, os, shutil, subprocess, sys, textwrap
from common import IMAGES_DIR, SCENES_DIR
from make_episode import render
from pick import choose, takes_of

TAKE_STEP = 1000           # generate.py: take k uses seed + k * 1000
THUMB_W, THUMB_H = 300, 525
LABEL_W = 360


def scene_seed(scene):
    return scene.get("seed", 1234 + scene["id"])


def contact_sheet(sid, rows, path):
    """rows: [(scene, [(number, seed, png path)])] -> one JPEG to compare takes side by side."""
    import cv2
    import numpy as np
    cols = max(len(t) for _, t in rows)
    W, H = LABEL_W + cols * (THUMB_W + 12) + 12, len(rows) * (THUMB_H + 24) + 24
    sheet = np.full((H, W, 3), 245, np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX
    for r, (scene, takes) in enumerate(rows):
        y = 24 + r * (THUMB_H + 24)
        cv2.putText(sheet, f"Scene {scene['id']}", (16, y + 34), font, 1.1, (30, 30, 30), 2, cv2.LINE_AA)
        for k, line in enumerate(textwrap.wrap(scene["narration"], 30)[:14]):
            cv2.putText(sheet, line, (16, y + 80 + k * 28), font, 0.6, (70, 70, 70), 1, cv2.LINE_AA)
        for c, (num, seed, png) in enumerate(takes):
            x = LABEL_W + 12 + c * (THUMB_W + 12)
            img = cv2.imread(png)
            if img is None:
                continue
            s = min(THUMB_W / img.shape[1], THUMB_H / img.shape[0])
            img = cv2.resize(img, (int(img.shape[1] * s), int(img.shape[0] * s)), interpolation=cv2.INTER_AREA)
            sheet[y:y + img.shape[0], x:x + img.shape[1]] = img
            cv2.rectangle(sheet, (x, y), (x + 64, y + 54), (25, 25, 25), -1)
            cv2.putText(sheet, str(num), (x + 18, y + 42), font, 1.4, (255, 255, 255), 3, cv2.LINE_AA)
            cv2.putText(sheet, f"seed {seed}", (x + 8, y + img.shape[0] - 10), font, 0.5, (255, 255, 255), 2,
                        cv2.LINE_AA)
    cv2.imwrite(path, sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])


def open_file(path):
    opener = shutil.which("xdg-open") or shutil.which("open")
    if opener and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or sys.platform == "darwin"):
        subprocess.Popen([opener, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("story")
    ap.add_argument("--scenes", nargs="+", type=int, metavar="ID", help="only these scenes")
    ap.add_argument("--takes", type=int, default=3, help="pictures per scene, 2-6 (default 3)")
    ap.add_argument("--no-render", action="store_true", help="don't render; choose from existing takes")
    ap.add_argument("--choose", nargs="+", metavar="SCENE=TAKE", help="choose without questions, e.g. 1=2 4=3")
    ap.add_argument("--backend", choices=("agnes", "kaggle"),
                    help="where takes are rendered (default IMAGE_BACKEND from .env, else agnes)")
    ap.add_argument("--retries", type=int, default=3, help="retries when Kaggle cancels (default 3)")
    ap.add_argument("--wait", type=int, default=30, help="minutes between retries (default 30)")
    a = ap.parse_args()

    path = os.path.join(SCENES_DIR, f"{a.story}.json")
    if not os.path.exists(path):
        sys.exit(f"No such story: scenes/{a.story}.json")
    story = json.load(open(path))
    ids = [s["id"] for s in story["scenes"]]
    if a.scenes and set(a.scenes) - set(ids):
        sys.exit(f"{a.story} has no scene(s) {sorted(set(a.scenes) - set(ids))}")
    if not 2 <= a.takes <= 6:
        sys.exit("--takes must be 2-6")
    wanted = [s for s in story["scenes"] if not a.scenes or s["id"] in a.scenes]

    if not a.no_render and not a.choose:
        if story.get("status") != "approved":
            sys.exit(f"{a.story} is still a draft - approve it first (only approved stories are rendered)")
        print(f"Rendering {a.takes} takes of {len(wanted)} scene(s)...")
        render(a.story, [s["id"] for s in wanted] if a.scenes else None, a.retries, a.wait, takes=a.takes,
               backend=a.backend)
        story = json.load(open(path))
        wanted = [s for s in story["scenes"] if not a.scenes or s["id"] in a.scenes]

    # Which takes to show: this run's seeds after a render; otherwise every take on disk
    have = takes_of(a.story)
    tdir = os.path.join(IMAGES_DIR, a.story, "takes")
    rows = []
    for s in wanted:
        if a.no_render or a.choose:
            seeds = have.get(s["id"], [])
        else:
            seeds = [scene_seed(s) + k * TAKE_STEP for k in range(a.takes)]
            seeds = [x for x in seeds if x in have.get(s["id"], [])]
        if seeds:
            rows.append((s, [(n + 1, seed, os.path.join(tdir, f"scene_{s['id']:02d}_s{seed}.png"))
                             for n, seed in enumerate(seeds)]))
    if not rows:
        sys.exit(f"No takes found in images/{a.story}/takes/ - run without --no-render first")

    sheet = os.path.join(tdir, "sheet.jpg")
    contact_sheet(a.story, rows, sheet)
    print(f"\nContact sheet: {os.path.relpath(sheet)}" + ("  (opened)" if open_file(sheet) else ""))

    picks = {}
    if a.choose:
        for item in a.choose:
            try:
                sc, num = (int(x) for x in item.split("="))
            except ValueError:
                sys.exit(f"--choose takes SCENE=TAKE pairs like 4=2, not {item!r}")
            picks[sc] = num
    elif sys.stdin.isatty():
        print("For each scene, type the number of the picture to keep (Enter = 1, s = skip).")
        for s, takes in rows:
            while True:
                ans = input(f"  scene {s['id']} [1-{len(takes)}]: ").strip().lower()
                if ans in ("", "s") or (ans.isdigit() and 1 <= int(ans) <= len(takes)):
                    break
                print(f"    1-{len(takes)}, Enter or s")
            if ans != "s":
                picks[s["id"]] = int(ans or 1)
    else:
        print("\nNot an interactive terminal - choose with:\n"
              f"  python takes.py {a.story} --choose " + " ".join(f"{s['id']}=<1-{len(t)}>" for s, t in rows))
        return

    by_scene = {s["id"]: takes for s, takes in rows}
    for sc, num in sorted(picks.items()):
        takes = by_scene.get(sc)
        if not takes or not 1 <= num <= len(takes):
            sys.exit(f"Scene {sc} has no take {num} (it has {len(takes or [])})")
        seed = takes[num - 1][1]
        choose(a.story, sc, seed)
        print(f"  scene {sc}: take {num} (seed {seed})")
    print(f"\nKept {len(picks)} choice(s) in scenes/{a.story}.json. Next: python make_episode.py {a.story}")


if __name__ == "__main__":
    main()
