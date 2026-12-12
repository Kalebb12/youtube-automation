"""
Runs ON YOUR LAPTOP. Stage 0: drafts a story (scenes/<id>.json) with an LLM:
Gemini (free tier, default), Agnes (agnes-3.0-flash, free for now), Groq (free tier) or Claude (paid).

Usage:
    python script.py --channel bible  --passage "Genesis 37:1-11" --brief "Joseph's dreams, part 1"
    python script.py --channel horror --brief "a lighthouse keeper hears knocking from below"
    python script.py --channel horror --brief "retell this" --source-file stories/tale.txt
    python script.py --provider claude --channel bible --passage "Genesis 37:12-24" --brief "Joseph part 2"
    python script.py --provider groq --channel horror --brief "a lighthouse keeper hears knocking"
    python script.py --provider agnes --channel bible --passage "Exodus 3:1-12" --brief "Moses part 4"
    python script.py --list-models [--provider claude|groq|agnes]

Keys are read from the environment or from .env (gitignored):
  gemini: GEMINI_API_KEY (free: https://aistudio.google.com/apikey)
  groq:   GROQ_API_KEY (free: https://console.groq.com/keys)
  agnes:  AGNES_API_KEY (the same key as the image backend; agnes-3.0-flash is free for now)
  claude: ANTHROPIC_API_KEY, or an `ant auth login` profile (no key needed)
Default provider: LLM_PROVIDER from env/.env, else gemini.
The narrator voice, rules, quote policy and target length all come from channels/<channel>.json.
--passage fetches the text (KJV by default) from bible-api.com and the model must retell it
faithfully; any quoted words are checked word for word against that text.

Story engine (research file -> beat sheet -> script, segments labelled by source tier):
    python script.py init joseph/part1 --channel bible --passage "Genesis 37:1-11" --title "Joseph's Dreams"
    python script.py research joseph/part1   # research.md drafted from the source library (library.py)
    python script.py beats joseph/part1
    python script.py write joseph/part1
(see story_engine.py). The flags above are the one-pass drafter, unchanged.

The result is written with "status": "draft". Read it, fix anything, then set
"status": "approved" - only approved stories are sent to the GPU.
Refuses to overwrite an approved story unless you pass --force.
"""
import argparse, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import clip_tokens
from common import (add_cta, ending_rules, DIFFICULT_TAKES, EFFECTS, MAX_EFFECTS, FLUX_MAX_WORDS, HARD_SHOTS, MODEL_RULES, SCENES_DIR, channel_names, char_texts, filled_prompt,
                    image_model, image_problems, load_channel, load_dotenv, story_setting, validate_story,
                    PRONOUNCE_RULE, PRONOUNCE_SCHEMA, pronounce_problems, to_pronounce, NEWCOMER_RULES, COLD_OPEN_RULES)

load_dotenv()
PROVIDERS = ("gemini", "groq", "claude", "agnes")
DEFAULT_PROVIDER = os.environ.get("LLM_PROVIDER", "gemini").lower()
DEFAULT_MODELS = {"gemini": os.environ.get("GEMINI_MODEL", "gemini-3.5-flash"),
                  "groq": os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"),
                  "claude": os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
                  # agnes-3.0-flash is free for now; agnes-3.0-pro is PAID (per-token), so only by --model
                  "agnes": os.environ.get("AGNES_TEXT_MODEL", "agnes-3.0-flash")}
GROQ_URL = "https://api.groq.com/openai/v1"
AGNES_URL = os.environ.get("AGNES_BASE_URL", "https://apihub.agnes-ai.com/v1").rstrip("/")
# Claude models that accept server-side refusal fallbacks (fallbacks="default")
CLAUDE_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
                          "claude-fable-5-2", "claude-fable-5-1"}
WORDS_PER_SECOND = 2.6        # measured on Kokoro at speed ~0.95
SECONDS_PER_SCENE = 9         # ~one image every 9 s keeps a Short moving
MAX_ATTEMPTS = 3
AGNES_ATTEMPTS = 5      # ~10 s each, free

# JSON shape Gemini must return (characters as a list: Gemini schemas can't do free-form keys)
SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "characters": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "UPPER_SNAKE_CASE"},
                           "description": {"type": "string"}},
            "required": ["name", "description"]}},
        "places": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "UPPER_SNAKE_CASE"},
                           "description": {"type": "string"}},
            "required": ["name", "description"]}},
        "scenes": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "narration": {"type": "string"},
                "shot": {"type": "object",
                         "properties": {
                             "pose": {"type": "string"},
                             "subject": {"type": "string"},
                             "action": {"type": "string"},
                             "face": {"type": "string"},
                             "gaze": {"type": "string"},
                             "detail": {"type": "string"},
                             "setting": {"type": "string"},
                             "camera": {"type": "string", "enum": None},   # filled from CAMERAS
                             "angle": {"type": "string", "enum": None},    # filled from ANGLES
                             "lighting": {"type": "string"},
                             "avoid": {"type": "array", "items": {"type": "string"}},
                             "difficult": {"type": "boolean"},
                             "effects": {"type": "array", "items": {
                                 "type": "object",
                                 "properties": {"type": {"type": "string", "enum": list(EFFECTS)},
                                                "target": {"type": "string"}},
                                 "required": ["type", "target"]}}},
                         "required": ["pose", "subject", "action", "face", "gaze", "detail", "setting",
                                      "camera", "angle", "lighting",
                                      "avoid", "difficult", "effects"]},
                "refs": {"type": "array", "items": {"type": "string"}},
                "quote": {"type": "object",
                          "properties": {"text": {"type": "string"}, "ref": {"type": "string"},
                                         "translation": {"type": "string"}},
                          "required": ["text", "ref", "translation"]}},
            "required": ["narration", "shot", "refs"]}},
        "pronounce": PRONOUNCE_SCHEMA,
    },
    "required": ["title", "characters", "places", "scenes", "pronounce"],
}


CAMERAS = ["extreme wide shot", "wide shot", "medium shot", "medium close-up", "close-up",
           "extreme close-up", "insert shot"]          # shot SIZE
ANGLES = ["eye level", "low angle looking up", "high angle looking down", "dutch angle (tilted frame)",
          "over-the-shoulder", "profile (side view)", "three-quarter view from behind", "top-down",
          "worm's-eye view", "silhouette against the light"]
SCHEMA["properties"]["scenes"]["items"]["properties"]["shot"]["properties"]["camera"]["enum"] = CAMERAS
SCHEMA["properties"]["scenes"]["items"]["properties"]["shot"]["properties"]["angle"]["enum"] = ANGLES


def camera_problems(shots):
    """Consecutive shots must change the shot size AND not repeat the same size+angle: a cut that changes
    neither reads as a jump cut. shots: the drafted "shot" dicts in order."""
    errs = []
    for i, (a, b) in enumerate(zip(shots, shots[1:]), 1):
        ca, cb = a.get("camera"), b.get("camera")
        if ca and ca == cb:
            errs.append(f"scenes {i} and {i + 1} are both a '{ca}' - change the shot size between cuts")
        elif ca and (a.get("angle"), ca) == (b.get("angle"), cb):
            errs.append(f"scenes {i} and {i + 1} use the same camera - change size and angle")
    looking = [i for i, sh in enumerate(shots, 1) if re.search(r"\b(camera|viewer|lens)\b", str(sh.get("gaze", "")), re.I)]
    if looking:
        errs.append(f"scene(s) {', '.join(map(str, looking))}: gaze is at the camera - nobody looks at the viewer; "
                    f"they look at a person or thing in (or just outside) the picture")
    return errs


def compose_prompt(shot, model="sdxl"):
    """Build the image prompt in priority order (models weigh what comes first): body position, who doing
    what to whom, the face, where they look; then the story detail (dirt, chains, sweat), the camera (size +
    angle), the place, the light. The pose leads because a long character description ("a giant warrior
    in bronze armour...") otherwise wins and the model draws its default (standing, facing us).
    SDXL gets comma-separated phrases; FLUX.2/Agnes get sentences. The channel style is appended later."""
    clean = lambda p: " ".join(str(p or "").split()).strip(" ,.")
    pose = clean(shot.get("pose"))
    who = f"{clean(shot.get('subject'))} {clean(shot.get('action'))}".strip()
    if pose:
        who = f"{pose}, {who}" if who else pose
    face, gaze, detail = clean(shot.get("face")), clean(shot.get("gaze")), clean(shot.get("detail"))
    angle = clean(shot.get("angle"))
    cam = clean(shot.get("camera")) + (f", {angle}" if angle and angle != "eye level" else "")
    if model == "sdxl":
        parts = [who, face, shot.get("setting"), cam, shot.get("lighting")]
        return ", ".join(clean(p) for p in parts if clean(p))
    # FLUX.2 / Agnes: the camera leads ("Extreme close-up insert shot: a man's left hand..."). Told the framing
    # first, the model composes a film shot; told it after the person, it draws a person standing and posing
    # (hidden_ehud, 2026-12-07: camera-first prompts gave inserts, silhouettes and real action).
    first = ", ".join(p for p in (who, face) if p)
    if gaze:
        first += f", looking {gaze}" if not re.match(r"(looking|staring|glaring|gazing|eyes)\b", gaze) else f", {gaze}"
    if cam:
        first = f"{cam}: {first}" if first else cam
    parts = [first, detail, ", ".join(p for p in (clean(shot.get("setting")), clean(shot.get("lighting"))) if p)]
    return ". ".join(p[:1].upper() + p[1:] for p in parts if p)


NOUNS = (("woman", ("woman", "queen", "princess", "mother", "wife", "widow", "maid")),
         ("girl", ("girl",)), ("boy", ("boy", "youth")), ("baby", ("baby", "infant", "newborn")),
         ("man", ("man", "king", "pharaoh", "prophet", "priest", "soldier", "warrior", "shepherd", "giant")))


def _noun(desc):
    d = str(desc).lower()
    return next((n for n, words in NOUNS if any(re.search(rf"\b{w}\b", d) for w in words)), "person")


def once_each(prompt, characters):
    """A character placeholder written twice would paste the description in twice: keep the first
    {NAME} and turn the rest into "he"/"she" (from the description) - or, when two people of the same
    kind are in the shot, "the first man" / "the second man" in order of appearance. ("The same man"
    was drawn as a second man.)"""
    order = []
    for name in re.findall(r"\{([A-Z0-9_]+)\}", prompt):
        if name in characters and name not in order:
            order.append(name)
    nouns = {n: _noun(characters[n].get("desc") if isinstance(characters[n], dict) else characters[n]) for n in order}
    seen = set()

    def repl(m):
        name = m.group(1)
        if name not in characters or name not in seen:
            seen.add(name)
            return m.group(0)
        same = [n for n in order if nouns[n] == nouns[name]]
        if len(same) == 1:     # a pronoun: "the same man" gets drawn as a second man
            return {"woman": "she", "girl": "she", "man": "he", "boy": "he"}.get(nouns[name], f"the {nouns[name]}")
        k = same.index(name)
        return f"the {('first', 'second', 'third', 'fourth')[min(k, 3)]} {nouns[name]}"
    return re.sub(r"\{([A-Z0-9_]+)\}", repl, prompt)


def _strict(schema):
    """Copy of SCHEMA for Claude structured outputs: every object closed (additionalProperties false)."""
    if isinstance(schema, dict):
        out = {k: _strict(v) for k, v in schema.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    if isinstance(schema, list):
        return [_strict(v) for v in schema]
    return schema


CLAUDE_SCHEMA = _strict(SCHEMA)


def fetch_passage(passage, translation):
    url = (f"https://bible-api.com/{urllib.parse.quote(passage)}"
           f"?translation={urllib.parse.quote(translation)}")
    try:
        data = json.load(urllib.request.urlopen(url, timeout=30))
    except Exception as e:
        sys.exit(f"Couldn't fetch {passage} from bible-api.com: {e}")
    if not data.get("verses"):
        sys.exit(f"bible-api.com returned no verses for '{passage}'")
    lines = [f"{v['book_name']} {v['chapter']}:{v['verse']} {' '.join(v['text'].split())}"
             for v in data["verses"]]
    return data.get("reference", passage), "\n".join(lines)


def image_rules(channel, previous=None):
    """The IMAGES / HARD SHOTS / channel image rules part of the drafting prompt (shared by the
    one-pass drafter and the story engine)."""
    model = image_model({}, channel)
    rules = MODEL_RULES[model]
    style_tokens = clip_tokens.count(channel["style"])
    limit = clip_tokens.MAX_TOKENS
    scene_budget = limit - style_tokens - 1
    surface_rule = ("" if model == "sdxl" else
                    "\n  - plain surfaces: walls, stones and cloth carry no writing, inscriptions, signs or "
                    "symbols (this model can't be told \"no text\" any other way).")
    if model == "sdxl":
        char_rule = (f"compact comma-separated VISUAL tags, at most {rules['char_max_tokens']} CLIP tokens "
                     f"(about 12 words)")
        subject_rule = ("exactly ONE {NAME} placeholder (a group like {BROTHERS} counts as one), or a "
                        "short generic description (\"a lone traveller\") for minor figures. Never two named "
                        "characters in one image: SDXL blends their faces.")
        avoid_rule = ("up to 3 short things SDXL is likely to get wrong in THIS shot (e.g. \"beard\" for a "
                      "beardless boy, \"crowd\" for a lone figure); [] if none.")
        budget_rule = (f"BUDGET (hard limit - SDXL silently drops everything past it): each finished prompt = "
                       f"subject (with the placeholder replaced by its description) + action + setting + "
                       f"camera + lighting + the channel style ({style_tokens} tokens) must fit {limit} CLIP "
                       f"tokens. That leaves {scene_budget} tokens for everything in the shot INCLUDING the "
                       f"character description - so keep action, setting and lighting terse (a few words "
                       f"each). One CLIP token is roughly 0.75 of a word.")
    else:   # flux2-klein: LLM text encoder, 512-token window, no negative prompt
        char_rule = (f"a short natural-language visual description, at most {rules['char_max_tokens']} CLIP "
                     f"tokens (about 25 words)")
        subject_rule = ("one {NAME} placeholder, or at most two when the moment needs both people "
                        "(e.g. \"{REUBEN} gripping {JOSEPH}'s arm\") - give them clearly different "
                        "positions in the frame. Minor figures get a short generic description.")
        avoid_rule = ("always []. This model has NO negative prompt, so state the look positively in the "
                      "subject/action instead (\"clean-shaven\", \"an empty desert\", \"no one else in sight\").")
        budget_rule = (f"Write each shot as vivid, specific natural description - this model reads full "
                       f"sentences and follows detail well (about 40-80 words per shot is right). The whole "
                       f"prompt, with character descriptions and the channel style, must stay under "
                       f"{FLUX_MAX_WORDS} words.")
    char_costs = ""
    if previous and model == "sdxl":
        char_costs = ("\n  Series characters already cost: " + ", ".join(
            f"{{{k}}}={clip_tokens.count(v)}" for k, v in char_texts(previous).items()) + " tokens.")
    hard_shots = "\n".join(f"- {h}" for h in HARD_SHOTS)
    effect_types = "\n".join(f"      {k}: {v}" for k, v in EFFECTS.items())
    max_fx = MAX_EFFECTS
    guidance = channel.get("image_guidance") or []
    image_guidance = ("CHANNEL IMAGE RULES:\n" + "\n".join(f"- {g}" for g in guidance)) if guidance else ""
    return f"""IMAGES - treat these as seriously as the narration: each scene is ONE still image made by
{"Stable Diffusion XL" if model == "sdxl" else "FLUX.2"}, and the images are most of what the viewer sees.
- characters: every recurring person, name in UPPER_SNAKE_CASE, description = {char_rule}. START with
  exact age and sex ("a sixteen-year-old boy", "a man about fifty"; never "a youth"), then face and hair
  (under twenty: "beardless, smooth young face"), clothing colours, headwear, one prop. Appearance only,
  no pose. Make characters easy to tell apart. If a look changes mid-story, add a second entry
  (JOSEPH_STRIPPED) - also for body states: lying, fallen, dead, asleep or bound gets its own entry that
  starts with that state ("GOLIATH_FALLEN: a giant warrior lying flat on his face, ...").
  A group shown together may be ONE entry (e.g. THREE_FRIENDS) - its description must start with the
  exact count ("Three young men: ...") and give each member a different, named clothing colour.
- places: every location seen in more than one scene (a palace hall, a furnace, a well), name in
  UPPER_SNAKE_CASE, description = 15-30 words of fixed visible facts: size, shape, materials, colours,
  inside or outdoors. Every scene at that place uses its {{PLACE}} placeholder in setting, so it looks
  the same each time; consecutive scenes at one place must show the same place, not a new version.
  [] if no place recurs.
- Any listed character who is visible anywhere in a shot - even in the background, even "listening" -
  MUST appear as their {{NAME}} placeholder; never "the king" or "the men" for someone in characters.
  When the moment depends on how many people are in it, say the exact number in action
  ("all three men", "four men walking side by side").
- shot (one per scene) - the picture of THIS scene's key moment (each image is drawn from its prompt
  alone - the model never sees the other scenes, so continuity only comes from placeholders):
  THE SILENT-FILM TEST: with the sound off, the pictures alone must tell the story. Each still is ONE
  frozen moment of action or reaction - the instant of most tension - never a portrait, never people
  standing and facing us. Someone is doing something to someone or something, and we can see it.
  - pose: the main subject's body position, 2-6 words, caught mid-movement ("lunging forward",
    "doubled over", "slumped against the wall", "lying flat face-down"). It goes first in the prompt;
    it must match the narration's moment. "standing" alone is never a pose.
  - subject: {subject_rule} Only placeholders: never a description, never a name as a plain word
    ("David") anywhere in the shot.
  - action: a concrete, visible action, with a verb in progress and its object ("kneeling at the rim of
    a dry well, reaching down toward the boy", "slamming the cup onto the table"). Hands do something.
    Only what a camera can see: no thoughts, plans, sounds, or time passing.
  - face: the main subject's feeling shown as 2-3 PHYSICAL cues, never a bare emotion word: "eyes squeezed
    shut, teeth bared, sweat on his brow" (pain), "brows raised, mouth open, leaning back" (shock), "jaw
    clenched, eyes narrowed" (anger), "eyes wet, lips pressed together" (grief), "chin raised, half-smile,
    eyelids lowered" (pride). If no face is visible (from behind, a hand close-up), say what the body shows.
  - gaze: what the main subject is looking AT - a person or thing in the picture or just outside it
    ("at the soldier's raised sword", "down at the empty chains", "up at the shouting crowd", "eyes
    closed"). Never at the camera or the viewer.
  - detail: the story told by things and wear, tied to a body part or object: dirt, sweat, torn or
    stained clothes, iron chains on wrists, an overturned cup, a dropped spear. Prisoners, fighters,
    labourers, the sick and the grieving are never clean and tidy (the channel rules may forbid blood). "" only if the moment truly has none.
  - setting: the {{PLACE}} placeholder if the place is listed, plus one or two concrete details.
  - camera: the shot SIZE. angle: where the camera is. Change the size at every cut (wide -> close-up ->
    medium -> insert ...); a cut that changes neither size nor angle reads as a mistake. Use the grammar:
    open a place wide, then cut in; close-ups and extreme close-ups for emotion and turns; an insert shot
    (a hand, a chain, a cup, a crown) for the detail that matters; low angle for power, high angle for
    weakness, dutch angle for shock and disorder, over-the-shoulder for two people facing off. A sudden
    turn (a blow, a fall, a death) gets a SHARP CUT: a tight close-up or dutch angle right after a calm
    wide shot. Scene 1 is the hook and the thumbnail: make it the most striking image.
  - continuity: each image is drawn alone, so write screen direction into every shot that needs it
    ("on the left of the frame, facing right") and keep it the same while two people face each other.
  - lighting: time of day and quality of light, matching the mood.
  - composition (write it into subject/action/setting): named characters sharp and clearly the focus.
    Extras who take part in the moment (the guards chained to a prisoner, the soldier holding the sword)
    are in sharp focus with them; mere onlookers stay smaller in the background, in plain muted clothing
    unlike any named character's colours, only as many as the moment needs. Use depth: something in the
    foreground (bars, a shoulder, a torch) framing the subject. Never let extras look like a named
    character.{surface_rule}
  - distance and size: show them with the camera, not words like "far below": where the camera is
    ("from high on the hillside") and how much of the frame each figure fills ("a tiny distant figure").
  - who does what to whom (giver, receiver) must match the narration and source exactly.
  - avoid: {avoid_rule}
  - difficult: true if the shot is one of the HARD SHOTS below (it will be rendered several times
    so a human can pick the best); false otherwise.
  - effects: 0-{max_fx} gentle ambient motions the video adds to this still, for things the shot itself
    shows that would move in real life. type is one of:
{effect_types}
    target = the short plain noun the shot uses for that thing ("campfire", "palm trees", "sky"); it is
    found in the picture by name, so it must be in the shot's words and big enough to see. Never a
    person, face, hand or clothing someone wears. [] when nothing in the shot moves.
  - No art-style words (the channel appends its own style) and no text, letters or captions.
- {budget_rule}{char_costs}
HARD SHOTS - image models often get these wrong; write them this way and mark them difficult:
{hard_shots}
{image_guidance}"""


def build_prompt(channel, brief, source_label, source_text, n_scenes, word_budget, translation,
                 previous=None):
    n = channel["narrator"]
    rules = "\n".join(f"- {r}" for r in channel["story_rules"] + ending_rules(channel))
    max_q = int(channel.get("max_quotes", 0))
    if max_q and translation:
        quote_rule = (f"You may quote at most {max_q} short passage(s) word for word from the SOURCE "
                      f"({translation.upper()}). Put the quoted words inside “curly quotes” in the "
                      f"narration AND fill that scene's quote field (text = exactly the quoted words, "
                      f"ref, translation = \"{translation.upper()}\"). Leave quote out of every other scene.")
    else:
        quote_rule = "Do not quote any source text directly. Never include a quote field."
    system = f"""You write short narrated video scripts for the channel "{channel['display_name']}".

NARRATOR: {n['persona']}.
TONE: {n['tone']}.

CHANNEL RULES:
{rules}

QUOTES: {quote_rule}

FORMAT RULES:
- Exactly {n_scenes} scenes. Total narration about {word_budget} words (it is read aloud; the video must
  fit about {channel['target_duration_s']} seconds). That is about {max(8, word_budget // n_scenes)} words PER SCENE
  (count them); spread words roughly evenly; no scene over 45 words.
- Scene 1 narration is the hook: its first sentence must grab attention immediately.
{chr(10).join('- ' + r for r in COLD_OPEN_RULES)}
- Narration is spoken storytelling, not a summary, not verse-by-verse paraphrase. No headings, no emojis,
  no stage directions, no "In this video". Spell out numbers.
{chr(10).join('- ' + r for r in NEWCOMER_RULES)}
- refs: the source references (e.g. "Genesis 37:3") each scene draws on; [] when there is no source.
- title: short, specific, curiosity-driven, no clickbait lies.
- {PRONOUNCE_RULE}

{image_rules(channel, previous)}"""
    user = f"BRIEF: {brief}\n"
    if previous:
        chars = "\n".join(f"- {k}: {v}" for k, v in char_texts(previous).items())
        recap = " ".join(s["narration"] for s in previous["scenes"])
        user += (f"\nTHIS IS THE NEXT EPISODE of a series. Previous episode: \"{previous['title']}\".\n"
                 f"Its narration (for continuity only - do not repeat it, and do not retell events it "
                 f"already covered unless the SOURCE requires it):\n<<<\n{recap}\n>>>\n"
                 f"\nSERIES CHARACTERS - reuse these for anyone who appears again: same NAME, description "
                 f"copied exactly, word for word. Only add new entries for people not listed here.\n"
                 f"{chars}\n")
        if previous.get("places"):
            user += ("SERIES PLACES - same rule, copied exactly:\n"
                     + "\n".join(f"- {k}: {v}" for k, v in previous["places"].items()) + "\n")
    if source_text:
        user += (f"\nSOURCE ({source_label}) - retell this faithfully; it is the only source of facts:\n"
                 f"<<<\n{source_text}\n>>>\n")
    return system, user


def call_gemini(model, system, user, schema=None):
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        sys.exit("google-genai isn't installed: pip install -r requirements.txt")
    if not os.environ.get("GEMINI_API_KEY"):
        sys.exit("GEMINI_API_KEY is not set. Get a free key at https://aistudio.google.com/apikey, then:\n"
                 "  export GEMINI_API_KEY=...")
    from google.genai import errors
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    for wait in (10, 30, 60, None):      # free tier: busy (503) / rate-limited (429) is common
        try:
            r = client.models.generate_content(
                model=model, contents=user,
                config=types.GenerateContentConfig(
                    system_instruction=system, temperature=0.7,
                    response_mime_type="application/json", response_json_schema=schema or SCHEMA))
            break
        except errors.APIError as e:
            daily = e.code == 429 and "per day" in str(e)       # the free tier's daily request cap: retrying won't help
            if e.code in (429, 500, 503) and wait and not daily:
                print(f"  Gemini busy ({e.code}) - retrying in {wait}s...")
                time.sleep(wait)
                continue
            hint = ""
            if e.code == 404:
                hint = "\nThat model may be retired - run python script.py --list-models and pass --model."
            elif daily:
                m = re.search(r"limit: (\d+)", str(e))
                r = re.search(r"retry in (\d+)h", str(e))
                hint = (f"\nGemini's free daily quota is used up ({m.group(1) if m else 'about 20'} requests a day for this "
                        f"model{f'; it resets in about {r.group(1)} h' if r else ''}). The story engine falls back to "
                        f"Agnes by itself; or try another --model (each has its own quota), or --provider agnes.")
            elif e.code == 429:
                hint = "\nFree-tier rate limit hit - wait a few minutes, or try --provider claude."
            elif e.code in (500, 503):
                hint = "\nGemini is overloaded - try later, another --model, or --provider claude."
            sys.exit(f"Gemini API error: {str(e)[:800]}{hint}")
    try:
        return json.loads(r.text)
    except (TypeError, ValueError):
        return {"_raw": r.text}


def call_claude(model, system, user, schema=None):
    try:
        import anthropic
    except ImportError:
        sys.exit("anthropic isn't installed: pip install -r requirements.txt")
    # Zero-arg client: ANTHROPIC_API_KEY (env or .env), else the `ant auth login` profile
    client = anthropic.Anthropic()
    kwargs = dict(
        model=model, max_tokens=64000, system=system,   # room for thinking + a long script (streamed)
        messages=[{"role": "user", "content": user}],
        output_config={"effort": "high",
                       "format": {"type": "json_schema",
                                  "schema": _strict(schema) if schema else CLAUDE_SCHEMA}},
    )
    if model in CLAUDE_FALLBACK_MODELS:
        # Server-side fallback: if a safety classifier declines, the API retries on a fallback model
        kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    def send(kw):
        # Streamed: a large max_tokens needs it (no HTTP timeout); get_final_message() = the whole reply
        with client.beta.messages.stream(**kw) as stream:
            return stream.get_final_message()

    try:
        try:
            r = send(kwargs)
        except anthropic.BadRequestError as e:
            if "grammar is too large" not in str(e.message):
                raise
            # The story engine's script schema is too big for strict structured outputs: send the schema in the
            # prompt instead; the reply is validated (and retried) like any other draft.
            print("  Claude: schema too large for structured outputs - asking for JSON in the prompt instead")
            sch = kwargs["output_config"].pop("format")["schema"]
            kwargs["system"] = (system + "\n\nReply with ONE JSON object only (no prose, no code fences) that "
                                "matches this JSON schema:\n" + json.dumps(sch))
            r = send(kwargs)
    except anthropic.AuthenticationError:
        sys.exit("Claude: no valid credentials. Run `ant auth login`, or put ANTHROPIC_API_KEY=... in .env")
    except anthropic.PermissionDeniedError as e:
        sys.exit(f"Claude: this key/profile can't use {model}: {e.message}")
    except anthropic.NotFoundError:
        sys.exit(f"Claude: model '{model}' not found - python script.py --provider claude --list-models")
    except anthropic.RateLimitError:
        sys.exit("Claude: rate limited - wait a minute and try again.")
    except anthropic.BadRequestError as e:
        sys.exit(f"Claude: request rejected: {e.message}")
    except anthropic.APIStatusError as e:
        sys.exit(f"Claude API error {e.status_code}: {e.message} (request id {e.request_id})")
    except anthropic.APIConnectionError:
        sys.exit("Claude: network error - check your internet connection.")
    if r.stop_reason == "refusal":
        why = getattr(r.stop_details, "category", None) if r.stop_details else None
        sys.exit(f"Claude declined this request (category: {why}). Rephrase the brief.")
    if r.stop_reason == "max_tokens":
        return {"_raw": "response cut off at max_tokens"}
    text = next((b.text for b in r.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except ValueError:
        i, j = text.find("{"), text.rfind("}")      # prompt-only JSON may come wrapped in a code fence
        try:
            return json.loads(text[i:j + 1]) if 0 <= i < j else {"_raw": text}
        except ValueError:
            return {"_raw": text}


def _groq_request(path, body=None):
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        sys.exit("GROQ_API_KEY is not set. Get a free key at https://console.groq.com/keys, then put\n"
                 "  GROQ_API_KEY=... in .env")
    req = urllib.request.Request(
        GROQ_URL + path, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": "story-pipeline/1.0"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


def call_groq(model, system, user, schema=None, light=False):
    """Groq's OpenAI-compatible chat API (free tier). JSON-schema output where the model
    supports it, else plain JSON mode with the schema spelled out in the system prompt."""
    schema = schema or SCHEMA
    schema_fmt = {"type": "json_schema",
                  "json_schema": {"name": "story", "schema": schema, "strict": False}}
    json_fmt = {"type": "json_object"}
    fmt, sys_text = schema_fmt, system
    for wait in (10, 30, 60, None):      # free tier: rate limits (429) are per minute
        body = {"model": model, "temperature": 0.7, "max_completion_tokens": 16000,
                "response_format": fmt,
                **({"reasoning_effort": "low"} if light and model.startswith("openai/gpt-oss") else {}),
                "messages": [{"role": "system", "content": sys_text},
                             {"role": "user", "content": user}]}
        try:
            r = _groq_request("/chat/completions", body)
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:800]
            if e.code == 400 and fmt is schema_fmt and "json_schema" in detail:
                print("  Groq: this model can't do JSON schemas - using JSON mode instead")
                fmt = json_fmt
                sys_text = (system + "\n\nReply with ONLY a JSON object matching this JSON schema:\n"
                            + json.dumps(schema))
                continue
            if e.code == 400 and "json_validate_failed" in detail:
                return {"_raw": "output didn't match the JSON schema: " + detail}
            # Free tier: ~8000 tokens/minute, and one draft (prompt + the model's reasoning) uses most
            # of it - a retry or the picture check right after is refused (413/429) until the minute passes
            if e.code == 413 and "tokens per minute" in detail and wait:
                print("  Groq per-minute token limit - waiting 60s...")
                time.sleep(60)
                continue
            if e.code in (429, 500, 503) and wait:
                wait = max(wait, int(float(e.headers.get("retry-after") or 0)))
                print(f"  Groq busy ({e.code}) - retrying in {wait}s...")
                time.sleep(wait)
                continue
            hint = {401: "\nCheck GROQ_API_KEY in .env.",
                    404: "\nModel not found - python script.py --provider groq --list-models, then --model.",
                    413: "\nPrompt too big for this model's free-tier limit - try another --model.",
                    429: "\nFree-tier rate limit hit - wait a few minutes, or try another --model."
                    }.get(e.code, "")
            sys.exit(f"Groq API error {e.code}: {detail}{hint}")
        except urllib.error.URLError as e:
            sys.exit(f"Groq: network error ({e.reason}) - check your internet connection.")
    choice = r["choices"][0]
    if choice.get("finish_reason") == "length":
        return {"_raw": "response cut off at max_completion_tokens"}
    text = choice["message"].get("content") or ""
    try:
        return json.loads(text)
    except ValueError:
        return {"_raw": text}


def _agnes_request(path, body=None):
    key = os.environ.get("AGNES_API_KEY", "").strip()
    if not key:
        sys.exit("AGNES_API_KEY is not set. Put AGNES_API_KEY=... in .env (the image backend's key).")
    req = urllib.request.Request(
        AGNES_URL + path, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": "story-pipeline/1.0"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())


def call_agnes(model, system, user, schema=None):
    """Agnes' OpenAI-compatible chat API (agnes-3.0-flash: free for now). JSON-schema output
    (accepted at top level for chat, unlike the image API's extra_body)."""
    schema = schema or SCHEMA
    body = {"model": model, "temperature": 0.7, "max_tokens": 32000,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "story", "schema": schema, "strict": False}},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]}
    for wait in (10, 30, 60, None):      # free users have a per-minute request limit (429)
        try:
            r = _agnes_request("/chat/completions", body)
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:800]
            if e.code in (408, 429, 500, 502, 503, 504) and wait:
                wait = max(wait, int(float(e.headers.get("retry-after") or 0)))
                print(f"  Agnes busy ({e.code}) - retrying in {wait}s...")
                time.sleep(wait)
                continue
            hint = {401: "\nCheck AGNES_API_KEY in .env.",
                    402: "\nAgnes wants payment for this model - use agnes-3.0-flash (free) or another --provider.",
                    404: "\nModel not found - python script.py --provider agnes --list-models, then --model.",
                    429: "\nAgnes rate limit / quota hit - wait a few minutes, or try another --provider."
                    }.get(e.code, "")
            sys.exit(f"Agnes API error {e.code}: {detail}{hint}")
        except (urllib.error.URLError, TimeoutError) as e:
            if wait:
                print(f"  Agnes network error ({getattr(e, 'reason', e)}) - retrying in {wait}s...")
                time.sleep(wait)
                continue
            sys.exit(f"Agnes: network error ({getattr(e, 'reason', e)}) - check your internet connection.")
    choice = r["choices"][0]
    if choice.get("finish_reason") == "length":
        return {"_raw": "response cut off at max_tokens"}
    text = choice["message"].get("content") or ""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())   # in case it fences the JSON
    try:
        return json.loads(text)
    except ValueError:
        return {"_raw": text}


def call_llm(provider, model, system, user, schema=None, light=False):
    """light: a simpler job (the picture check) - Groq's reasoning models think less."""
    if provider == "groq":
        return call_groq(model, system, user, schema, light)
    if provider == "agnes":
        return call_agnes(model, system, user, schema)
    return {"claude": call_claude}.get(provider, call_gemini)(model, system, user, schema)


def list_models(provider):
    if provider == "groq":
        for m in sorted(_groq_request("/models")["data"], key=lambda m: m["id"]):
            print(m["id"])
    elif provider == "agnes":
        for m in sorted(_agnes_request("/models")["data"], key=lambda m: m["id"]):
            if "image" not in m["id"] and "video" not in m["id"]:     # text models only
                print(m["id"])
    elif provider == "claude":
        import anthropic
        client = anthropic.Anthropic()
        for m in client.models.list():
            print(m.id)
    else:
        from google import genai
        client = genai.Client(api_key=os.environ.get("GEMINI_API_KEY"))  # keep a reference: the
        for m in client.models.list():                                   # pager fetches lazily
            if "generateContent" in (getattr(m, "supported_actions", None) or []):
                print(m.name.removeprefix("models/"))


def to_story(raw, story_id, channel, source, previous=None):
    story = {"story": story_id, "channel": channel["name"], "title": raw.get("title", "").strip(),
             "status": "draft", "source": source, "characters": {}, "places": {}, "scenes": []}
    for c in raw.get("characters") or []:
        name = re.sub(r"[^A-Z0-9_]", "_", str(c.get("name", "")).upper()).strip("_")
        if name:
            story["characters"][name] = str(c.get("description", "")).strip()
    for p in raw.get("places") or []:
        name = re.sub(r"[^A-Z0-9_]", "_", str(p.get("name", "")).upper()).strip("_")
        if name and name not in story["characters"]:
            story["places"][name] = str(p.get("description", "")).strip()
    if previous:
        for name, desc in previous.get("places", {}).items():   # recurring places look the same too
            if name in story["places"]:
                story["places"][name] = desc
        # Series consistency: recurring characters keep the previous episode's exact description
        for name, desc in previous["characters"].items():
            if name in story["characters"]:
                story["characters"][name] = desc
        story["previous"] = previous["story"]
    used = {ph for sc in raw.get("scenes") or [] for k in ("subject", "action", "setting")
            for ph in re.findall(r"\{([^{}]*)\}", str((sc.get("shot") or {}).get(k, "")))}
    if previous:
        # A series character used in a shot but not re-listed: bring their description along
        for name in sorted(used - set(story["characters"])):
            if name in previous["characters"]:
                story["characters"][name] = previous["characters"][name]
            elif name in previous.get("places", {}):
                story["places"][name] = previous["places"][name]
    if previous:
        # Carry every series character/place forward, even ones this episode doesn't show, so a
        # later episode (which only sees this one) still has them
        for name, desc in previous["characters"].items():
            story["characters"].setdefault(name, desc)
        for name, desc in previous.get("places", {}).items():
            if name not in story["characters"]:
                story["places"].setdefault(name, desc)
    if not story["places"]:
        del story["places"]
    for i, s in enumerate(raw.get("scenes") or [], 1):
        scene = {"id": i, "refs": s.get("refs") or [],
                 "narration": " ".join(str(s.get("narration", "")).split()),
                 "image_prompt": once_each(compose_prompt(s.get("shot") or {}, image_model(story, channel)),
                                           story["characters"])}
        avoid = [str(a).strip() for a in (s.get("shot") or {}).get("avoid") or [] if str(a).strip()]
        if avoid and MODEL_RULES[image_model(story, channel)]["negatives"]:
            scene["negative"] = ", ".join(avoid[:3])
        if (s.get("shot") or {}).get("difficult"):
            scene["takes"] = DIFFICULT_TAKES     # rendered several times; a human picks (pick.py)
        fx = [{"type": e["type"], "target": " ".join(str(e["target"]).split())}
              for e in (s.get("shot") or {}).get("effects") or []
              if isinstance(e, dict) and e.get("type") in EFFECTS and str(e.get("target", "")).strip()]
        if fx:
            scene["effects"] = fx[:MAX_EFFECTS]  # motion.py animates these (target found by name)
        q = s.get("quote")
        if q and not (isinstance(q, dict) and not any(str(v).strip() for v in q.values())):
            scene["quote"] = q     # an all-empty {"text": "", ...} means "no quote" (chat models write those)
        story["scenes"].append(scene)
    say = to_pronounce(raw.get("pronounce"), story, channel)
    if say:
        story["pronounce"] = say     # voice.py only; checked by ear in its listen-back
    return story


# ---------- Checks beyond the schema ----------
_NUM = (r"\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
        r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred")
AGE = re.compile(rf"\b({_NUM})([- ]({_NUM}))?[- ](year|month|week|day)s?[- ]old\b|\babout ({_NUM})\b|"
                 r"\bin (his|her|their) (late |early |mid-)?(teens|twenties|thirties|forties|fifties|sixties|"
                 r"seventies|eighties|nineties)\b|\b(newborn|infant|baby)\b", re.I)
PERSON = re.compile(r"\b(man|men|woman|women|boy|boys|girl|girls|youth|child|children|king|queen|prince|"
                    r"princess|warrior|shepherd|priest|soldier|slave|servant|giant|brother|brothers|sister|"
                    r"midwife|midwives|mother|father|son|daughter|maid|keeper|guard|lady|lord|elder|old)\b", re.I)


def age_problems(story, names):
    """People must start with an exact age: "a youth" or "a young man" is redrawn at any age."""
    errs = []
    for n in names:
        desc = char_texts(story).get(n, "")
        if PERSON.search(desc) and not AGE.search(" ".join(desc.split()[:12])):
            errs.append(f"character {n}: start with exact age and sex (\"a man about fifty\")")
    return errs


CRITIC_SCHEMA = {
    "type": "object",
    "properties": {"problems": {"type": "array", "items": {
        "type": "object",
        "properties": {"scene": {"type": "integer"}, "problem": {"type": "string"}, "fix": {"type": "string"}},
        "required": ["scene", "problem", "fix"]}}},
    "required": ["problems"],
}

CRITIC_SYSTEM = """You check the pictures of a narrated video before they are drawn. Each scene's picture is
generated by an image model from its IMAGE PROMPT ALONE. A picture is ONE still moment: the narration
often covers several moments, and showing any single one of them is correct.

Report a scene ONLY if its picture would CONTRADICT the narration or the source - something a viewer
would see as wrong:
- who does what to whom is reversed or wrong (the receiver shown giving, the wrong person acting);
- a body state is wrong for the moment shown (standing or fighting when he has fallen or is dead;
  awake when asleep);
- a person's look contradicts their character description or the source (a beard on a beardless boy,
  an adult where the source has a baby, the wrong number of people where the number matters);
- something shown is impossible in the story (an event that hasn't happened yet or never happens,
  a modern object).

These are NOT problems - never report them:
- the picture shows one moment and leaves out other moments, people or objects from the narration;
- a person far away looks small (perspective), or a giant shown in the distance;
- plausible setting details the source doesn't mention (walls, rocks, tents, light, weather);
- a prop at rest (a sling on the ground after it was used);
- wording, style, camera choice, or anything you would merely do differently.

Most good drafts have NO problems: return an empty list unless you are sure. For each real problem, give
a one-sentence fix in terms of the shot (pose, subject, action, setting, camera) or the character list."""


def critique(provider, model, story, source_text):
    """Second opinion on the shots: does each picture show what the narration says? -> problem list."""
    chars = "\n".join(f"- {k}: {v}" for k, v in {**char_texts(story), **story.get("places", {})}.items())
    scenes = "\n\n".join(
        f"SCENE {s['id']} (refs: {', '.join(s.get('refs') or []) or 'none'})\n"
        f"NARRATION: {s['narration']}\n"
        f"IMAGE PROMPT (placeholders): {s['image_prompt']}\n"
        f"AS THE MODEL READS IT: {filled_prompt(s, story)}" for s in story["scenes"])
    user = f"CHARACTERS AND PLACES:\n{chars}\n\nSCENES:\n{scenes}\n"
    if source_text:
        user += f"\nSOURCE (the only source of facts):\n<<<\n{source_text}\n>>>\n"
    raw = call_llm(provider, model, CRITIC_SYSTEM, user, schema=CRITIC_SCHEMA, light=True)
    if "_raw" in raw:
        print("  (image check returned no usable answer - skipped)")
        return []
    ids = {s["id"] for s in story["scenes"]}
    return [f"scene {p.get('scene')}: {str(p.get('problem', '')).strip()} FIX: {str(p.get('fix', '')).strip()}"
            for p in raw.get("problems") or [] if p.get("scene") in ids and str(p.get("problem", "")).strip()]


def draft_problems(story, raw, channel, previous, quote_source, n_scenes, word_budget):
    """Every check a one-pass draft must pass (schema, images, ages, names, camera, length, scene count).
    quote_source: the passage text quotes are checked against word for word (None = no passage)."""
    errs = validate_story(story, source_text=quote_source)
    new_chars = [k for k in story["characters"] if not previous or k not in previous["characters"]]
    errs += image_problems(story, channel, new_characters=new_chars)
    errs += age_problems(story, new_chars)
    errs += pronounce_problems(story, channel)
    errs += camera_problems([sc.get("shot") or {} for sc in raw.get("scenes") or []])
    target = int(channel.get("target_duration_s", 55))
    words = sum(len(s["narration"].split()) for s in story["scenes"])
    if words > word_budget * 1.15:
        per = max(8, word_budget // max(1, len(story["scenes"])))
        errs.append(f"narration is {words} words; it must be at most {word_budget} words "
                    f"to fit {target} seconds - shorten it: about {per} words per scene, longest "
                    f"now: " + ", ".join(f"scene {s['id']} {n}" for n, s in sorted(
                        ((len(s["narration"].split()), s) for s in story["scenes"]),
                        key=lambda x: -x[0])[:4]))
    if len(story["scenes"]) != n_scenes:
        errs.append(f"expected {n_scenes} scenes, got {len(story['scenes'])}")
    return errs


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:50] or "story"


ENGINE_COMMANDS = ("init", "research", "beats", "write")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ENGINE_COMMANDS:
        import story_engine
        return story_engine.main(argv)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--channel", choices=channel_names())
    ap.add_argument("--brief", help="what the video is about / angle / part number")
    ap.add_argument("--source-file", help="text file the story must be based on")
    ap.add_argument("--passage", help='Bible passage to retell, e.g. "Genesis 37:1-11"')
    ap.add_argument("--id", help="story id / file name (default: from the title)")
    ap.add_argument("--continue-from", metavar="STORY",
                    help="previous episode's id: reuse its characters exactly and continue its story")
    ap.add_argument("--scenes", type=int, help="number of scenes (default: from target duration)")
    ap.add_argument("--provider", choices=PROVIDERS, default=DEFAULT_PROVIDER,
                    help=f"LLM to draft with (default {DEFAULT_PROVIDER}; set LLM_PROVIDER in .env to change)")
    ap.add_argument("--model", help="model id (default: gemini %s, groq %s, claude %s, agnes %s)"
                    % (DEFAULT_MODELS["gemini"], DEFAULT_MODELS["groq"], DEFAULT_MODELS["claude"],
                       DEFAULT_MODELS["agnes"]))
    ap.add_argument("--force", action="store_true", help="overwrite even an approved story")
    ap.add_argument("--list-models", action="store_true", help="list models available for --provider")
    ap.add_argument("--no-critic", action="store_true",
                    help="skip the second pass that checks each image prompt against its narration")
    args = ap.parse_args(argv)

    args.model = args.model or DEFAULT_MODELS[args.provider]
    if args.list_models:
        list_models(args.provider)
        sys.exit(0)
    if not args.channel or not args.brief:
        ap.error("--channel and --brief are required")

    channel = load_channel(args.channel)
    previous = None
    if args.continue_from:
        prev_path = os.path.join(SCENES_DIR, f"{args.continue_from}.json")
        if not os.path.exists(prev_path):
            sys.exit(f"--continue-from: no such story scenes/{args.continue_from}.json")
        previous = json.load(open(prev_path))
        if previous.get("channel") != channel["name"]:
            sys.exit(f"--continue-from: {args.continue_from} is on channel "
                     f"'{previous.get('channel')}', not '{channel['name']}'")
        print(f"Continuing from {args.continue_from} "
              f"(reusing characters: {', '.join(previous['characters'])})")
    source, source_label, source_text, translation = {"brief": args.brief}, None, None, None
    if args.passage:
        translation = channel.get("passage_translation", "kjv")
        source_label, source_text = fetch_passage(args.passage, translation)
        source.update(passage=source_label, translation=translation.upper())
        print(f"Fetched {source_label} ({translation.upper()}, {len(source_text.splitlines())} verses)")
    if args.source_file:
        extra = open(args.source_file, encoding="utf-8").read().strip()
        source_label = f"{source_label} + {os.path.basename(args.source_file)}" if source_label \
            else os.path.basename(args.source_file)
        source_text = f"{source_text}\n\n{extra}" if source_text else extra
        source["file"] = os.path.basename(args.source_file)

    target = int(channel.get("target_duration_s", 55))
    n_scenes = args.scenes or max(3, round(target / SECONDS_PER_SCENE))
    word_budget = int(target * WORDS_PER_SECOND * 0.9)   # leave room for pauses between scenes
    system, user = build_prompt(channel, args.brief, source_label, source_text,
                                n_scenes, word_budget, translation, previous)

    if args.id and os.path.exists(os.path.join(SCENES_DIR, f"{args.id}.json")):
        existing = json.load(open(os.path.join(SCENES_DIR, f"{args.id}.json")))
        if existing.get("status") == "approved" and not args.force:
            sys.exit(f"scenes/{args.id}.json is APPROVED - not overwriting it. Use --force, or a new --id.")

    print(f"Asking {args.provider}/{args.model} for {n_scenes} scenes, ~{word_budget} words ({channel['display_name']})...")
    story, errs, critic_only, raw = None, [], False, None
    # Agnes: fast, free, no per-minute token cap - so more tries, and each retry sees its previous answer
    # (it fixes that draft instead of writing a new one with new mistakes). Groq's token cap can't take that.
    revise = args.provider == "agnes"
    attempts = AGNES_ATTEMPTS if revise else MAX_ATTEMPTS
    for attempt in range(1, attempts + 1):
        msg = user
        if errs and revise and raw and "_raw" not in raw:
            msg += ("\nYOUR PREVIOUS ANSWER (JSON):\n" + json.dumps(raw, ensure_ascii=False)
                    + "\nRevise THAT answer: keep everything that was fine, change only what fixes these problems:\n"
                    + "\n".join(f"- {e}" for e in errs))
        elif errs:
            msg += ("\nYOUR PREVIOUS ANSWER HAD THESE PROBLEMS - fix all of them:\n"
                    + "\n".join(f"- {e}" for e in errs))
        raw = call_llm(args.provider, args.model, system, msg)
        if "_raw" in raw:
            errs = ["response was not valid JSON"]
        else:
            sid = args.id or slugify(raw.get("title", "")) or "story"
            story = to_story(raw, sid, channel, source, previous)
            add_cta(story, channel)
            errs = draft_problems(story, raw, channel, previous, source_text if args.passage else None,
                                  n_scenes, word_budget)
        critic_only = False
        if not errs and not args.no_critic:
            print("  checking each picture against its narration...")
            errs = [f"PICTURE DOESN'T MATCH THE STORY - {c}" for c in
                    critique(args.provider, args.model, story, source_text)]
            critic_only = bool(errs)
        if not errs:
            break
        print(f"  attempt {attempt}: {len(errs)} problem(s): " + "; ".join(errs[:4]))
    if errs and not critic_only:
        sys.exit(f"{args.provider} didn't produce a valid story after "
                 f"{attempts} tries:\n  " + "\n  ".join(errs))
    leftover = errs     # only picture/narration doubts left: save the draft, but say so

    out = os.path.join(SCENES_DIR, f"{story['story']}.json")
    if os.path.exists(out) and not args.id:
        existing = json.load(open(out))
        if existing.get("status") == "approved" and not args.force:
            sys.exit(f"scenes/{story['story']}.json is APPROVED - not overwriting it. "
                     f"Use --force, or pass a new --id.")
    os.makedirs(SCENES_DIR, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(story, f, indent=2, ensure_ascii=False)
        f.write("\n")

    words = sum(len(s["narration"].split()) for s in story["scenes"])
    print(f"\nWrote {out}  (DRAFT)")
    print(f"  \"{story['title']}\" - {len(story['scenes'])} scenes, {words} words "
          f"(~{words / WORDS_PER_SECOND:.0f}s spoken)")
    print(f"  characters: {', '.join(story['characters'])}")
    for s in story["scenes"]:
        print(f"\n  [{s['id']}] {s['narration']}")
    if leftover:
        print("\nThe picture check still has doubts - fix these shots before approving:")
        for e in leftover:
            print(f"  - {e.split(' - ', 1)[-1]}")
    print("\nNext: read it (check every fact against the source), edit if needed, then set "
          "\"status\": \"approved\" and run python make_images.py")


if __name__ == "__main__":
    main()
