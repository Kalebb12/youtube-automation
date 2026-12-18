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
# Ambient effects the video adds inside a scene (motion.py): type -> what it is for (fed to the drafter)
EFFECTS = {
    "sway": "trees, palms, grass, crops, reeds: a slow side-to-side sway",
    "wave": "loose cloth not worn by anyone - banners, flags, sails, tent flaps, curtains: a ripple",
    "water": "water surfaces - a river, sea, well water, a pool: ripples and a shimmer of light",
    "fire": "fire - flames, a torch, a campfire, a lamp, an altar fire, a furnace: flicker and heat haze",
    "smoke": "smoke, mist, dust clouds, incense: a slow drifting haze",
    "drift": "clouds in the sky: a slow sideways drift",
    "slither": "snakes, serpents, dragons' coiled bodies: a slow wave travelling along the body",
    "glow": "a light source or beam - sunbeams, a glowing lamp, a bright window: a slow pulse of light",
}
MAX_EFFECTS = 2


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


def scene_pads(story, channel):
    """(lead_in, tail): silence before/after each scene's narration. The profile's (or story's) "pacing"
    {"lead_in", "tail"} overrides SCENE_LEAD_IN/SCENE_TAIL - fast cuts need short gaps."""
    p = story_setting(story, channel, "pacing", {}) or {}
    return float(p.get("lead_in", SCENE_LEAD_IN)), float(p.get("tail", SCENE_TAIL))


def continues(narration):
    """True if a scene's narration stops mid-sentence (ends on a comma, colon, dash or a bare word), so the
    statement carries on into the next scene."""
    t = (narration or "").rstrip().rstrip("\"'\u201d\u2019)] ")
    return bool(t) and t[-1] not in ".!?\u2026"


def scene_pads_each(story, channel):
    """{scene id: (lead_in, tail)}: scene_pads, except where one statement runs across a scene change - there the
    tail of the first scene and the lead-in of the next are 0, so the voice flows on with only its own short breath
    (the TTS leaves ~0.1 s at each end) instead of stopping for a full scene gap."""
    lead, tail = scene_pads(story, channel)
    sc = story["scenes"]
    out = {}
    for i, s in enumerate(sc):
        joined_prev = i > 0 and continues(sc[i - 1].get("narration"))
        joined_next = i < len(sc) - 1 and continues(s.get("narration"))
        out[s["id"]] = (0.0 if joined_prev else lead, 0.0 if joined_next else tail)
    return out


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


# ---------- Names for the voice: which need a "pronounce" entry, and the drafters' respellings ----------
DICT_FILES = ["/usr/share/dict/words", "/usr/share/dict/american-english", "/usr/share/dict/british-english"]
_dict = None
def english_words():
    """Lower-cased dictionary words, or None when the system has no word list."""
    global _dict
    if _dict is None:
        _dict = set()
        for f in DICT_FILES:
            if os.path.exists(f):
                _dict |= {w.strip().lower() for w in open(f, encoding="utf-8", errors="ignore")}
    return _dict or None


def unchecked_names(story, pronounce):
    """Capitalised words that aren't English dictionary words and aren't in "pronounce" yet:
    espeak would only be guessing at them. {name: first scene id}."""
    words = english_words()
    if words is None:
        return {}
    known = {w.lower() for w in pronounce}
    found = {}
    for s in story["scenes"]:
        for w in re.findall(r"[A-Z][A-Za-z]+(?:-[A-Z][A-Za-z]+)*", s.get("narration", "")):
            lw = w.lower()
            if lw in known or lw in words or any(lw.endswith(e) and lw[:-len(e)] in words for e in ("s", "es")):
                continue
            found.setdefault(w, s["id"])
    return found


# What the LLM drafters return for names (script.py and the story engine): plain-English respellings.
# Lower case on purpose: Kokoro spells out capitals letter by letter ("POO-rah" -> "P. O. O. rah").
PRONOUNCE_SCHEMA = {"type": "array", "description": "how the narrator says every unusual name in the narration",
                    "items": {"type": "object", "properties": {
                        "name": {"type": "string", "description": "the name exactly as written in the narration"},
                        "say": {"type": "string", "description": "plain-English respelling: lower-case syllables "
                                                                 "joined by hyphens, e.g. poo-rah"}},
                        "required": ["name", "say"]}}
# Cold open (2026-12-12, user: "put the craziest part of the story first and then explain it later"). Used by both
# drafters' prompts and the story engine's beat sheet; the engine also checks the hook's loop is answered after the rewind.
COLD_OPEN_RULES = [
    "Open on the CRAZIEST moment of the whole story - the strangest, most shocking or most impossible-sounding thing "
    "that happens (usually the climax or the outcome, not the beginning) - told vividly in the present, with NO "
    "explanation: the listener should think 'wait, what? how?'. If this story type's rules fix the first line (a "
    "myth, a question), say that first line as its most startling version.",
    "Then rewind with a clear signpost (\"But to understand how a man ends up there, go back ...\") and tell the story "
    "in its real order, planting every setup, until it reaches that moment again - now it lands with full meaning, "
    "and the explanation is the payoff. Never explain the opening moment before the story gets back to it.",
]
# Told to someone who has never heard the story (2026-12-06: a hand-written short read like a summary for people who
# already knew it - the cuts to fit the word budget had taken the setups and kept the events). Used by both drafters'
# prompts and the story engine's source critic. Generic on purpose: niche examples belong in the profile.
NEWCOMER_RULES = [
    "Tell it to someone who has never heard it. Every payoff needs its setup said EARLIER: a promise, plan, warning "
    "or prophecy is told before it comes true, naming the place or person, so the listener recognises the moment it "
    "happens (\"he went exactly where she had said he would\" only lands if we heard her say it).",
    "A twist needs the wrong assumption planted first, said aloud (\"Anyone hearing that would think she meant "
    "herself\") - otherwise the reveal lands as information, not surprise.",
    "Say what a number, object or title means for the people in the story when it first matters (a huge army -> "
    "and their enemies had no weapons at all), so the stakes are felt, not just stated.",
    "Introduce every person before using their name in any form - not even a possessive (\"her song\", \"his "
    "mother's\") before the listener has met them - and bring back a detail from far earlier with a reminder.",
    "Reasons beat events: when over the word budget, cut a whole minor event; never cut the line that explains why "
    "a later moment matters.",
]
NEWCOMER_CRITIC = ("a payoff with no setup: a promise, plan or prophecy that comes true but was never told, a twist "
                   "with no wrong assumption planted before it, a person named (even in a possessive) before being "
                   "introduced, or a number/object the story turns on whose meaning is never said")

PRONOUNCE_RULE = ("pronounce: for EVERY name in the narration that isn't an everyday English word (people, places, "
                  "peoples, books and writers - e.g. Phurah, Harod, Midianites, Josephus), say how an English "
                  "narrator should pronounce it as a plain-English respelling: lower-case syllables joined by "
                  "hyphens, spelled the way an English reader would sound them out (Phurah -> poo-rah, Harod -> "
                  "hay-rod, Joash -> joe-ash, Midianites -> mid-ee-uh-nights). Spell the SOUND, not the letters: an "
                  "ending said like 'nights' is written -nights, never -ites (which is read 'its'). No capitals, "
                  "no accents, no IPA. "
                  "The narration itself keeps the normal spelling.")
RESPELLING = re.compile(r"^[a-z]+(?:[-' ][a-z]+)*$")


def to_pronounce(raw, story, channel):
    """The drafter's [{name, say}] -> the story's {"Name": "respelling"}: only names the voice doesn't know
    (not dictionary words, which espeak already says well, and never over the channel's own human-checked
    entries)."""
    unknown = {w.lower() for w in unchecked_names(story, channel.get("pronounce", {}))}
    out = {}
    for x in raw or []:
        name, say = " ".join(str(x.get("name", "")).split()), " ".join(str(x.get("say", "")).split())
        if name and say and name.lower() in unknown:
            out[name] = say
    return out


def pronounce_problems(story, channel):
    """Drafter errors: a name the voice would stop on (no respelling), or a respelling Kokoro can't read."""
    errs = []
    for name, say in (story.get("pronounce") or {}).items():
        if not RESPELLING.match(say):
            errs.append(f"pronounce \"{name}\": \"{say}\" isn't a plain respelling - lower-case English syllables "
                        f"joined by hyphens only (e.g. \"poo-rah\"), no capitals, accents or IPA")
    missing = unchecked_names(story, {**channel.get("pronounce", {}), **(story.get("pronounce") or {})})
    if missing:
        errs.append("pronounce: give a respelling for every unusual name - missing: "
                    + ", ".join(f"{w} (scene {sid})" for w, sid in missing.items()))
    return errs


# ---------- Characters: "NAME": "description" (v1) or {"desc": "...", "refs": ["characters/x/front.png"]} ----------
GROUP_WORDS = re.compile(r"\b(men|women|people|warriors|soldiers|priests|crowds?|elders|villagers|townspeople|"
                         r"fishermen|shepherds|servants|guards|children|disciples|captives|slaves|sailors|"
                         r"merchants|mourners|pilgrims)\b", re.I)
GROUP_VARIETY = ("no two alike - every one a clearly different individual: different ages, faces, noses, builds and "
                 "heights, different hair and beards (some grey, some black, short and long), clothes in different "
                 "colours, cuts and wear")


def is_group(value):
    """A character that is a group of people ("eleven bearded men...", "Philistine warriors..."), or "group": true."""
    if isinstance(value, dict) and "group" in value:
        return bool(value["group"])
    return bool(GROUP_WORDS.search(value.get("desc", "") if isinstance(value, dict) else str(value or "")))


def char_desc(value):
    """A character's visual description, whichever form the story uses. A group gets GROUP_VARIETY added:
    described like one person ("bearded, rough wool tunic, head cloth"), the image model drew that one man
    cloned across the whole crowd (hidden_philistine_ark, 2026-12-13)."""
    d = value.get("desc", "") if isinstance(value, dict) else value
    if d and is_group(value) and GROUP_VARIETY not in d:
        d = f"{d.rstrip(' .,')}, {GROUP_VARIETY}"
    return d


def char_texts(story):
    """{NAME: description} for every character (both forms)."""
    return {k: char_desc(v) for k, v in (story.get("characters") or {}).items()}


# ---------- Story validation ----------
def _norm(text):
    """Lower-case words only - for comparing quotes regardless of punctuation/spacing."""
    return " ".join(re.findall(r"[a-z0-9']+", text.lower().replace("’", "'")))


def playlist_of(channel, pid):
    """The profile's playlist entry with this id, or None (no id / unknown id)."""
    return next((p for p in channel.get("playlists") or [] if p.get("id") == pid), None) if pid else None


def playlist_for_type(channel, angle_type):
    """The playlist an angle type always belongs to (a playlist's 'angle_types'), or None."""
    return next((p for p in channel.get("playlists") or [] if angle_type in (p.get("angle_types") or [])), None)


def story_cta(channel, playlist=None):
    """The closing call to action: the playlist's own 'cta' if it has one, else the profile's ending.cta."""
    pl = playlist_of(channel, playlist)
    return ((pl or {}).get("cta") or (channel.get("ending") or {}).get("cta") or "").strip()


def ending_rules(channel, playlist=None):
    """The profile's 'ending' block as prompt lines: how the last scene closes. The call to action
    (story_cta) is not written by the model; add_cta() appends it word for word."""
    end = channel.get("ending") or {}
    lines = [f"ENDING: {r}" for r in end.get("rules", [])]
    pl = playlist_of(channel, playlist)
    if pl:
        lines.append(f"PLAYLIST: this episode is part of the series \"{pl['title']}\" ({pl.get('desc', '')}). "
                     f"Tell it so it fits the series, and make the closing words leave the viewer wanting the next one.")
    cta = story_cta(channel, playlist)
    if cta:
        lines.append(f"ENDING: Don't write a subscribe / follow line; \"{cta}\" is added after your last "
                     f"line automatically, so your last line must lead into it naturally.")
    return lines


def add_cta(story, channel, tier=None):
    """Append the call to action (story_cta: the story's playlist's, else the profile's) to the last scene's
    narration (and, for engine stories, as a final segment of tier `tier`). Does nothing if there is none
    or the story already ends with it."""
    cta = story_cta(channel, story.get("playlist"))
    if not cta or not story.get("scenes"):
        return story
    last = story["scenes"][-1]
    if _norm(last.get("narration", "")).endswith(_norm(cta)):
        return story
    last["narration"] = (last.get("narration", "").rstrip() + " " + cta).strip()
    if isinstance(last.get("segments"), list):
        last["segments"].append({"text": cta, "tier": tier or "outro"})
    return story


def segment_problems(scene, where):
    """Shape of a scene's "segments" (story engine): [{"text", "tier", "ref"?, "cite"?}], and the
    narration must be exactly the segments read in order. What each tier may say: checks.py."""
    segs, errs = scene["segments"], []
    if not isinstance(segs, list) or not segs:
        return [f"{where}: 'segments' must be a non-empty list"]
    for i, g in enumerate(segs, 1):
        if not (isinstance(g, dict) and isinstance(g.get("text"), str) and g["text"].strip()
                and isinstance(g.get("tier"), str) and g["tier"].strip()):
            errs.append(f"{where}: segment {i} needs non-empty 'text' and 'tier'")
        elif set(g) - {"text", "tier", "ref", "cite"}:
            errs.append(f"{where}: segment {i} has unknown key(s) {sorted(set(g) - {'text', 'tier', 'ref', 'cite'})}")
    if not errs and " ".join(" ".join(g["text"] for g in segs).split()) != " ".join(str(scene.get("narration", "")).split()):
        errs.append(f"{where}: narration must be the segments' text joined in order (edit both together)")
    return errs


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
    for name, val in chars.items():
        if not CHAR_NAME.match(name):
            errs.append(f"character name '{name}' must be UPPER_SNAKE_CASE")
        desc = char_desc(val)
        if not isinstance(desc, str) or not desc.strip():
            errs.append(f"character '{name}' needs a visual description (a string, or {{\"desc\": ...}})")
        if isinstance(val, dict):
            extra = set(val) - {"desc", "refs"}
            if extra:
                errs.append(f"character '{name}': unknown key(s) {sorted(extra)} (allowed: desc, refs)")
            if not (isinstance(val.get("refs", []), list) and all(isinstance(r, str) for r in val.get("refs", []))):
                errs.append(f"character '{name}': 'refs' must be a list of image paths")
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
    if story.get("playlist") and not playlist_of(channel, story["playlist"]):
        errs.append(f"playlist '{story['playlist']}' isn't in the channel's playlists "
                    f"({', '.join(p['id'] for p in channel.get('playlists') or []) or 'none'})")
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
            errs.append(f"{where}: 'refs' must be a list (source references, e.g. \"Genesis 37:3\")")
        if not (isinstance(s.get("image_refs", []), list) and all(isinstance(r, str) for r in s.get("image_refs", []))):
            errs.append(f"{where}: 'image_refs' must be a list of image paths")
        if "segments" in s:
            errs += segment_problems(s, where)
        if "beat" in s and not isinstance(s["beat"], int):
            errs.append(f"{where}: 'beat' must be an integer (the beat number in beats.json)")
        if "era" in s and not (isinstance(s["era"], str) and s["era"].strip()):
            errs.append(f"{where}: 'era' must be a non-empty string")
        if "negative" in s and not isinstance(s["negative"], str):
            errs.append(f"{where}: 'negative' must be a string")
        if "seed" in s and not isinstance(s["seed"], int):
            errs.append(f"{where}: 'seed' must be an integer - leave it out for the default (1234 + id)")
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
    for k in ("series", "passage", "era", "research"):
        if k in story and not (isinstance(story[k], str) and story[k].strip()):
            errs.append(f"'{k}' must be a non-empty string")
    su = story.get("sources_used", [])
    if not (isinstance(su, list) and all(isinstance(x, dict) and isinstance(x.get("tier"), str)
                                         and isinstance(x.get("cite"), str) and x["cite"].strip() for x in su)):
        errs.append("'sources_used' must be a list of {\"tier\": ..., \"cite\": ...}")
    if "image_model" in story and story["image_model"] not in IMAGE_MODELS:
        errs.append(f"'image_model' must be one of {IMAGE_MODELS}")
    if channel.get("image_model", "sdxl") not in IMAGE_MODELS:
        errs.append(f"channel '{channel['name']}' has unknown image_model '{channel.get('image_model')}'")
    mo = story.get("motion")
    if mo is not None:
        known = {"parallax": bool, "strength": (int, float), "zoom": (int, float), "transition": str,
                 "transition_s": (int, float), "fade_in": (int, float), "fade_out": (int, float),
                 "effects": bool, "dust": (int, float)}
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
        if isinstance(sc, dict) and "effects" in sc:
            errs += effect_problems(sc)
        if isinstance(sc, dict) and ("atmos" in sc or "sfx" in sc):
            import atmos
            errs += atmos.problems(sc)
        if isinstance(sc, dict) and sc.get("same_image_as") is not None and \
                sc["same_image_as"] not in [x.get("id") for x in story["scenes"] if x is not sc]:
            errs.append(f"scene {sc.get('id')}: same_image_as {sc['same_image_as']} isn't another scene's id")
        for h in (sc.get("hits") or []) if isinstance(sc, dict) else []:
            if not isinstance(h, dict) or h.get("type") not in ("shake", "flare"):
                errs.append(f"scene {sc.get('id')}: each hit is {{\"type\": \"shake\" or \"flare\", \"word\" or \"at\"}}")
            elif h.get("word") and _norm(h["word"]) not in _norm(sc.get("narration", "")).split():
                errs.append(f"scene {sc.get('id')}: hit word '{h['word']}' isn't spoken in the scene")
    fxs = story.get("sfx")
    if fxs is not None:
        known = {"on": bool, "volume_db": (int, float), "hit_booms": bool, "duck_db": (int, float)}
        if not isinstance(fxs, dict):
            errs.append("'sfx' must be an object")
        else:
            for k, v in fxs.items():
                if k not in known:
                    errs.append(f"sfx: unknown setting '{k}' (known: {', '.join(known)})")
                elif not isinstance(v, known[k]) or (known[k] is not bool and isinstance(v, bool)):
                    errs.append(f"sfx: '{k}' has the wrong type")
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


def effect_problems(scene):
    """Schema of a scene's "effects": [{"type", "target", "strength"?}]."""
    where, fx = f"scene {scene.get('id')}", scene.get("effects")
    if not isinstance(fx, list):
        return [f"{where}: 'effects' must be a list"]
    errs = []
    if len(fx) > MAX_EFFECTS + 1:
        errs.append(f"{where}: at most {MAX_EFFECTS + 1} effects")
    for e in fx:
        if not isinstance(e, dict) or e.get("type") not in EFFECTS:
            errs.append(f"{where}: each effect needs a 'type' from {', '.join(EFFECTS)}")
        elif not (isinstance(e.get("target"), str) and e["target"].strip() and len(e["target"].split()) <= 5):
            errs.append(f"{where}: effect '{e['type']}' needs a 'target' - a short noun phrase (\"campfire\")")
        elif set(e) - {"type", "target", "strength"}:
            errs.append(f"{where}: effect has unknown key(s) {sorted(set(e) - {'type', 'target', 'strength'})}")
        elif "strength" in e and not (isinstance(e["strength"], (int, float)) and not isinstance(e["strength"], bool)
                                      and 0 <= e["strength"] <= 3):
            errs.append(f"{where}: effect 'strength' must be a number 0-3 (1 = default)")
    return errs


def _stem(word):
    word = word.lower()
    for suf in ("es", "s"):
        if len(word) > 4 and word.endswith(suf):
            return word[:-len(suf)]
    return word


def effect_target_problems(story):
    """An effect's target must be something the prompt actually draws: the segmenter looks for it
    by name, so a target the picture doesn't have animates whatever looks closest."""
    errs = []
    for s in story.get("scenes", []):
        prompt = filled_prompt(s, story).lower()
        for e in s.get("effects") or []:
            words = [_stem(w) for w in re.findall(r"[a-zA-Z]+", str(e.get("target", ""))) if len(w) > 2]
            if words and not any(w in prompt for w in words):
                errs.append(f"scene {s.get('id')}: effect target \"{e['target']}\" isn't in the image prompt - "
                            f"use the shot's own word for a thing it shows, or drop the effect")
    return errs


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
    chars = char_texts(story)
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
        twice = sorted({u for u in used if used.count(u) > 1})
        if twice:
            errs.append(f"{where}: {', '.join('{' + u + '}' for u in twice)} appears more than once in the image "
                        f"prompt, so the description is pasted in twice - write each placeholder once, then "
                        f"'he'/'she'/'the man'")
        used = list(dict.fromkeys(used))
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
    return errs + effect_target_problems(story)


# ---------- Character reference images (FLUX.2 klein) ----------
REFS_DIR = os.path.join(HERE, "refs")
REF_MODELS = ("flux2-klein",)      # models that take reference images


# Suffixes that change a body state or clothing, not the person: those variants share the base
# portrait. Anything else (MOSES_BABY, PHARAOH_DAUGHTER, JACOB_OLD) is its own person/age.
SAME_PERSON_SUFFIXES = {"FALLEN", "DEAD", "ASLEEP", "SLEEPING", "BOUND", "CHAINED", "STRIPPED", "LYING",
                        "KNEELING", "PRAYING", "WOUNDED", "WET", "RAGGED", "ARMOURED", "ARMORED", "ROBED",
                        "CROWNED", "DISGUISED", "BARE", "BAREFOOT", "HOODED", "VEILED", "SEATED", "DYING", "SICK", "SILVER", "APRON"}


# Variants that change what a person WEARS: drawn without the portrait (its clothes win over the text).
CLOTHES_SUFFIXES = {"SILVER", "STRIPPED", "ROBED", "ARMOURED", "ARMORED", "DISGUISED", "RAGGED", "CROWNED",
                    "VEILED", "HOODED", "BARE", "APRON"}


def ref_base(name, names):
    """The character whose portrait a variant uses: GOLIATH_FALLEN -> GOLIATH, JOSEPH_STRIPPED -> JOSEPH.
    Only for body-state/clothing suffixes; PHARAOH_DAUGHTER or MOSES_BABY keep their own portrait."""
    parts = name.split("_")
    for k in range(len(parts) - 1, 0, -1):
        base = "_".join(parts[:k])
        if base in names and all(p in SAME_PERSON_SUFFIXES for p in parts[k:]):
            return base
    return name


def ref_path(channel_name, name):
    return os.path.join(REFS_DIR, channel_name, f"{name}.png")


def ref_info(channel_name, name):
    """The record saved with an approved portrait ({"description", "seed"}), or None."""
    p = ref_path(channel_name, name)[:-4] + ".json"
    return json.load(open(p)) if os.path.exists(p) and os.path.exists(ref_path(channel_name, name)) else None


def uses_references(story, channel):
    return bool(story_setting(story, channel, "references", False)) and image_model(story, channel) in REF_MODELS


def scene_refs(story, channel, scene):
    """Portrait names for the characters seen in a scene, in prompt order (max what the model draws).
    A scene's "references": false draws it from the text alone (when a portrait's clothes keep winning)."""
    if scene.get("references") is False:
        return []
    chars = story.get("characters", {})
    out = []
    for ph in PLACEHOLDER.findall(scene.get("image_prompt", "")):
        if ph in chars:
            if set(ph.split("_")[1:]) & CLOTHES_SUFFIXES:
                continue            # HEROD_SILVER: the portrait's purple robe beat the text 5 times in 6 - text only
            base = ref_base(ph, chars)
            if base not in out and ref_info(channel["name"], base):
                out.append(base)
    return out[:MODEL_RULES.get(image_model(story, channel), {}).get("max_chars", 2)]


def ref_problems(story, channel):
    """Characters without an approved portrait, or whose description changed since it was made."""
    chars = story.get("characters", {})
    missing, stale = [], []
    for name in sorted({ref_base(n, chars) for n in chars}):
        info = ref_info(channel["name"], name)
        if not info:
            missing.append(name)
        elif info.get("description") != char_desc(chars[name]):
            stale.append(name)
    return missing, stale


# ---------- Stories ----------
def story_dirs(names):
    """images/<story>/ folders that have been generated, optionally filtered by name."""
    dirs = sorted(os.path.dirname(p) for p in glob.glob(os.path.join(IMAGES_DIR, "*", "story.json")))
    if names:
        dirs = [d for d in dirs if os.path.basename(d) in names]
    if not dirs:
        sys.exit("No stories found in images/ - run python make_images.py first")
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
              f"images were made. Run python make_images.py to refresh them.")
    return story, channel


def filled_prompt(scene, story):
    """The scene part of the prompt exactly as generate.py builds it (placeholders replaced)."""
    text = scene.get("image_prompt", "")
    for name, desc in {**char_texts(story), **story.get("places", {})}.items():
        text = text.replace("{" + name + "}", desc)
    return text


def scenes_to_render(story):
    """[] = all current; None = render everything; else the scene ids that are missing or stale."""
    d = os.path.join(IMAGES_DIR, story["story"])
    rec = os.path.join(d, "story.json")
    if not os.path.exists(rec):
        return None
    rendered = {s["id"]: s for s in json.load(open(rec))["scenes"]}
    rstory = json.load(open(rec))
    todo = []
    for s in story["scenes"]:
        old = rendered.get(s["id"])
        if not os.path.exists(os.path.join(d, f"scene_{s['id']:02d}.png")) or not old \
                or old.get("rendered_prompt", filled_prompt(old, rstory)) != filled_prompt(s, story) \
                or old.get("seed") != s.get("seed"):
            todo.append(s["id"])
    return None if len(todo) == len(story["scenes"]) else todo


# ---------- One action, one picture ----------
# Physical action verbs (all forms). A scene whose line has two different ones ("he grabbed the spear and threw
# it") shows only one of them, so each action gets its own scene. Words that are usually nouns (leaves, hand,
# fall, rose, points) are left out. Words inside quotation marks are the source's and are not counted.
ACTION_VERBS = set("""grab grabbed grabs seize seized seizes take takes took taken give gives gave given throw throws
threw thrown hurl hurled hurls strike struck strikes hit hits kill kills killed slay slew slain stab stabbed stabs
run ran runs flee fled flees jump jumped jumps leap leapt leaped leaps climb climbed climbs push pushed pushes pull
pulled pulls drag dragged drags carry carried carries lift lifted lifts drop dropped drops eat eats ate eaten drink
drank drinks hide hid hides hidden chase chased chases catch caught catches bind binds chain chained chains arrest
arrested arrests shove shoved shoves kneel knelt kneels bow bowed weep wept weeps shout shouted shouts sew sewed sews
pick picked picks point pointed stand stood stands sit sat sits walk walked walks enter entered enters rise rises
break broke breaks smash smashed burn burned burnt burns wash washed washes pour poured pours tear tore tears reach
reached reaches touch touched touches pluck plucked plucks swing swung swings lunge lunged lunges kiss kissed kisses
hug hugged hugs embrace embraced embraces fight fought fights""".split())


def scene_actions(text):
    text = re.sub(r"“[^”]*”|\"[^\"]*\"", " ", text)
    seen = []
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in ACTION_VERBS and w not in seen:
            seen.append(w)
    return seen


def action_problems(story):
    """One action, one picture: the drafter lists each scene's actions ("actions"); more than one fails."""
    errs = []
    for sc in story["scenes"]:
        if "actions" not in sc:
            continue            # hand-written scenes: the human judged them (scene_actions() is there to look)
        a = [x for x in sc["actions"] if str(x).strip()]
        if len(a) >= 2:
            errs.append(f"scene {sc['id']}: {len(a)} actions in one picture ({'; '.join(a)}) - split the line so "
                        f"each action gets its own scene and picture")
    return errs

