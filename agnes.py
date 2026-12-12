"""
Runs ON YOUR LAPTOP. The image renderer (default backend): renders approved stories through the Agnes
API (OpenAI-compatible, https://apihub.agnes-ai.com/v1). The Kaggle GPU job is the fallback for when
the free Agnes API becomes paid (--backend kaggle, or IMAGE_BACKEND=kaggle in .env).

    python make_images.py moses_part03             # missing / out-of-date scenes only
    python make_images.py moses_part03 --only 3,5  # re-render these scenes
    python make_episode.py moses_part03           # images -> voice -> video

Same inputs and outputs as the Kaggle renderer: approved stories from scenes/, the channel's style,
character portraits when "references" is on; out come images/<story>/scene_XX.png (takes in
takes/scene_XX_s<seed>.png for pick.py), images/<story>/story.json and entries in
images/manifest.json (prompt, refs, model, backend, seconds).

Request format (from the model's docs, agnes-ai.com/en/docs/agnes-image-25-flash):
    POST /v1/images/generations  {"model", "prompt", "size": "1K".."4K", "ratio": "9:16",
                                  "extra_body": {"response_format": "b64_json", "image": [data URIs]}}
"response_format" and "image" go INSIDE a literal "extra_body" object (top level is an error).
Reference images are data URIs (no public URLs needed). The API takes no seed: a scene's seed is
only recorded (it names takes for pick.py) and a re-render gives a different picture.

Errors: 408/429/5xx and network errors are retried with exponential backoff (Retry-After is
honoured). After ATTEMPTS failures on one scene the run stops with a message suggesting
--backend kaggle - it never switches by itself. Scenes finished before that are kept and skipped
next time.

The default backend (free for this account; key in AGNES_API_KEY, .env). IMAGE_BACKEND=kaggle in .env switches back.
"""
import base64, http.client, json, os, sys, time, urllib.error, urllib.request
from common import (IMAGES_DIR, PLACEHOLDER, SCENES_DIR, load_channel, ref_base, load_dotenv, filled_prompt, ref_path,
                    ref_problems, scene_refs, scenes_to_render, uses_references)

API_BASE = "https://apihub.agnes-ai.com/v1"
DEFAULT_MODEL = "agnes-image-2.5-flash"
DEFAULT_SIZE = "1K"                       # 9:16 at 1K is 736x1312, close to the Kaggle 768x1344
RATIOS = {"short": "9:16", "long": "16:9"}
ATTEMPTS = 3                              # per scene (each take), then stop and suggest Kaggle
BACKOFF_S = 10                            # 10 s, 20 s, ... between attempts
MAX_WAIT_S = 120                          # cap on Retry-After
TIMEOUT_S = 360                           # the docs suggest 60-360 s for image requests
RETRY_STATUS = {408, 429}                 # plus every 5xx
REF_AREA = 512 * 768                      # portraits are downscaled like generate.py does
BASE_SEED, TAKE_STEP = 1234, 1000         # same seed naming as generate.py
EXIT_AGNES_FAILED = 4


class AgnesError(Exception):
    def __init__(self, msg, status=None, retryable=True, wait=None):
        super().__init__(msg)
        self.status, self.retryable, self.wait = status, retryable, wait


def api_key():
    load_dotenv()
    key = os.environ.get("AGNES_API_KEY", "").strip()
    if not key:
        sys.exit("AGNES_API_KEY is not set. Put AGNES_API_KEY=... in .env (gitignored), "
                 "or render on Kaggle: --backend kaggle")
    return key


def settings():
    return (os.environ.get("AGNES_MODEL", DEFAULT_MODEL), os.environ.get("AGNES_SIZE", DEFAULT_SIZE))


def ref_data_uri(path):
    """A portrait as a JPEG data URI, downscaled to REF_AREA (smaller payload, avoids 413)."""
    import cv2
    img = cv2.imread(path)
    if img is None:
        sys.exit(f"Can't read portrait {path}")
    h, w = img.shape[:2]
    k = (REF_AREA / (w * h)) ** 0.5
    if k < 1:
        img = cv2.resize(img, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()


def ref_prompt(prompt, names, restyled=()):
    """The scene comes FIRST (models weigh the start of a prompt most), then what the reference images are
    for: identity only. Portraits are calm, front-facing, clean and on grey; told to "keep everything", the
    model copies that pose, expression and tidiness into every scene. restyled is kept for the callers
    (variants in other clothes) - the clothes always come from the text now."""
    which = "; ".join(f"image {k + 1} shows the {'first' if k == 0 else 'second'} named person"
                      for k in range(len(names)))
    return (f"{prompt} Character reference images ({which}): use them ONLY for each person's face, hair, skin "
            f"tone and build. Do not copy their pose, framing, expression, grey background or clean clothes - "
            f"pose, expression, clothing, dirt and wear come from the description above.")


def restyled_refs(story, scene, names):
    """Portraits that a variant placeholder in this scene borrows (HEROD_SILVER -> HEROD)."""
    chars = story.get("characters", {})
    return {ref_base(ph, chars) for ph in PLACEHOLDER.findall(scene.get("image_prompt", ""))
            if ph in chars and ref_base(ph, chars) != ph and ref_base(ph, chars) in names}


def _wait_from(headers):
    try:
        return min(float(headers.get("Retry-After")), MAX_WAIT_S)
    except (TypeError, ValueError):
        return None


def call(key, body):
    """One POST to /images/generations -> the image bytes. Raises AgnesError."""
    req = urllib.request.Request(
        f"{os.environ.get('AGNES_BASE_URL', API_BASE).rstrip('/')}/images/generations", data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": "story-pipeline"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            resp = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        retry = e.code in RETRY_STATUS or e.code >= 500
        raise AgnesError(f"HTTP {e.code}: {detail}", e.code, retry, _wait_from(e.headers)) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
        raise AgnesError(f"network error: {getattr(e, 'reason', None) or type(e).__name__}") from None
    except json.JSONDecodeError:
        raise AgnesError("response was not JSON") from None
    item = (resp.get("data") or [{}])[0]
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    if item.get("url"):
        try:
            with urllib.request.urlopen(item["url"], timeout=TIMEOUT_S) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
            raise AgnesError(f"couldn't download the image: {getattr(e, 'reason', e)}") from None
    raise AgnesError(f"no image in response: {json.dumps(resp)[:300]}")


def save_png(raw, path):
    """Whatever format comes back (PNG/JPEG/WebP) is saved as PNG, like the Kaggle renderer."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise AgnesError("the returned image couldn't be decoded")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cv2.imwrite(path, img)
    return img.shape[1], img.shape[0]


def generate(key, body, label):
    """call() with up to ATTEMPTS tries and exponential backoff. Returns (bytes, seconds)."""
    last = None
    for attempt in range(1, ATTEMPTS + 1):
        t = time.time()
        try:
            return call(key, body), time.time() - t
        except AgnesError as e:
            last = e
            print(f"    {label}: attempt {attempt}/{ATTEMPTS} failed - {e}", flush=True)
            if not e.retryable:
                break
            if attempt < ATTEMPTS:
                wait = e.wait if e.wait is not None else BACKOFF_S * 2 ** (attempt - 1)
                print(f"    waiting {wait:.0f} s", flush=True)
                time.sleep(wait)
    raise last


def give_up(sid, scene_id, err, done):
    hint = ""
    if err.status in (401, 403):
        hint = "  (401/403: check AGNES_API_KEY and that the key has image-model access)\n"
    elif err.status in (400, 413, 422):
        hint = "  (the request itself was refused - the prompt or a reference image may be the problem)\n"
    kept = f"  Scenes finished in this run are kept: {done}\n" if done else ""
    print(f"\nAgnes failed on {sid} scene {scene_id} after {ATTEMPTS if err.retryable else 1} "
          f"attempt(s): {err}\n{hint}{kept}"
          f"  Try again later (finished scenes are skipped), or render it on the Kaggle GPU instead:\n"
          f"    python make_images.py {sid} --backend kaggle --only {scene_id}\n"
          f"  Nothing was switched to Kaggle automatically.", file=sys.stderr)
    sys.exit(EXIT_AGNES_FAILED)


def record(sid, story, rendered_now, entries):
    """images/<sid>/story.json: rendered scenes as they are now, the others as last rendered
    (like make_images.download), plus their entries in images/manifest.json (merged by scene id)."""
    out_dir = os.path.join(IMAGES_DIR, sid)
    rec = os.path.join(out_dir, "story.json")
    new = json.loads(json.dumps(story))
    if os.path.exists(rec):
        old = {s["id"]: s for s in json.load(open(rec))["scenes"]}
        new["scenes"] = [s if s["id"] in rendered_now else old.get(s["id"], s) for s in new["scenes"]]
    for s in new["scenes"]:     # the prompt each image was drawn from, characters filled in (scenes_to_render)
        if s["id"] in rendered_now:
            s["rendered_prompt"] = filled_prompt(s, story)
    json.dump(new, open(rec, "w"), indent=2, ensure_ascii=False)
    mpath = os.path.join(IMAGES_DIR, "manifest.json")
    manifest = json.load(open(mpath)) if os.path.exists(mpath) else {}
    by_id = {e["id"]: e for e in manifest.get(sid, [])}
    by_id.update({e["id"]: e for e in entries})
    manifest[sid] = [by_id[i] for i in sorted(by_id)]
    json.dump(manifest, open(mpath, "w"), indent=2, ensure_ascii=False)


def render_story(sid, key, only=None, takes=1):
    story = json.load(open(os.path.join(SCENES_DIR, f"{sid}.json")))
    channel = load_channel(story["channel"])
    model, size = settings()
    ratio = RATIOS[story.get("format", channel.get("format", "short"))]
    style = story.get("style", channel["style"])
    ids = [s["id"] for s in story["scenes"]]
    if only:
        bad = sorted(set(only) - set(ids))
        if bad:
            sys.exit(f"{sid} has no scene(s) {bad}")
        todo = sorted(only)
    elif takes > 1:
        todo = ids                                   # asked for takes: every scene, like Kaggle
    else:
        need = scenes_to_render(story)
        todo = ids if need is None else need
    if not todo:
        print(f"{sid}: all {len(ids)} scenes already rendered and current - nothing to do "
              f"(--only 3,5 forces a re-render)")
        return
    refs_on = uses_references(story, channel)
    if refs_on:
        missing, _ = ref_problems(story, channel)
        if missing:
            print(f"  NOTE {sid}: no portrait for {', '.join(missing)} - those characters render without a reference")
    # No negative prompt: Agnes takes none (prompts are written for FLUX.2 klein, which takes none either)
    n_images = sum(max(int(s.get("takes", 1)), takes) for s in story["scenes"] if s["id"] in todo)
    print(f"\n=== {sid} [{story['channel']}, agnes {model}, {size} {ratio}]: scenes {todo} "
          f"({n_images} image(s), Agnes API) ===", flush=True)

    out_dir = os.path.join(IMAGES_DIR, sid)
    chars = {**story.get("characters", {}), **story.get("places", {})}
    done = []
    for s in story["scenes"]:
        if s["id"] not in todo:
            continue
        if s.get("same_image_as"):           # a loop ending: the last scene shows scene 1's picture again
            src = os.path.join(out_dir, f"scene_{int(s['same_image_as']):02d}.png")
            if os.path.exists(src):
                import shutil
                shutil.copy(src, os.path.join(out_dir, f"scene_{s['id']:02d}.png"))
                done.append(s["id"])
                record(sid, story, set(done), [{"id": s["id"], "file": f"scene_{s['id']:02d}.png",
                                                "backend": "copy", "same_image_as": s["same_image_as"]}])
                print(f"  scene_{s['id']:02d}.png = scene {s['same_image_as']}'s picture (loop)", flush=True)
                continue
        seed = s.get("seed", BASE_SEED + s["id"])
        prompt = f"{filled_prompt(s, story)}. {style}."
        names = scene_refs(story, channel, s) if refs_on else []
        if names:
            prompt = ref_prompt(prompt, names, restyled_refs(story, s, names))
        extra = {"response_format": "b64_json"}
        if names:
            extra["image"] = [ref_data_uri(ref_path(channel["name"], n)) for n in names]
        body = {"model": model, "prompt": prompt, "size": size, "ratio": ratio, "extra_body": extra}
        name = f"scene_{s['id']:02d}.png"
        n = max(int(s.get("takes", 1)), takes)
        seconds = 0.0
        for k in range(n):
            take_seed = seed + k * TAKE_STEP
            label = f"{name}{f' take {k + 1}/{n}' if n > 1 else ''}"
            try:
                raw, secs = generate(key, body, label)
                if k == 0:
                    wh = save_png(raw, os.path.join(out_dir, name))
                if n > 1:
                    wh = save_png(raw, os.path.join(out_dir, "takes", f"scene_{s['id']:02d}_s{take_seed}.png"))
            except AgnesError as e:
                give_up(sid, s["id"], e, done)
            seconds += secs
            print(f"  saved {label} ({wh[0]}x{wh[1]}, {secs:.0f}s"
                  f"{', refs ' + '+'.join(names) if names else ''})", flush=True)
        entry = {"id": s["id"], "file": name, "seed": seed, "model": model, "backend": "agnes",
                 "prompt": prompt, "refs": [f"ref__{channel['name']}__{n_}.png" for n_ in names],
                 "takes": [seed + k * TAKE_STEP for k in range(n)], "seconds": round(seconds, 1),
                 "size": size, "ratio": ratio}
        done.append(s["id"])
        record(sid, story, set(done), [entry])       # after every scene: a failure keeps the rest
        if n > 1:
            print(f"  {sid} scene {s['id']}: {n} takes in images/{sid}/takes/ - "
                  f"choose with: python pick.py {sid} {s['id']} <seed>")
    print(f"{sid}: rendered scenes {done} on Agnes")


def run(story_ids, only=None, takes=1):
    key = api_key()
    for sid in story_ids:
        render_story(sid, key, only, takes)
    print(f"\nImages saved in {IMAGES_DIR}")
