"""
Runs ON YOUR LAPTOP. The story engine: scripts that tell a gripping story (hook, tension, turns,
payoff) instead of reading verses, drawing on several kinds of source, each labelled honestly.
Reached through script.py:

    python ideas.py --channel bible --n 20  # hidden-angle ideas -> ideas/bible.md (table)
    python script.py init ehud/part1 --channel bible --idea 3      # from row 3: title, angle, hook, passage
    python script.py init joseph/part1 --channel bible --passage "Genesis 37:1-11" --title "Joseph's Dreams"
        # -> stories/joseph/part1/research.md (you fill it in) + sources.json (the passage, cached)
    python script.py beats joseph/part1     # pass 1 -> stories/joseph/part1/beats.json (read/edit it)
    python script.py write joseph/part1     # pass 2 -> scenes/joseph_part1.json (DRAFT); runs beats if missing
    python checks.py joseph_part1 [--approve]

Inputs: the channel profile ("angle" block: promise, story types, what to avoid; "engine" block: rules,
tiers, structure and sections per format, word budgets), the passage (bible-api.com, cached in sources.json), research.md, 2-3 hand-written gold
scripts in examples/<channel>/*.md, optional examples/<channel>/lessons.md, and the format.
Each scene's narration is made of "segments", each with a tier (scripture / history / tradition /
drama on the bible channel) so what comes from where stays visible - and checkable (checks.py).
Pass 1 starts from the research file's hook and tracks open loops (questions planted and answered); pass 2
writes one scene per beat, lists the loops in the story's "open_loops", and reuses the channel's characters
and places so far.

LLM: Gemini free tier by default; if it fails and GROQ_API_KEY is set (and you didn't pick a
--provider), the same request goes to Groq. --provider gemini|groq|claude|agnes picks one explicitly.
"""
import json, os, re, sys, time
import script as v1
import checks
from common import (SCENES_DIR, char_desc, image_problems, load_channel, ref_base, ref_info,
                    validate_story)

HERE = os.path.dirname(os.path.abspath(__file__))
STORIES_DIR = os.path.join(HERE, "stories")
EXAMPLES_DIR = os.path.join(HERE, "examples")
MAX_ATTEMPTS = 3
MAX_EXAMPLES, EXAMPLE_CHARS = 3, 6000
SECTIONS = {   # research.md heading (start, lower case) -> key; older headings still work
    "what people think they know": "known", "what the text actually says": "scripture",
    "history & culture": "history", "tradition": "tradition", "the surprising detail": "surprise",
    "myths and doctrinal traps": "avoid",
    "scripture notes": "scripture", "angle": "angle", "things not to say": "avoid"}

TEMPLATE = """# {title}
angle_type: {angle_type}
passage: {passage}
hook: {hook}
channel: {channel}
format: {format}
previous: {previous}

## What people think they know
<!-- The version most viewers carry around (or "nothing - they've never heard of it"). The gap between this
     and the text is the video. -->

## What the text actually says (key verses)
<!-- Who, what, in what order, with verse refs. Only what the passage says. -->

## History & culture (with source links)
<!-- One note per line, each with its source: "Shepherds were... (https://...)" -->

## Tradition (exact source: e.g. "Book of Jasher 6", "Josephus, Antiquities 1.3")
<!-- Only traditions you are happy to say out loud, attributed. Exact source on every line. -->

## The surprising detail / open question
<!-- The one thing that makes people stop scrolling, or the question they can't leave without answering. -->

## Myths and doctrinal traps to avoid
<!-- e.g. "the coat was not 'technicolor' - the KJV says 'of many colours'"; no denominational verdicts -->
"""


# ---------- Episode folder ----------
def ep_paths(ep):
    """'joseph/part1' -> (series, ep, story id, folder)."""
    parts = [p for p in ep.strip("/").split("/") if p]
    if len(parts) != 2 or not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", p) for p in parts):
        sys.exit(f"Episode must be <series>/<ep> in lower case, e.g. joseph/part1 (got {ep!r})")
    series, name = parts
    return series, name, f"{series}_{name}", os.path.join(STORIES_DIR, series, name)


def parse_research(path):
    if not os.path.exists(path):
        sys.exit(f"No {os.path.relpath(path, HERE)} - run python script.py init <series>/<ep> first")
    text = open(path, encoding="utf-8").read()
    clean = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    head, _, body = clean.partition("\n## ")
    info = {"title": "", "sections": {}, "text": clean.strip()}
    for line in head.splitlines():
        if line.startswith("# "):
            info["title"] = line[2:].strip()
        elif ":" in line:
            k, v = line.split(":", 1)
            if v.strip() and v.strip().lower() not in ("none", "-"):
                info[k.strip().lower()] = v.strip()
    for chunk in ("## " + body).split("\n## ") if body else []:
        heading, _, content = chunk.removeprefix("## ").partition("\n")
        key = next((v for k, v in SECTIONS.items() if heading.lower().startswith(k)), None)
        if key:
            info["sections"][key] = content.strip()
    return info


def load_sources(folder, passage, translation):
    """The passage from sources.json, fetched from bible-api.com the first time (or if it changed)."""
    p = os.path.join(folder, "sources.json")
    if os.path.exists(p):
        src = json.load(open(p))
        if src.get("request") == passage and src.get("translation", "").lower() == translation.lower():
            return src
    label, text = v1.fetch_passage(passage, translation)
    verses = [m.group(1) for m in re.finditer(r"^(.+? \d+:\d+) ", text, re.M)]
    src = {"request": passage, "passage": label, "translation": translation.upper(), "text": text,
           "verses": verses, "fetched": time.strftime("%Y-%m-%d"),
           "url": f"https://bible-api.com/{passage}?translation={translation}"}
    os.makedirs(folder, exist_ok=True)
    json.dump(src, open(p, "w"), indent=2, ensure_ascii=False)
    print(f"Fetched {label} ({translation.upper()}, {len(verses)} verses) -> {os.path.relpath(p, HERE)}")
    return src


def gold_examples(channel):
    d = os.path.join(EXAMPLES_DIR, channel["name"])
    files = sorted(f for f in os.listdir(d) if f.endswith(".md") and f.lower() not in ("lessons.md", "readme.md")) \
        if os.path.isdir(d) else []
    out = [(f, open(os.path.join(d, f), encoding="utf-8").read().strip()[:EXAMPLE_CHARS]) for f in files[:MAX_EXAMPLES]]
    lessons = os.path.join(d, "lessons.md")
    return out, (open(lessons, encoding="utf-8").read().strip() if os.path.exists(lessons) else "")


def load_previous(sid, channel):
    if not sid:
        return None
    p = os.path.join(SCENES_DIR, f"{sid}.json")
    if not os.path.exists(p):
        sys.exit(f"previous: no such story scenes/{sid}.json")
    prev = json.load(open(p))
    if prev.get("channel") != channel["name"]:
        sys.exit(f"previous: {sid} is on channel '{prev.get('channel')}', not '{channel['name']}'")
    return prev


# ---------- LLM with Groq fallback ----------
class LLM:
    def __init__(self, provider=None, model=None):
        self.explicit = provider is not None
        self.provider = provider or v1.DEFAULT_PROVIDER
        self.model = model or v1.DEFAULT_MODELS[self.provider]

    def __call__(self, system, user, schema, light=False):
        try:
            return v1.call_llm(self.provider, self.model, system, user, schema=schema, light=light)
        except SystemExit as e:
            if self.explicit or self.provider == "groq" or not os.environ.get("GROQ_API_KEY"):
                raise
            print(f"  {self.provider} failed ({e.code}) - falling back to Groq "
                  f"(free; its drafts need extra checking against the source)")
            self.provider, self.model = "groq", v1.DEFAULT_MODELS["groq"]
            return v1.call_llm(self.provider, self.model, system, user, schema=schema, light=light)

    def __str__(self):
        return f"{self.provider}/{self.model}"

    def attempts(self):
        """Agnes is fast and free with no token cap: more tries (see script.AGNES_ATTEMPTS)."""
        return v1.AGNES_ATTEMPTS if self.provider == "agnes" else MAX_ATTEMPTS

    def retry_msg(self, user, raw, errs, what="ANSWER"):
        """The next request. On Agnes it carries the previous answer to revise, so a retry fixes
        that answer instead of writing a new one with new mistakes (Groq's token cap can't take it)."""
        if not errs:
            return user
        listed = "\n".join(f"- {e}" for e in errs)
        if self.provider == "agnes" and raw and "_raw" not in raw:
            return (user + f"\nYOUR PREVIOUS {what} (JSON):\n" + json.dumps(raw, ensure_ascii=False)
                    + "\nRevise THAT answer: keep everything that was fine, change only what fixes these problems:\n"
                    + listed)
        return user + f"\nYOUR PREVIOUS {what} HAD THESE PROBLEMS - fix all of them:\n" + listed


# ---------- Shared prompt pieces ----------
def engine_of(channel):
    eng = channel.get("engine")
    if not eng:
        sys.exit(f"Channel '{channel['name']}' has no \"engine\" block (rules, tiers, formats) - see channels/bible.json")
    return eng


def fmt_of(channel, research):
    fmt = research.get("format") or channel.get("format", "short")
    spec = engine_of(channel).get("formats", {}).get(fmt)
    if not spec:
        sys.exit(f"format '{fmt}' has no entry in the channel's engine.formats ({', '.join(engine_of(channel).get('formats', {}))})")
    return fmt, spec


def angle_text(channel, research):
    """The channel's 'angle' block (its promise, story types, what to avoid) and this episode's angle."""
    a = channel.get("angle")
    if not a:
        return ""
    types = {t["type"]: t for t in a.get("story_types", [])}
    mine = types.get(research.get("angle_type", ""))
    out = f"CHANNEL PROMISE: {a['promise']}\n"
    if mine:
        out += (f"THIS EPISODE'S ANGLE: {mine['type']} - {mine['desc']} (like: {', '.join(mine.get('examples', []))}). "
                f"Build everything around that angle; the research file's surprising detail is the centre.\n")
    else:
        out += "STORY TYPES: " + "; ".join(f"{t['type']} = {t['desc']}" for t in a.get("story_types", [])) + "\n"
    if a.get("avoid"):
        out += "NEVER: " + "; ".join(a["avoid"]) + ".\n"
    return out


def tiers_text(eng):
    return "\n".join(f"- {name}: {t['means']}" + (" (needs 'ref': the verse)" if t.get("needs") == "ref" else
                                                  " (needs 'cite': its exact source)" if t.get("needs") == "cite" else "")
                     + (" - always say where it comes from in the same segment" if t.get("attribution") else "")
                     for name, t in eng["tiers"].items())


def context(research, sources, channel, previous):
    """The user message every pass shares: research, passage, examples, lessons, series so far."""
    examples, lessons = gold_examples(channel)
    out = f"RESEARCH FILE (written by the channel's editor - its facts, angle and warnings come first):\n<<<\n{research['text']}\n>>>\n"
    out += f"\nPASSAGE ({sources['passage']}, {sources['translation']}) - the only scripture; never contradict it:\n<<<\n{sources['text']}\n>>>\n"
    for name, text in examples:
        out += f"\nGOLD SCRIPT ({name}) - match this storytelling quality and voice, not its content:\n<<<\n{text}\n>>>\n"
    if lessons:
        out += f"\nLESSONS FROM EARLIER EPISODES:\n<<<\n{lessons}\n>>>\n"
    if previous:
        recap = " ".join(s["narration"] for s in previous["scenes"])
        out += (f"\nTHIS IS THE NEXT EPISODE of a series. Previous episode: \"{previous['title']}\". Its narration "
                f"(continuity only - don't retell it):\n<<<\n{recap}\n>>>\n")
    return out


# ---------- Pass 1: beat sheet ----------
def sections_of(spec):
    return spec.get("sections") or []


def beats_schema(eng, spec):
    secs = sections_of(spec)
    return {"type": "object", "properties": {"beats": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "description": "1, 2, 3... in order"},
            "section": {"type": "string", "enum": secs} if secs else {"type": "string"},
            "job": {"type": "string", "enum": eng["beat_jobs"]},
            "emotion": {"type": "string", "description": "what the viewer should feel"},
            "what": {"type": "string", "description": "what happens, concretely, in 1-2 lines"},
            "tier_sources": {"type": "array", "items": {"type": "string", "enum": list(eng["tiers"])}},
            "refs": {"type": "array", "items": {"type": "string"}, "description": "verse refs from the passage, e.g. Genesis 37:3"},
            "cites": {"type": "array", "items": {"type": "string"},
                      "description": "exact sources from the research notes for history/tradition"},
            "loops_opened": {"type": "array", "items": {"type": "object", "properties": {
                "id": {"type": "string", "description": "L1, L2, ..."},
                "question": {"type": "string", "description": "the question now in the viewer's head"}},
                "required": ["id", "question"]}},
            "loops_closed": {"type": "array", "items": {"type": "string"}, "description": "ids of loops answered here"},
            "seconds": {"type": "number", "description": "this beat's share of the running time"}},
        "required": ["id", "section", "job", "emotion", "what", "tier_sources", "refs", "cites",
                     "loops_opened", "loops_closed", "seconds"]}}},
        "required": ["beats"]}


def duration_text(spec):
    lo, hi = spec["seconds"]
    return f"{lo}-{hi} s" if hi < 300 else f"{lo // 60}-{hi // 60} min"


def beats_prompt(channel, fmt, spec, research):
    eng = engine_of(channel)
    n = channel["narrator"]
    structure = "\n".join(spec["structure"])
    secs = sections_of(spec)
    hook = research.get("hook") or ("none chosen - write the strongest one from the research file's surprising "
                                    "detail / open question")
    return f"""You plan narrated videos for the channel "{channel['display_name']}". This is PASS 1: the beat sheet only.

{eng['system_rule']}
{angle_text(channel, research)}
NARRATOR: {n['persona']}. TONE: {n['tone']}.

RULES:
{chr(10).join('- ' + r for r in eng['rules'])}

SOURCE TIERS (label each beat with every tier it draws on):
{tiers_text(eng)}

Build a beat sheet for a {fmt} video ({duration_text(spec)}). Start from the chosen hook.

Structure for {fmt}: {structure}
Each beat's 'section' says which part of that structure it is ({', '.join(secs)}), in that order; every part
appears at least once. A new turn or reveal every {spec['turn_every_s'][0]}-{spec['turn_every_s'][1]} seconds.

For each beat return: id, section, job ({'/'.join(eng['beat_jobs'])}), emotion, what happens (1-2 lines),
tier sources used (with verse refs from the PASSAGE in 'refs', or citations from the research notes in 'cites'),
and open loops opened (a question now in the viewer's head, with an id) or closed (ids answered in this beat),
and seconds (the beats add up to the format's length).
{"Every loop opened must be closed by the payoff." if fmt == "short" else "Every loop must be closed by the end, except one the tease opens for the next episode."}
Events from the passage stay in their real order; history and tradition only from the research file.

Every beat must earn its place: if it doesn't create curiosity, tension or feeling, cut it. Return JSON.

Chosen hook: {hook}"""


def loop_problems(beats, fmt):
    """Open loops: closed only after being opened; all closed at the end (a long tease may open one)."""
    errs, opened, closed = [], {}, set()
    for i, b in enumerate(beats, 1):
        for c in b.get("loops_closed") or []:
            if c not in opened:
                errs.append(f"beat {i}: closes loop {c}, which no earlier beat opened")
            closed.add(c)
        for o in b.get("loops_opened") or []:
            opened.setdefault(o.get("id"), (i, o.get("question", ""), b.get("job")))
    if not opened:
        errs.append("no open loops - the hook must plant a question the viewer needs answered")
    for lid, (i, q, job) in opened.items():
        if lid not in closed and not (fmt == "long" and job == "tease"):
            errs.append(f"loop {lid} (\"{q[:60]}\", opened in beat {i}) is never closed")
    return errs


def beat_problems(beats, eng, fmt, spec, sources, research):
    errs = []
    if not beats:
        return ["no beats"]
    jobs = [b.get("job") for b in beats]
    if jobs[0] != "hook":
        errs.append(f"the first beat must be the 'hook' (got '{jobs[0]}')")
    last = "tease" if fmt == "long" else "payoff"
    if jobs[-1] != last:
        errs.append(f"a {fmt} ends with the '{last}' beat")
    if "turn" not in jobs:
        errs.append("no 'turn' beat - every story needs the moment everything changes")
    secs = sections_of(spec)
    if secs:
        got = [b.get("section") for b in beats]
        idx = [secs.index(x) if x in secs else -1 for x in got]
        if -1 in idx:
            errs.append(f"unknown section(s) {sorted({x for x in got if x not in secs})} - use {', '.join(secs)}")
        elif idx != sorted(idx):
            errs.append(f"sections out of order - they go {' -> '.join(secs)}")
        missing = [x for x in secs if x not in got]
        if missing:
            errs.append(f"missing part(s) of the structure: {', '.join(missing)}")
        for sec, n in (spec.get("min_turns") or {}).items():
            k = sum(1 for b in beats if b.get("section") == sec and b.get("job") in ("turn", "reveal"))
            if k < n:
                errs.append(f"{sec} needs at least {n} turns (job 'turn' or 'reveal'), has {k}")
    total = sum(float(b.get("seconds") or 0) for b in beats)
    lo, hi = spec["seconds"]
    if not lo * 0.9 <= total <= hi * 1.1:
        errs.append(f"beats add up to {total:.0f} s; a {fmt} is {lo}-{hi} s")
    # longest stretch without a hook/turn/reveal, and which beats it spans (so the fix is clear)
    t, last_t, last_i, worst, span = 0.0, 0.0, 0, 0.0, None
    for i, b in enumerate(beats, 1):
        if b.get("job") in ("hook", "turn", "reveal"):
            if t - last_t > worst:
                worst, span = t - last_t, (last_i + 1, i - 1)
            last_t, last_i = t, i
        t += float(b.get("seconds") or 0)
    if t - last_t > worst:
        worst, span = t - last_t, (last_i + 1, len(beats))
    if worst > spec["turn_every_s"][1] * 1.25:
        a, z = span
        errs.append(f"{worst:.0f} s pass with no turn or reveal (beats {a}-{z}) - add one at least every "
                    f"{spec['turn_every_s'][1]} s: give one of beats {a}-{z} the job 'turn' or 'reveal' "
                    f"(a real change in the passage), keeping its section")
    errs += loop_problems(beats, fmt)
    known = set(sources.get("verses", []))
    for i, b in enumerate(beats, 1):
        for r in b.get("refs") or []:
            m = re.match(r"\s*(.+? \d+:\d+)", r)
            if known and m and m.group(1) not in known:
                errs.append(f"beat {i}: ref {r} isn't in the passage ({sources['passage']})")
        for tier in b.get("tier_sources") or []:
            if tier in ("tradition", "history") and not research["sections"].get(tier):
                errs.append(f"beat {i}: uses {tier} but the research file has no {tier} notes - only use what it gives")
        if any(t in ("tradition", "history") for t in b.get("tier_sources") or []) and not b.get("cites"):
            errs.append(f"beat {i}: uses history/tradition but gives no 'cites' from the research notes")
    return errs


def beat_line(i, b):
    loops = "".join(f" +{o['id']}" for o in b.get("loops_opened") or []) + \
        "".join(f" -{c}" for c in b.get("loops_closed") or [])
    src = "+".join(b.get("tier_sources") or []) + ("; " + ", ".join(b["refs"]) if b.get("refs") else "") + \
        ("; " + ", ".join(b["cites"]) if b.get("cites") else "")
    return (f"{i}. [{b.get('section', '')}/{b['job']}, ~{float(b.get('seconds') or 0):.0f} s, {b['emotion']}; {src}]"
            f"{' loops' + loops if loops else ''} {b['what']}")


def make_beats(ep, llm, force=False):
    series, name, sid, folder = ep_paths(ep)
    research = parse_research(os.path.join(folder, "research.md"))
    channel = load_channel(research.get("channel") or sys.exit("research.md needs a 'channel:' line"))
    eng = engine_of(channel)
    fmt, spec = fmt_of(channel, research)
    out = os.path.join(folder, "beats.json")
    if os.path.exists(out) and not force:
        print(f"{os.path.relpath(out, HERE)} exists - using it (--force to redo the beat sheet)")
        return json.load(open(out))
    sources = load_sources(folder, research.get("passage") or sys.exit("research.md needs a 'passage:' line"),
                           channel.get("passage_translation", "kjv"))
    previous = load_previous(research.get("previous"), channel)
    system = beats_prompt(channel, fmt, spec, research)
    user = context(research, sources, channel, previous)
    print(f"Pass 1 (beats) with {llm}: {fmt}, {duration_text(spec)}, hook: {research.get('hook') or '(from the research)'}")
    errs, raw, attempt = [], None, 0
    while attempt < llm.attempts():
        attempt += 1
        msg = llm.retry_msg(user, raw, errs, "BEAT SHEET")
        raw = llm(system, msg, beats_schema(eng, spec))
        beats = raw.get("beats") if "_raw" not in raw else None
        errs = [("response was cut off (too long)" if "max_tokens" in str(raw.get("_raw")) else "response was not valid JSON")]
        errs = errs if beats is None else []
        errs = errs or beat_problems(beats, eng, fmt, spec, sources, research)
        if not errs:
            break
        print(f"  attempt {attempt}: {len(errs)} problem(s): " + "; ".join(errs[:4]))
    if errs:
        sys.exit(f"{llm} didn't produce a usable beat sheet after {attempt} tries:\n  " + "\n  ".join(errs))
    doc = {"story": sid, "series": series, "format": fmt, "passage": sources["passage"], "model": str(llm),
           "created": time.strftime("%Y-%m-%d %H:%M"), "beats": beats}
    json.dump(doc, open(out, "w"), indent=2, ensure_ascii=False)
    print(f"\nWrote {os.path.relpath(out, HERE)}:")
    for i, b in enumerate(beats, 1):
        print("  " + beat_line(i, b))
        for o in b.get("loops_opened") or []:
            print(f"        opens {o['id']}: {o['question']}")
    print("Edit it if you like, then: python script.py write " + ep)
    return doc


# ---------- Pass 2: the script ----------
def script_schema(eng, channel):
    eras = sorted(channel.get("visual", {}).get("era_text", {}))
    shot = v1.SCHEMA["properties"]["scenes"]["items"]["properties"]["shot"]
    quote = v1.SCHEMA["properties"]["scenes"]["items"]["properties"]["quote"]
    era = {"type": "string", "enum": eras} if eras else {"type": "string"}
    named = v1.SCHEMA["properties"]["characters"]
    return {"type": "object", "properties": {
        "title": {"type": "string"},
        "era": era,
        "characters": named, "places": v1.SCHEMA["properties"]["places"],
        "scenes": {"type": "array", "items": {"type": "object", "properties": {
            "beat": {"type": "integer", "description": "1-based number of the beat this scene belongs to"},
            "era": era,
            "segments": {"type": "array", "items": {"type": "object", "properties": {
                "text": {"type": "string"}, "tier": {"type": "string", "enum": list(eng["tiers"])},
                "ref": {"type": "string"}, "cite": {"type": "string"}}, "required": ["text", "tier"]}},
            "shot": shot, "refs": {"type": "array", "items": {"type": "string"}}, "quote": quote},
            "required": ["beat", "segments", "shot", "refs"]}},
        "open_loops": {"type": "array", "items": {"type": "object", "properties": {
            "question": {"type": "string"},
            "opened_scene": {"type": "integer"},
            "answered_scene": {"type": "integer", "description": "the scene that answers it (0 = left for the next episode, long format only)"}},
            "required": ["question", "opened_scene", "answered_scene"]}},
        "sources_used": {"type": "array", "items": {"type": "object", "properties": {
            "tier": {"type": "string", "enum": list(eng["tiers"])}, "cite": {"type": "string"}},
            "required": ["tier", "cite"]}}},
        "required": ["title", "era", "characters", "places", "scenes", "open_loops", "sources_used"]}


def script_prompt(channel, fmt, spec, n_scenes, n_beats, previous, research):
    eng = engine_of(channel)
    n = channel["narrator"]
    lo, hi = spec["words"]
    max_q = int(channel.get("max_quotes", 0))
    tr = channel.get("passage_translation", "kjv").upper()
    quote_rule = (f"At most {max_q} word-for-word quote(s) from the PASSAGE ({tr}), inside “curly quotes”, in a "
                  f"scripture segment, AND that scene's quote field (text = exactly the quoted words, ref, translation "
                  f"\"{tr}\"). No other words in quotation marks anywhere." if max_q else
                  "No quotation marks anywhere; never a quote field.")
    eras = channel.get("visual", {}).get("era_text", {})
    era_rule = ("ERA: pick the story's era (and a scene's 'era' only where the setting changes, e.g. a scene in "
                "Egypt): " + "; ".join(f"{k} = {v.split(':')[0]}" for k, v in eras.items()) + "\n") if eras else ""
    per_beat = ("One scene per beat: exactly {n} scenes, scene k = beat k.".format(n=n_scenes) if n_scenes == n_beats else
                f"One scene per beat, splitting a long beat into 2-3 scenes: exactly {n_scenes} scenes for {n_beats} beats.")
    hidden = ", ".join((eng.get("faceless") or {}).get("placeholders", [])) or "God, Jesus"
    return f"""You write narrated video scripts for the channel "{channel['display_name']}". This is PASS 2: write the
narration from the BEAT SHEET as story.json scenes.

{eng['system_rule']}
{angle_text(channel, research)}
NARRATOR: {n['persona']}. TONE: {n['tone']}.

RULES:
{chr(10).join('- ' + r for r in eng['rules'])}

SOURCE TIERS - every sentence belongs to exactly one, and is labelled with it:
{tiers_text(eng)}

QUOTES: {quote_rule}

- {per_beat} Each scene's 'beat' = its beat's id.
- Each scene: narration split into segments, each tagged with its tier (scripture/history/tradition/drama) and
  'ref' (scripture: the verse) or 'cite' (history/tradition: the exact source from the research notes). Read in
  order the segments ARE the narration. A tradition segment says its source out loud ("According to ...").
- Word budget: {lo}-{hi} words in total. Read-aloud pace ~150 words/min - count them.
- Spoken storyteller voice: clear, natural sentences of varied length, plain words. Spell out numbers. No headings, emojis, stage
  directions, "In this video", or chapter references. The first words of scene 1 are the hook itself.
- Write the image as a visual moment (who, where, action, light), using {{CHARACTER}} and {{LOCATION}}
  placeholders from the characters and places blocks. Never show God; never show Jesus's face ({hidden}: seen
  from behind, in silhouette, or only hands/feet).
- Fill open_loops with each question the script raises (from the beat sheet's loops) and the scene that answers
  it{"" if fmt == "short" else " (0 only for the one the tease leaves for the next episode)"}.
- Make the last line land: the payoff echoes the hook{"" if fmt == "short" else ", and the tease makes the next episode unmissable"}.
- sources_used: every cite you used, once, with its tier. refs: the verses each scene draws on; [] when none.
{era_rule}
{v1.image_rules(channel, previous)}

Return JSON matching the story.json schema exactly."""


def registry(channel, previous, sid):
    """Characters and places so far on this channel: every story's, newest last, the previous episode's
    on top - so a person who appears again keeps the same look."""
    chars, places = {}, {}
    files = sorted((p for p in (os.path.join(SCENES_DIR, f) for f in os.listdir(SCENES_DIR)) if p.endswith(".json")),
                   key=os.path.getmtime) if os.path.isdir(SCENES_DIR) else []
    for p in files:
        try:
            st = json.load(open(p))
        except (OSError, json.JSONDecodeError):
            continue
        if st.get("channel") != channel["name"] or st.get("story") == sid:
            continue
        chars.update({k: char_desc(v) for k, v in (st.get("characters") or {}).items()})
        places.update(st.get("places") or {})
    if previous:
        chars.update({k: char_desc(v) for k, v in previous["characters"].items()})
        places.update(previous.get("places") or {})
    return chars, places


def scene_beat_problems(story, n_beats, fmt):
    errs, seen = [], []
    for sc in story["scenes"]:
        b = sc.get("beat")
        if not isinstance(b, int) or not 1 <= b <= n_beats:
            errs.append(f"scene {sc['id']}: 'beat' must be a beat id 1-{n_beats} (got {b!r})")
        else:
            seen.append(b)
    if seen != sorted(seen):
        errs.append("scenes must follow the beats in order")
    for k in range(1, n_beats + 1):
        c = seen.count(k)
        if c == 0:
            errs.append(f"beat {k} has no scene")
        elif c > (1 if fmt == "short" else 3):
            errs.append(f"beat {k} has {c} scenes (max {1 if fmt == 'short' else 3})")
    return errs


def to_engine_story(raw, sid, series, channel, research, sources, fmt, previous, folder):
    """The pass-2 answer -> a story (the v1 format plus segments, tiers, era, series)."""
    eras = channel.get("visual", {}).get("era_text", {})
    flat = dict(raw)
    flat["scenes"] = []
    seg_lists = []
    for sc in raw.get("scenes") or []:
        segs = [{k: (" ".join(str(g[k]).split()) if k == "text" else str(g[k]).strip())
                 for k in ("text", "tier", "ref", "cite") if g.get(k) not in (None, "")}
                for g in sc.get("segments") or [] if str(g.get("text", "")).strip()]
        seg_lists.append(segs)
        flat["scenes"].append({**sc, "narration": " ".join(g["text"] for g in segs)})
    source = {"passage": sources["passage"], "translation": sources["translation"],
              "research": os.path.relpath(folder, HERE)}
    story = v1.to_story(flat, sid, channel, source, previous)
    story["series"] = series
    story["passage"] = sources["passage"]
    story["research"] = os.path.relpath(folder, HERE)
    if fmt != channel.get("format", "short"):
        story["format"] = fmt
    if raw.get("era") in eras:
        story["era"] = raw["era"]
    else:
        import prompting
        guess = prompting.story_era(story, channel.get("visual", {}))
        if guess in eras:
            story["era"] = guess
    for scene, segs, sc in zip(story["scenes"], seg_lists, raw.get("scenes") or []):
        scene["segments"] = segs
        if isinstance(sc.get("beat"), int):
            scene["beat"] = sc["beat"]
        if sc.get("era") in eras and sc.get("era") != story.get("era"):
            scene["era"] = sc["era"]
    seen, used = set(), []
    for x in raw.get("sources_used") or []:
        key = (str(x.get("tier", "")).strip(), str(x.get("cite", "")).strip())
        if all(key) and key not in seen:
            seen.add(key)
            used.append({"tier": key[0], "cite": key[1]})
    story["sources_used"] = used
    story["open_loops"] = [{"question": " ".join(str(x.get("question", "")).split()),
                            "opened_scene": x.get("opened_scene"), "answered_scene": x.get("answered_scene")}
                           for x in raw.get("open_loops") or [] if str(x.get("question", "")).strip()]
    for k in ("angle_type", "hook"):
        if research.get(k):
            story[k] = research[k]
    # characters as {"desc", "refs"}: refs = the approved portrait (refs/<channel>/<NAME>.png) if there is one
    chars = {}
    for name, val in story["characters"].items():
        if isinstance(val, dict):
            chars[name] = val
            continue
        base = ref_base(name, story["characters"])
        chars[name] = {"desc": val, "refs": [f"{base}.png"] if ref_info(channel["name"], base) else []}
    story["characters"] = chars
    return story


SCRIPTURE_CRITIC = """You check a narrated script before it is recorded. Every segment is labelled with a SOURCE TIER:
{tiers}

Report a segment ONLY for a real problem:
- it contradicts the PASSAGE (wrong person, order, number, place or outcome);
- a non-scripture segment adds an event, name, number or line of dialogue the passage doesn't give, or could
  be mistaken for something the passage says;
- a history or tradition claim that isn't in the RESEARCH FILE, or a cite that doesn't match it;
- anything the research file's myths / traps / "things NOT to say" list forbids;
{extra}
NOT problems: vivid sensory description, pacing, tone, word choice, a moment told in your own words.
Most good scripts have NO problems: return an empty list unless you are sure. For each, a one-sentence fix."""

CRITIC_SCHEMA = {"type": "object", "properties": {"problems": {"type": "array", "items": {
    "type": "object", "properties": {"scene": {"type": "integer"}, "problem": {"type": "string"},
                                     "fix": {"type": "string"}}, "required": ["scene", "problem", "fix"]}}},
    "required": ["problems"]}


def source_critique(llm, story, channel, research, sources):
    eng = engine_of(channel)
    extra = "".join(f"- {r}\n" for r in eng.get("critic_rules", []))
    system = SCRIPTURE_CRITIC.format(tiers=tiers_text(eng), extra=extra)
    body = "\n\n".join(f"SCENE {s['id']}:\n" + "\n".join(
        f"  [{g['tier']}{' ' + g.get('ref', '') if g.get('ref') else ''}{' cite: ' + g['cite'] if g.get('cite') else ''}] {g['text']}"
        for g in s["segments"]) for s in story["scenes"])
    user = (f"PASSAGE ({sources['passage']}):\n<<<\n{sources['text']}\n>>>\n\nRESEARCH FILE:\n<<<\n{research['text']}\n>>>\n"
            f"\nSCRIPT:\n{body}\n")
    raw = llm(system, user, CRITIC_SCHEMA, light=True)
    if "_raw" in raw:
        print("  (source check returned no usable answer - skipped)")
        return []
    ids = {s["id"] for s in story["scenes"]}
    return [f"scene {p.get('scene')}: {str(p.get('problem', '')).strip()} FIX: {str(p.get('fix', '')).strip()}"
            for p in raw.get("problems") or [] if p.get("scene") in ids and str(p.get("problem", "")).strip()]


def write_script(ep, llm, force=False, no_critic=False, redo_beats=False):
    series, name, sid, folder = ep_paths(ep)
    research = parse_research(os.path.join(folder, "research.md"))
    channel = load_channel(research.get("channel") or sys.exit("research.md needs a 'channel:' line"))
    eng = engine_of(channel)
    fmt, spec = fmt_of(channel, research)
    out = os.path.join(SCENES_DIR, f"{sid}.json")
    if os.path.exists(out) and json.load(open(out)).get("status") == "approved" and not force:
        sys.exit(f"scenes/{sid}.json is APPROVED - not overwriting it (--force to redraft)")
    beats = make_beats(ep, llm, force=redo_beats)["beats"]
    sources = load_sources(folder, research["passage"], channel.get("passage_translation", "kjv"))
    previous = load_previous(research.get("previous"), channel)
    seconds = sum(float(b.get("seconds") or 0) for b in beats)
    n_beats = len(beats)
    n_scenes = n_beats if fmt == "short" else \
        min(3 * n_beats, max(n_beats, round(seconds / spec["seconds_per_scene"])))
    system = script_prompt(channel, fmt, spec, n_scenes, n_beats, previous, research)
    beat_text = "\n".join(beat_line(i, b) for i, b in enumerate(beats, 1))
    user = context(research, sources, channel, previous) + f"\nBEAT SHEET (follow it in order):\n{beat_text}\n"
    reg_chars, reg_places = registry(channel, previous, sid)
    if reg_chars or reg_places:
        user += ("\nCHARACTERS/LOCATIONS SO FAR on this channel - anyone or any place that appears again keeps the "
                 "same NAME and its description copied exactly (include it in your characters/places):\n"
                 + "".join(f"- {k}: {v}\n" for k, v in reg_chars.items())
                 + "".join(f"- place {k}: {v}\n" for k, v in reg_places.items()))
    print(f"Pass 2 (script) with {llm}: {n_scenes} scenes for {n_beats} beats, {spec['words'][0]}-{spec['words'][1]} words...")
    story, errs, critic_only, raw, attempt = None, [], False, None, 0
    while attempt < llm.attempts():
        attempt += 1
        msg = llm.retry_msg(user, raw, errs)
        raw = llm(system, msg, script_schema(eng, channel))
        critic_only = False
        if "_raw" in raw:
            errs = ["response was cut off (too long)" if "max_tokens" in str(raw["_raw"]) else "response was not valid JSON"]
        else:
            story = to_engine_story(raw, sid, series, channel, research, sources, fmt, previous, folder)
            errs = validate_story(story, source_text=sources["text"])
            new_chars = [k for k, v in story["characters"].items() if reg_chars.get(k) != char_desc(v)]
            errs += image_problems(story, channel, new_characters=new_chars)
            errs += v1.age_problems(story, new_chars)
            errs += checks.run(story, channel, passage_text=sources["text"])
            cams = [(sc.get("shot") or {}).get("camera") for sc in raw.get("scenes") or []]
            errs += [f"scenes {i} and {i + 1} both use '{c}' - vary the camera"
                     for i, (c, d) in enumerate(zip(cams, cams[1:]), 1) if c and c == d]
            if len(story["scenes"]) != n_scenes:
                errs.append(f"expected {n_scenes} scenes, got {len(story['scenes'])}")
            errs += scene_beat_problems(story, n_beats, fmt)
            if not errs and not no_critic:
                print("  checking the script against the passage and research...")
                errs = [f"SOURCE PROBLEM - {c}" for c in source_critique(llm, story, channel, research, sources)]
                print("  checking each picture against its narration...")
                errs += [f"PICTURE DOESN'T MATCH THE STORY - {c}" for c in
                         v1.critique(llm.provider, llm.model, story, sources["text"])]
                critic_only = bool(errs)
        if not errs:
            break
        print(f"  attempt {attempt}: {len(errs)} problem(s): " + "; ".join(errs[:4]))
    if errs and not critic_only:
        sys.exit(f"{llm} didn't produce a valid script after {attempt} tries:\n  " + "\n  ".join(errs))
    os.makedirs(SCENES_DIR, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(story, f, indent=2, ensure_ascii=False)
        f.write("\n")
    words = sum(len(s["narration"].split()) for s in story["scenes"])
    print(f"\nWrote {os.path.relpath(out, HERE)}  (DRAFT)\n  \"{story['title']}\" - {len(story['scenes'])} scenes, "
          f"{words} words (~{words / v1.WORDS_PER_SECOND:.0f}s spoken), era {story.get('era', '-')}")
    for s in story["scenes"]:
        print(f"\n  [{s['id']}] " + " ".join(f"<{g['tier']}> {g['text']}" for g in s["segments"]))
    for lp in story.get("open_loops", []):
        print(f"  loop: {lp['question']}  (scene {lp['opened_scene']} -> "
              f"{'next episode' if lp['answered_scene'] == 0 else 'scene ' + str(lp['answered_scene'])})")
    if story["sources_used"]:
        print("\n  sources used: " + "; ".join(f"{x['tier']}: {x['cite']}" for x in story["sources_used"]))
    if errs:
        print("\nThe checkers still have doubts - fix these before approving:")
        for e in errs:
            print(f"  - {e}")
    print(f"\nNext: read it against the passage and research, edit if needed, then python checks.py {sid} --approve")


# ---------- CLI (via script.py) ----------
def init(ep, channel_name, passage, title, fmt, previous, idea=None, angle_type=None, hook=None):
    series, name, sid, folder = ep_paths(ep)
    channel = load_channel(channel_name)
    engine_of(channel)
    if idea is not None:
        import ideas
        row = next((r for r in ideas.load_ideas(channel["name"]) if r["num"] == idea), None)
        if not row:
            sys.exit(f"No idea #{idea} in ideas/{channel['name']}.md (python ideas.py --channel {channel['name']})")
        passage, title = passage or row["passage"], title or row["title"]
        angle_type, hook = angle_type or row["angle_type"], hook or row["hook"]
        print(f"Idea #{idea}: {row['title']} [{row['angle_type']}] - {row['passage']}\n  sources to check: "
              + "; ".join(row["sources"][1:] or ["-"]))
    if not passage:
        sys.exit("--passage is needed (or --idea N from ideas/<channel>.md)")
    types = [t["type"] for t in channel.get("angle", {}).get("story_types", [])]
    if angle_type and types and angle_type not in types:
        sys.exit(f"--angle-type must be one of {', '.join(types)}")
    if fmt and fmt not in channel["engine"].get("formats", {}):
        sys.exit(f"--format must be one of {', '.join(channel['engine']['formats'])}")
    if previous:
        load_previous(previous, channel)
    path = os.path.join(folder, "research.md")
    os.makedirs(folder, exist_ok=True)
    if os.path.exists(path):
        print(f"{os.path.relpath(path, HERE)} already exists - left as it is")
    else:
        open(path, "w", encoding="utf-8").write(TEMPLATE.format(
            title=title or sid.replace("_", " ").title(), passage=passage, channel=channel["name"],
            format=fmt or channel.get("format", "short"), previous=previous or "none",
            angle_type=angle_type or "", hook=hook or ""))
        print(f"Wrote {os.path.relpath(path, HERE)} - fill it in")
    load_sources(folder, passage, channel.get("passage_translation", "kjv"))
    ex, _ = gold_examples(channel)
    if not ex:
        print(f"NOTE: no gold scripts in examples/{channel['name']}/*.md yet - add 2-3 hand-written ones "
              f"(they set the storytelling bar for every draft)")
    print(f"Then: python script.py beats {ep}   (or straight to: python script.py write {ep})")


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="script.py", description="Story engine: research -> beats -> script")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="make stories/<series>/<ep>/research.md and cache the passage")
    p.add_argument("ep", help="<series>/<ep>, e.g. joseph/part1 (story id joseph_part1)")
    p.add_argument("--channel", required=True)
    p.add_argument("--passage", help='e.g. "Genesis 37:1-11" (taken from --idea if not given)')
    p.add_argument("--idea", type=int, metavar="N", help="start from row N of ideas/<channel>.md (title, angle, hook, passage)")
    p.add_argument("--angle-type", help="hidden_story | world_behind | real_question | tradition | perspective_flip")
    p.add_argument("--hook", help="the chosen hook line")
    p.add_argument("--title")
    p.add_argument("--format", help="short or long (default: the channel's)")
    p.add_argument("--continue-from", metavar="STORY", help="previous episode (characters carry over)")
    for name, help_ in (("beats", "pass 1: beat sheet -> beats.json"), ("write", "pass 2: script -> scenes/<id>.json")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("ep")
        p.add_argument("--provider", choices=v1.PROVIDERS, help="default: Gemini, falling back to Groq")
        p.add_argument("--model")
        p.add_argument("--force", action="store_true", help="beats: redo beats.json; write: overwrite even an approved story")
        if name == "write":
            p.add_argument("--redo-beats", action="store_true", help="make a new beat sheet first")
            p.add_argument("--no-critic", action="store_true", help="skip the source and picture checks by the LLM")
    a = ap.parse_args(argv)
    if a.cmd == "init":
        return init(a.ep, a.channel, a.passage, a.title, a.format, a.continue_from, a.idea, a.angle_type, a.hook)
    llm = LLM(a.provider, a.model)
    if a.cmd == "beats":
        make_beats(a.ep, llm, force=a.force)
    else:
        write_script(a.ep, llm, force=a.force, no_critic=a.no_critic, redo_beats=a.redo_beats)
