"""
Runs ON YOUR LAPTOP. Prompt builder: turns a story + the channel's style bible ("visual" block in
channels/<name>.json) into images/<story>/render_jobs.json - the job list only, no model code.

    python prompting.py joseph_part1            # write render_jobs.json
    python prompting.py joseph_part1 --print    # ...and show every prompt

For each scene:
  prompt = [scene action, characters filled in as "Joseph, <description>"] + [era_text] + [people_text]
           + [style_text] + [forbidden_text]   (forbidden_text is written as positives: distilled models
           ignore negative prompts)
  refs   = numbered reference images: visual.default_refs (style) first, then era refs
           (visual.era_refs[era] + the scene's "image_refs"), then one per character in the shot
           (the character's "refs", else the approved portrait refs/<channel>/<NAME>.png), capped at
           visual.max_refs (4). When over the cap, era refs go first, then style refs: a character's
           reference is never dropped while another kind could go.
  instruction = "Images 1-2: art style. Image 3: clothing and setting reference. Image 4: this is Joseph."
Reference paths are relative to refs/<channel>/; missing files are listed as warnings.
Era: the scene's "era", else the story's, else the passage's book (visual.era_by_book), else visual.default_era.
"""
import argparse, json, os, sys, time
from common import (FLUX_MAX_WORDS, IMAGES_DIR, PLACEHOLDER, REFS_DIR, SCENES_DIR, char_desc,
                    image_model, load_channel, ref_base, ref_path, story_setting)

HERE = os.path.dirname(os.path.abspath(__file__))
BASE_SEED = 1234
ROLE_TEXT = {"style": "art style", "era": "clothing and setting reference"}


def display_name(name, names):
    """JOSEPH_STRIPPED -> Joseph, NEW_KING -> New King (variants share their base character's name)."""
    return ref_base(name, names).replace("_", " ").title()


def story_era(story, vis):
    """The story's "era", else the era of its passage's book (visual.era_by_book), else visual.default_era."""
    if story.get("era"):
        return story["era"]
    passage = story.get("passage") or (story.get("source") or {}).get("passage") or ""
    for book, era in sorted((vis.get("era_by_book") or {}).items(), key=lambda kv: -len(kv[0])):
        if passage.startswith(book + " ") or passage == book:
            return era
    return vis.get("default_era")


def fill(scene, story):
    """The scene action with each {NAME} as "Name, <description>" so the reference line can name them."""
    chars, places = story.get("characters", {}), story.get("places", {})
    text = scene.get("image_prompt", "")
    for name, val in chars.items():
        text = text.replace("{" + name + "}", f"{display_name(name, chars)}, {char_desc(val).rstrip('. ')},")
    for name, desc in places.items():
        text = text.replace("{" + name + "}", desc)
    return " ".join(text.replace(",,", ",").replace(", .", ".").split())


def in_shot(scene, story):
    """Characters in the shot, prompt order, variants folded into their base (GOLIATH_FALLEN -> GOLIATH)."""
    chars, out = story.get("characters", {}), []
    for ph in PLACEHOLDER.findall(scene.get("image_prompt", "")):
        if ph in chars and ph not in out:
            out.append(ph)
    return out


def character_ref(name, story, channel):
    chars = story["characters"]
    for n in (name, ref_base(name, chars)):
        val = chars.get(n)
        if isinstance(val, dict) and val.get("refs"):
            return val["refs"][0]
    base = ref_base(name, chars)
    return f"{base}.png" if os.path.exists(ref_path(channel["name"], base)) else None


def numbered(groups):
    """[("style", ...), ...] -> "Images 1-2: art style. Image 3: ... Image 4: this is Joseph." """
    parts, n = [], 1
    for role, label, count in groups:
        nums = f"Image {n}" if count == 1 else f"Images {n}-{n + count - 1}"
        parts.append(f"{nums}: {label}.")
        n += count
    return " ".join(parts)


def build(story, channel):
    """-> (jobs, warnings)."""
    vis = channel.get("visual")
    if not vis:
        sys.exit(f"Channel '{channel['name']}' has no \"visual\" block (style_text, era_text, people_text, "
                 f"forbidden_text, default_refs) - see channels/example.json")
    cap = int(vis.get("max_refs", 4))
    jobs, warn = [], []
    model = image_model(story, channel)
    for s in story["scenes"]:
        era = s.get("era") or story_era(story, vis)
        era_text = (vis.get("era_text") or {}).get(era, "")
        if era and not era_text:
            warn.append(f"scene {s['id']}: era '{era}' has no era_text")
        parts = [fill(s, story), era_text, vis.get("people_text", ""), vis.get("style_text", ""),
                 vis.get("forbidden_text", "")]
        prompt = ". ".join(p.strip().rstrip(".")[:1].upper() + p.strip().rstrip(".")[1:]
                           for p in parts if p and p.strip()) + "."

        style = [("style", p, None) for p in vis.get("default_refs", [])]
        eras = [("era", p, None) for p in (vis.get("era_refs") or {}).get(era, []) + s.get("image_refs", [])]
        people = []
        for name in in_shot(s, story):
            path = character_ref(name, story, channel)
            label = display_name(name, story["characters"])
            if path and all(p[1] != path for p in people):
                people.append(("character", path, label))
        while len(style) + len(eras) + len(people) > cap:
            if eras:
                dropped = eras.pop()
            elif len(style) > (1 if people else 0):
                dropped = style.pop()
            else:
                dropped = people.pop()
            warn.append(f"scene {s['id']}: more than {cap} references - left out {dropped[1]}")
        refs = style + eras + people
        groups = []
        for role, path, label in refs:
            text = f"this is {label}" if role == "character" else ROLE_TEXT[role]
            if groups and groups[-1][1] == text:
                groups[-1] = (role, text, groups[-1][2] + 1)
            else:
                groups.append((role, text, 1))
        listed = []
        for k, (role, path, label) in enumerate(refs, 1):
            full = os.path.join(REFS_DIR, channel["name"], path)
            if not os.path.exists(full):
                warn.append(f"scene {s['id']}: reference {os.path.relpath(full, HERE)} doesn't exist")
            listed.append({"n": k, "path": os.path.relpath(full, HERE), "role": role,
                           **({"name": label} if label else {}), "exists": os.path.exists(full)})
        words = len(prompt.split()) + len(numbered(groups).split())
        if model == "flux2-klein" and words > FLUX_MAX_WORDS:
            warn.append(f"scene {s['id']}: {words} words with the style bible - FLUX.2 klein reads ~{FLUX_MAX_WORDS}")
        seed = s["seed"] if isinstance(s.get("seed"), int) else BASE_SEED + s["id"]
        jobs.append({"scene": s["id"], "file": f"scene_{s['id']:02d}.png", "seed": seed,
                     "takes": int(s.get("takes", 1)), "era": era,
                     "format": story_setting(story, channel, "format", "short"),
                     "instruction": numbered(groups), "prompt": prompt, "refs": listed, "words": words})
    return jobs, warn


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("story")
    ap.add_argument("--print", action="store_true", help="show every prompt")
    a = ap.parse_args()
    path = os.path.join(SCENES_DIR, f"{a.story}.json")
    if not os.path.exists(path):
        sys.exit(f"No such story: scenes/{a.story}.json")
    story = json.load(open(path))
    channel = load_channel(story["channel"])
    jobs, warn = build(story, channel)
    out_dir = os.path.join(IMAGES_DIR, a.story)
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "render_jobs.json")
    json.dump({"story": a.story, "channel": channel["name"], "model": image_model(story, channel),
               "built": time.strftime("%Y-%m-%d %H:%M"), "jobs": jobs},
              open(out, "w"), indent=2, ensure_ascii=False)
    print(f"Wrote {os.path.relpath(out, HERE)}: {len(jobs)} jobs, "
          f"{sum(len(j['refs']) for j in jobs)} references, longest prompt {max(j['words'] for j in jobs)} words")
    if a.print:
        for j in jobs:
            print(f"\n[{j['scene']}] ({j['era']}) {j['instruction']}\n    {j['prompt']}")
            for r in j["refs"]:
                print(f"      {r['n']}. {r['role']:9} {r['path']}{'' if r['exists'] else '  (MISSING)'}")
    for w in warn:
        print(f"  WARNING {w}")


if __name__ == "__main__":
    main()
