"""Shared helpers for the laptop stages: channel profiles, story loading/validation, ffmpeg."""
import glob, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCENES_DIR = os.path.join(HERE, "scenes")
IMAGES_DIR = os.path.join(HERE, "images")
CHANNELS_DIR = os.path.join(HERE, "channels")

SCENE_LEAD_IN, SCENE_TAIL = 0.35, 0.65   # silence before/after each scene's narration (s)
STATUSES = ("draft", "approved")
FORMATS = ("short", "long")
CHAR_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
STORY_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def load_dotenv(path=os.path.join(HERE, ".env")):
    """Read KEY=VALUE lines from .env into os.environ (never overrides what's already set).
    .env is gitignored - keys live there, never in code."""
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.removeprefix("export ").split("=", 1)
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        os.environ.setdefault(key, val)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"Command failed:\n{' '.join(cmd)}\n\n{r.stderr[-3000:]}")
    return r.stdout


def duration(path):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=nw=1:nk=1", path]).strip())


# ---------- Channels ----------
def channel_names():
    return sorted(os.path.splitext(os.path.basename(p))[0]
                  for p in glob.glob(os.path.join(CHANNELS_DIR, "*.json")))


def load_channel(name):
    path = os.path.join(CHANNELS_DIR, f"{name}.json")
    if not os.path.exists(path):
        sys.exit(f"Unknown channel '{name}'. Available: {', '.join(channel_names()) or 'none'} "
                 f"(profiles live in channels/<name>.json)")
    return json.load(open(path))


def story_setting(story, channel, key, default=None):
    """Story-level override wins, then the channel profile, then the default."""
    return story.get(key, channel.get(key, default))


def story_voice(story, channel):
    """(engine, voice id, speed, lang) - story "voice"/"speed" override the profile."""
    v = dict(channel.get("voice", {}))
    if "voice" in story:
        v["id"] = story["voice"]
        v.pop("lang", None)          # profile lang may not fit the overriding voice
    if "speed" in story:
        v["speed"] = story["speed"]
    vid = v.get("id", "bm_george")
    lang = v.get("lang") or ("en-gb" if vid.startswith("b") else "en-us")
    return v.get("engine", "kokoro"), vid, float(v.get("speed", 1.0)), lang


# ---------- Story validation ----------
def _norm(text):
    """Lower-case words only - for comparing quotes regardless of punctuation/spacing."""
    return " ".join(re.findall(r"[a-z0-9']+", text.lower().replace("’", "'")))


def validate_story(story, source_text=None):
    """Return a list of problems (empty = valid). source_text, if given, is the passage
    the story retells: every quote must appear in it word for word."""
    errs = []
    if not isinstance(story, dict):
        return ["story must be a JSON object"]
    for k, typ in (("story", str), ("channel", str), ("title", str), ("status", str),
                   ("characters", dict), ("scenes", list)):
        if not isinstance(story.get(k), typ):
            errs.append(f"'{k}' is missing or not a {typ.__name__}")
    if errs:
        return errs

    if not STORY_ID.match(story["story"]):
        errs.append(f"'story' id '{story['story']}' must be lower-case letters, digits, _ or -")
    if story["status"] not in STATUSES:
        errs.append(f"'status' must be one of {STATUSES}")
    if story["channel"] not in channel_names():
        return errs + [f"channel '{story['channel']}' has no profile in channels/"]
    channel = json.load(open(os.path.join(CHANNELS_DIR, f"{story['channel']}.json")))
    if story_setting(story, channel, "format", "short") not in FORMATS:
        errs.append(f"'format' must be one of {FORMATS}")

    chars = story["characters"]
    for name, desc in chars.items():
        if not CHAR_NAME.match(name):
            errs.append(f"character name '{name}' must be UPPER_SNAKE_CASE")
        if not isinstance(desc, str) or not desc.strip():
            errs.append(f"character '{name}' needs a visual description")
    places = story.get("places", {})
    if not isinstance(places, dict):
        errs.append("'places' must be an object of NAME: description")
        places = {}
    for name, desc in places.items():
        if not CHAR_NAME.match(name):
            errs.append(f"place name '{name}' must be UPPER_SNAKE_CASE")
        if not isinstance(desc, str) or not desc.strip():
            errs.append(f"place '{name}' needs a visual description")
        if name in chars:
            errs.append(f"'{name}' is both a character and a place - rename one")

    if not story["scenes"]:
        errs.append("'scenes' is empty")
    ids, quotes = set(), 0
    allowed_tr = [t.upper() for t in channel.get("quote_translations", [])]
    for n, s in enumerate(story["scenes"], 1):
        where = f"scene {s.get('id', f'#{n}')}"
        if not isinstance(s, dict):
            errs.append(f"{where}: must be an object")
            continue
        if not isinstance(s.get("id"), int):
            errs.append(f"{where}: 'id' must be an integer")
        elif s["id"] in ids:
            errs.append(f"{where}: duplicate id")
        else:
            ids.add(s["id"])
        for k in ("narration", "image_prompt"):
            if not isinstance(s.get(k), str) or not s[k].strip():
                errs.append(f"{where}: '{k}' is missing or empty")
        if not isinstance(s.get("refs", []), list):
            errs.append(f"{where}: 'refs' must be a list")
        if "negative" in s and not isinstance(s["negative"], str):
            errs.append(f"{where}: 'negative' must be a string")
        if "seed" in s and not isinstance(s["seed"], int):
            errs.append(f"{where}: 'seed' must be an integer")
        if "takes" in s and not (isinstance(s["takes"], int) and 1 <= s["takes"] <= 6):
            errs.append(f"{where}: 'takes' must be an integer 1-6")
        if isinstance(s.get("narration"), str) and PLACEHOLDER.search(s["narration"]):
            errs.append(f"{where}: narration contains a {{PLACEHOLDER}} - those are for image prompts only")
        for ph in PLACEHOLDER.findall(s.get("image_prompt") or ""):
            if ph not in chars and ph not in places:
                errs.append(f"{where}: image_prompt uses {{{ph}}} but no such character or place is defined")

        q = s.get("quote")
        # Words in quotation marks are presented as the source's own words, so they must be a
        # recorded (and therefore checked) quote - a paraphrase in quote marks misquotes the source.
        qtext = _norm(q["text"]) if isinstance(q, dict) and isinstance(q.get("text"), str) else ""
        # “double”, "straight" and ‘single’ quotes (’ alone is usually an apostrophe, so it only
        # closes a quote that ‘ opened and that ends at punctuation or a space)
        spans = re.findall(r"“([^”]+)”|\"([^\"]+)\"|‘(.+?)’(?=[\s.,;:!?)]|$)", s.get("narration") or "")
        for span in spans:
            span = (next(x for x in span if x),) * 2
            said = _norm(span[0] or span[1])
            if said and not (qtext and (said in qtext or qtext in said)):
                errs.append(f"{where}: narration has words in quotation marks that aren't a recorded "
                            f"quote (\"{(span[0] or span[1])[:60]}\") - quote the source exactly and "
                            f"fill 'quote', or paraphrase WITHOUT quotation marks")
        if q is None:
            continue
        quotes += 1
        if not (isinstance(q, dict) and all(isinstance(q.get(k), str) and q[k].strip()
                                            for k in ("text", "ref", "translation"))):
            errs.append(f"{where}: 'quote' needs non-empty text, ref and translation")
            continue
        if q["translation"].upper() not in allowed_tr:
            errs.append(f"{where}: quote translation {q['translation']} not allowed on this channel "
                        f"(allowed: {', '.join(allowed_tr) or 'none'})")
        narr = s.get("narration") or ""
        if _norm(q["text"]) not in _norm(narr):
            errs.append(f"{where}: quote text does not appear in the narration")
        elif not re.search(r"[\"“”]", narr):
            errs.append(f"{where}: quoted text must be inside quotation marks in the narration")
        if source_text is not None and _norm(q["text"]) not in _norm(source_text):
            errs.append(f"{where}: quote is not word-for-word from the source passage: \"{q['text']}\"")
    if "image_model" in story and story["image_model"] not in IMAGE_MODELS:
        errs.append(f"'image_model' must be one of {IMAGE_MODELS}")
    if channel.get("image_model", "sdxl") not in IMAGE_MODELS:
        errs.append(f"channel '{channel['name']}' has unknown image_model '{channel.get('image_model')}'")
    mo = story.get("motion")
    if mo is not None:
        known = {"parallax": bool, "strength": (int, float), "zoom": (int, float), "transition": str,
                 "transition_s": (int, float), "fade_in": (int, float), "fade_out": (int, float)}
        if not isinstance(mo, dict):
            errs.append("'motion' must be an object")
        else:
            for k, v in mo.items():
                if k not in known:
                    errs.append(f"motion: unknown setting '{k}' (known: {', '.join(known)})")
                elif not isinstance(v, known[k]) or (known[k] is not bool and isinstance(v, bool)):
                    errs.append(f"motion: '{k}' has the wrong type")
    for sc in story["scenes"]:
        if isinstance(sc, dict) and sc.get("move") not in (None, "zoom_in", "zoom_out", "pan_left", "pan_right"):
            errs.append(f"scene {sc.get('id')}: 'move' must be zoom_in, zoom_out, pan_left or pan_right")
        if isinstance(sc, dict) and "animate" in sc and not (
                sc["animate"] is False or (isinstance(sc["animate"], str) and sc["animate"].strip())):
            errs.append(f"scene {sc.get('id')}: 'animate' must be a motion description or false")
    errs += video_problems(story.get("video"), "video")
    errs += video_problems(channel.get("video"), f"channel '{channel['name']}' video")
    m = story.get("music")
    if m is not None:
        if not isinstance(m, dict):
            errs.append("'music' must be an object")
        else:
            known = {"track": str, "mood": str, "pick": str, "volume_db": (int, float), "start": (int, float),
                     "fade_in": (int, float), "fade_out": (int, float), "duck": bool}
            for k, v in m.items():
                if k not in known:
                    errs.append(f"music: unknown setting '{k}' (known: {', '.join(known)})")
                elif not isinstance(v, known[k]) or (known[k] is not bool and isinstance(v, bool)):
                    errs.append(f"music: '{k}' has the wrong type")
            if m.get("pick") not in (None, "rotate", "first"):
                errs.append("music: 'pick' must be 'rotate' or 'first'")
    max_q = int(channel.get("max_quotes", 0))
    if quotes > max_q:
        errs.append(f"{quotes} quotes, but channel '{channel['name']}' allows at most {max_q}")
    return errs


# ---------- Image models and prompt checks ----------
IMAGE_MODELS = ("sdxl", "flux2-klein")
# Per model: max characters named in one image, max character-description length (CLIP tokens),
# whether the 75-CLIP-token window applies, whether negative prompts work.
MODEL_RULES = {
    "sdxl":        {"max_chars": 1, "char_max_tokens": 20, "clip_window": True,  "negatives": True},
    "flux2-klein": {"max_chars": 2, "char_max_tokens": 40, "clip_window": False, "negatives": False},
}
CHAR_MAX_TOKENS = MODEL_RULES["sdxl"]["char_max_tokens"]
# Shots image models often get wrong, and how to write them (sent with every draft). Shots like
# these are flagged "difficult" and rendered DIFFICULT_TAKES times so a human can pick (pick.py).
HARD_SHOTS = [
    "People INSIDE something (fire, water, smoke, a pit, a cave, a furnace): describe the inside and "
    "fill the frame with it (\"flames on every side, rising around their legs and bodies\"). Never "
    "use a place whose description is the OUTSIDE of that thing - the model will draw the outside "
    "with the people standing in front of it. Give the inside its own places entry if it recurs.",
    "More than two people where the number matters: say the exact number and tell them apart by a "
    "named colour each. Leave out extras (guards, servants) unless the moment needs them; if kept, "
    "make them look nothing like the named people (armour, spears) and put them at the frame's edge.",
    "Something seen THROUGH an opening (a door, a window, a furnace mouth): the model often puts the "
    "subject outside the opening instead. Prefer a shot from inside.",
    "Hands doing something precise, or people touching (binding, embracing, holding a small object). "
    "A character whose description holds a prop (a staff, a crook) AND gestures in the shot often gets a "
    "third hand: say which hand does what (\"right arm stretched out, left hand gripping the crook\").",
    "Light sources and objects in old settings: name the period item exactly (\"a small clay oil lamp in "
    "a wall niche\", \"a burning torch\"). A bare \"lamp\" or \"light\" can come out as a modern bulb.",
]
DIFFICULT_TAKES = 3
FLUX_MAX_WORDS = 300         # FLUX.2 reads 512 tokens; keep well inside it
NOT_DRAWABLE = ("thinking", "thinks", "remembers", "remembering", "realizes", "realising", "realizing",
                "decides", "plans", "planning", "intends", "hopes", "wonders", "feels", "imagines",
                "symbolizing", "symbolising", "representing", "meanwhile", "later", "years pass")


def full_prompt(scene, story, channel):
    """The positive prompt exactly as generate.py sends it."""
    return f"{filled_prompt(scene, story)}, {story.get('style', channel['style'])}"


def full_negative(scene, story, channel):
    neg = story.get("negative", channel["negative"])
    return f"{neg}, {scene['negative']}" if scene.get("negative") else neg


def image_model(story, channel):
    """The image model for a story: story override, else the channel profile, else sdxl."""
    return story.get("image_model") or channel.get("image_model", "sdxl")


def _spoken(name):
    return name.replace("_", " ").title()


def name_key(word, names):
    """The placeholder name that a plain-word name ("David", "Goliath") refers to."""
    return next((n for n in names if _spoken(n) == word or _spoken(n.split("_")[0]) == word), word.upper())


def bare_names(prompt, characters, places=()):
    """Character/place names written as ordinary words ("David", "Palace Hall") outside their {NAME}
    placeholders. Characters also match on their first word ("Goliath" for GOLIATH_FALLEN,
    "Reuben" for REUBEN_OLD) unless it is an ordinary word ("NEW_KING" is not "New")."""
    text = PLACEHOLDER.sub(" ", prompt)
    words = {_spoken(n) for n in (*characters, *places)}
    words |= {_spoken(n.split("_")[0]) for n in characters
              if "_" in n and n.split("_")[0] not in GENERIC_WORDS and len(n.split("_")[0]) > 2}
    return sorted(w for w in words if re.search(rf"\b{re.escape(w)}\b", text))


# First words of multi-word character names that are ordinary words, not names
GENERIC_WORDS = {"THE", "OLD", "YOUNG", "NEW", "LITTLE", "GREAT", "HIGH", "TWO", "THREE", "FOUR", "FIVE",
                 "KING", "QUEEN", "PRINCE", "PRINCESS", "BABY", "BOY", "GIRL", "MAN", "WOMAN", "CHILD",
                 "DARK", "PALE", "TALL", "SMALL", "BIG", "ROYAL", "HOLY", "EVIL", "FIRST", "SECOND", "LAST",
                 "HEBREW", "EGYPTIAN", "PHARAOH", "PHARAOHS", "ROYAL"}


def image_problems(story, channel, new_characters=None):
    """Problems that make images worse, for the story's image model. On SDXL, prompts past 75
    CLIP tokens are silently cut - and the channel style, which goes last, is what gets lost.
    `new_characters`: names whose description length should be enforced (default: all)."""
    import clip_tokens as ct
    model = image_model(story, channel)
    rules = MODEL_RULES.get(model, MODEL_RULES["sdxl"])
    errs = []
    chars = story.get("characters", {})
    for name in (chars if new_characters is None else new_characters):
        if name in chars and ct.count(chars[name]) > rules["char_max_tokens"]:
            errs.append(f"character {name}: description is {ct.count(chars[name])} CLIP tokens, max "
                        f"{rules['char_max_tokens']} - keep only the most distinctive visual tags")
    for s in story.get("scenes", []):
        where = f"scene {s.get('id')}"
        prompt = s.get("image_prompt") or ""
        used = [u for u in PLACEHOLDER.findall(prompt) if u in chars]   # places don't count
        bare = [n for n in {**chars, **story.get("places", {})} if re.search(rf"(?<![{{\w]){re.escape(n)}(?![}}\w])", prompt)]
        if bare:
            errs.append(f"{where}: image prompt names {', '.join(bare)} without braces - write "
                        f"{{{bare[0]}}} so its description is filled in")
        written = bare_names(prompt, chars, story.get("places", {}))
        if written:
            errs.append(f"{where}: name {', '.join(repr(w) for w in written)} written as a plain word - use "
                        f"{{{name_key(written[0], {**chars, **story.get('places', {})})}}} or a generic description")
        if len(used) > rules["max_chars"]:
            errs.append(f"{where}: image shows {len(used)} named characters ({', '.join(used)}) - {model} "
                        f"blends faces past {rules['max_chars']}; describe the others generically")
        bad = [w for w in NOT_DRAWABLE if re.search(rf"\b{w}\b", prompt.lower())]
        if bad:
            errs.append(f"{where}: image prompt uses {', '.join(bad)} - a camera can't see that; "
                        f"describe the visible pose/action instead")
        if not rules["clip_window"]:
            words = len(full_prompt(s, story, channel).split())
            if words > FLUX_MAX_WORDS:
                errs.append(f"{where}: prompt + style is {words} words, keep it under {FLUX_MAX_WORDS}")
            continue
        n = ct.count(full_prompt(s, story, channel))
        if n > ct.MAX_TOKENS:
            costs = ", ".join(f"{{{u}}}={ct.count(chars.get(u, ''))}" for u in used)
            errs.append(f"{where}: prompt + style is {n} CLIP tokens, limit {ct.MAX_TOKENS} - cut "
                        f"{n - ct.MAX_TOKENS} tokens from the shot (characters cost {costs or 'nothing'})")
        nn = ct.count(full_negative(s, story, channel))
        if nn > ct.MAX_TOKENS:
            errs.append(f"{where}: negative prompt is {nn} CLIP tokens, limit {ct.MAX_TOKENS} - shorten 'avoid'")
    return errs


# ---------- Video clips (image-to-video on Kaggle, see kaggle_video/animate.py) ----------
VIDEO_MODELS = ("wan22-5b",)
VIDEO_FILLS = ("pingpong", "hold", "slow")
# Wan2.2 TI2V-5B: sides must be multiples of 32, frames 4k+1, trained at 24 fps.
# 480x832 / 81 frames (3.4 s) is the T4-friendly size; its native 704x1280 is ~4x the GPU time.
VIDEO_DEFAULTS = {
    "model": "wan22-5b",
    "width": 480, "height": 832,          # for "short"; swapped for "long"
    "frames": 81, "fps": 24,
    "steps": 20, "guidance": 5.0,
    "guidance_until": 0.5,                # guidance (2 passes/step) only for this fraction of steps
    "prompt": "gentle, slow, subtle natural movement, static camera",
    "negative": "fast motion, camera shake, zoom, cuts, morphing, distorted faces, extra limbs, "
                "flicker, text, watermark, blurry, low quality, static frozen picture",
    "fill": "pingpong",                   # clip shorter than the scene: pingpong | hold | slow
    "speed": 1.0,                         # clip playback rate in the video (0.5 = half speed)
}
VIDEO_TYPES = {"model": str, "width": int, "height": int, "frames": int, "fps": int, "steps": int,
               "guidance": (int, float), "guidance_until": (int, float), "prompt": str, "negative": str, "fill": str,
               "speed": (int, float)}
# Settings that change the clip itself (a clip made with other values is out of date)
VIDEO_RENDER_KEYS = ("model", "width", "height", "frames", "fps", "steps", "guidance", "guidance_until")


def video_problems(v, where):
    if v is None:
        return []
    if not isinstance(v, dict):
        return [f"'{where}' must be an object"]
    errs = []
    for k, val in v.items():
        if k not in VIDEO_TYPES:
            errs.append(f"{where}: unknown setting '{k}' (known: {', '.join(VIDEO_TYPES)})")
        elif not isinstance(val, VIDEO_TYPES[k]) or isinstance(val, bool):
            errs.append(f"{where}: '{k}' has the wrong type")
    if v.get("model", VIDEO_MODELS[0]) not in VIDEO_MODELS:
        errs.append(f"{where}: 'model' must be one of {VIDEO_MODELS}")
    if v.get("fill", "pingpong") not in VIDEO_FILLS:
        errs.append(f"{where}: 'fill' must be one of {VIDEO_FILLS}")
    for k in ("width", "height"):
        if isinstance(v.get(k), int) and v[k] % 32:
            errs.append(f"{where}: '{k}' must be a multiple of 32")
    gu = v.get("guidance_until")
    if isinstance(gu, (int, float)) and not isinstance(gu, bool) and not 0 < gu <= 1:
        errs.append(f"{where}: 'guidance_until' must be between 0 and 1 (1 = every step)")
    if isinstance(v.get("frames"), int) and (v["frames"] < 5 or (v["frames"] - 1) % 4):
        errs.append(f"{where}: 'frames' must be 4k+1 (49, 81, 121...)")
    return errs


def video_settings(story, channel):
    """Clip settings: defaults < channel "video" < story "video". Width/height swap for "long"."""
    v = dict(VIDEO_DEFAULTS)
    for layer in (channel.get("video"), story.get("video")):
        if layer:
            v.update({k: val for k, val in layer.items() if k in VIDEO_TYPES})
    if story_setting(story, channel, "format", "short") == "long" and v["width"] < v["height"]:
        v["width"], v["height"] = v["height"], v["width"]
    return v


def clip_prompt(scene, story, channel, video):
    """What the video model is asked for: the picture's content, the scene's own motion
    (its "animate" text), the channel's motion style, then the channel's look."""
    parts = [filled_prompt(scene, story).rstrip(". ")]
    if isinstance(scene.get("animate"), str):
        parts.append(scene["animate"].strip().rstrip("."))
    parts += [video["prompt"].rstrip("."), story.get("style", channel["style"]).rstrip(".")]
    return ". ".join(p for p in parts if p) + "."


def file_sha(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


# ---------- Stories ----------
def story_dirs(names):
    """images/<story>/ folders that have been generated, optionally filtered by name."""
    dirs = sorted(os.path.dirname(p) for p in glob.glob(os.path.join(IMAGES_DIR, "*", "story.json")))
    if names:
        dirs = [d for d in dirs if os.path.basename(d) in names]
    if not dirs:
        sys.exit("No stories found in images/ - run python run_kaggle.py first")
    return dirs


def load_story(story_dir):
    """(story, channel). The story as it is NOW in scenes/ (so narration edits don't need a
    GPU re-run), falling back to the copy saved next to the images. Warns if images are stale."""
    sid = os.path.basename(story_dir)
    rendered = json.load(open(os.path.join(story_dir, "story.json")))
    src = os.path.join(SCENES_DIR, f"{sid}.json")
    story = json.load(open(src)) if os.path.exists(src) else rendered
    if "channel" not in story:
        sys.exit(f"{sid}: story has no 'channel' - add e.g. \"channel\": \"bible\"")
    channel = load_channel(story["channel"])
    if story.get("status") != "approved":
        print(f"  NOTE: {sid} is still a DRAFT - review it and set \"status\": \"approved\"")
    old = {s["id"]: (filled_prompt(s, rendered), s.get("seed")) for s in rendered["scenes"]}
    stale = [s["id"] for s in story["scenes"]
             if old.get(s["id"]) != (filled_prompt(s, story), s.get("seed"))]
    if stale:
        print(f"  NOTE: image prompts for scenes {stale} in scenes/{sid}.json changed since the "
              f"images were made. Run python run_kaggle.py to refresh them.")
    return story, channel


def filled_prompt(scene, story):
    """The scene part of the prompt exactly as generate.py builds it (placeholders replaced)."""
    text = scene.get("image_prompt", "")
    for name, desc in {**story.get("characters", {}), **story.get("places", {})}.items():
        text = text.replace("{" + name + "}", desc)
    return text
