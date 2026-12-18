"""
Runs ON YOUR LAPTOP. Automatic checks for story-engine stories (scenes with "segments").
Failures block approval: make_images.py (both backends) refuses an approved story that fails them,
and `--approve` only sets "status": "approved" when everything passes.

    python checks.py joseph_part1             # list problems (exit 1 if any)
    python checks.py joseph_part1 --approve   # you've read it against the source: approve if clean

What is checked (every list and number comes from the channel profile's "engine" block):
  - every quoted string is word for word in the cached passage (stories/<series>/<ep>/sources.json);
  - every segment's tier is one the profile defines, scripture segments carry a "ref", tiers that
    need a source carry a "cite" that is also listed in "sources_used";
  - tiers with an "attribution" list (tradition) say where it comes from in the segment itself;
  - the drama and teaching tiers never put words in God's mouth (divine name + a speech verb, or quotation marks);
  - image prompts never show God's or Jesus's face (a hidden-face phrase is required, face words banned);
  - no kid-style terms (narration, prompts), no studio or artist/style names (prompts, characters, places);
  - no old Bible wording in narration (profile banned_terms.archaic, plus lower-case -eth verbs);
  - every {NAME} in a prompt exists in characters/places; era names exist in the profile's visual block;
  - 'outro' segments (closing words to the viewer) only at the end of the last scene;
  - the narration fits the format's word budget, and scene 1 doesn't open with a chapter reference.
The general schema (quotes recorded in 'quote', placeholders, ...) is common.validate_story().
"""
import argparse, json, os, re, sys
from common import (PLACEHOLDER, SCENES_DIR, action_problems, char_texts, filled_prompt, load_channel, validate_story, _norm)

HERE = os.path.dirname(os.path.abspath(__file__))
ETH_OK = {"beneath", "teeth", "breath", "death", "seth", "twentieth", "thirtieth", "fortieth", "fiftieth",
          "sixtieth", "seventieth", "eightieth", "ninetieth", "hundredth"}
QUOTED = re.compile(r"“([^”]+)”|\"([^\"]+)\"|‘(.+?)’(?=[\s.,;:!?)]|$)")


def is_engine_story(story):
    return any(isinstance(s, dict) and "segments" in s for s in story.get("scenes", []))


def research_dir(story):
    return os.path.join(HERE, story["research"]) if story.get("research") else None


def cached_passage(story):
    """The passage text saved by script.py init/beats (sources.json), or None."""
    d = research_dir(story)
    p = os.path.join(d, "sources.json") if d else None
    if p and os.path.exists(p):
        return json.load(open(p)).get("text")
    return None


def _has(text, phrase):
    """Whole-word, case-insensitive phrase match."""
    return re.search(rf"(?<!\w){re.escape(phrase.lower())}(?!\w)", text.lower()) is not None


def _names_re(names, case_sensitive=True):
    alts = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<!\w)({alts})(?!\w)", 0 if case_sensitive else re.I) if names else None


def word_budget(story, channel):
    """(format, [min, max] words): the story's own "words" wins over the format's (a tighter cut)."""
    fmt = story.get("format", channel.get("format", "short"))
    return fmt, story.get("words") or (channel.get("engine", {}).get("formats", {}).get(fmt) or {}).get("words")


def fmt_seconds(story, channel):
    """seconds_per_scene of the story's format (story_engine formats; 99 when not set)."""
    fmt = story.get("format") or channel.get("format", "short")
    spec = ((channel.get("engine") or {}).get("formats") or {}).get(fmt) or {}
    return float(spec.get("seconds_per_scene", 99))


def run(story, channel, passage_text=None):
    """List of problems (empty = passes). passage_text: the cached passage; None = look it up."""
    eng = channel.get("engine")
    if not eng:
        return [f"channel '{channel['name']}' has no 'engine' block - story-engine checks need one"]
    errs = []
    passage_text = passage_text if passage_text is not None else cached_passage(story)
    tiers = eng.get("tiers", {})
    chars, places = char_texts(story), story.get("places", {})
    divine = _names_re(eng.get("divine_names", []))
    verbs = eng.get("speech_verbs", [])
    face = eng.get("faceless", {})
    face_names = _names_re(face.get("names", []))
    kid = eng.get("banned_terms", {}).get("kid", [])
    archaic = eng.get("banned_terms", {}).get("archaic", [])
    studios = eng.get("banned_terms", {}).get("style_names", [])
    cites = {(x.get("tier"), x.get("cite")) for x in story.get("sources_used", [])}
    eras = set(channel.get("visual", {}).get("era_text", {}))

    # 1. quotes vs the cached passage
    if passage_text is None and story.get("research"):
        errs.append("no cached passage (sources.json) to check quotes against - run python script.py beats first")
    run = (None, False)     # (tier, attributed) of the segment before: a run of one tier keeps its attribution
    named = set()           # sources already said aloud once: later segments from them need no "according to"
    said_count = {}         # source -> segments that say where it comes from (once or twice is enough)
    for s in story["scenes"]:
        where = f"scene {s.get('id')}"
        for span in QUOTED.findall(s.get("narration", "")):
            said = next(x for x in span if x)
            if passage_text is not None and _norm(said) not in _norm(passage_text):
                errs.append(f"{where}: quoted words aren't in the passage word for word: \"{said[:70]}\"")

        # 2. segments: tiers, refs, cites, attribution, words for God
        for i, g in enumerate(s.get("segments") or [], 1):
            if not isinstance(g, dict):
                continue
            tier, text = g.get("tier"), g.get("text", "")
            at = f"{where} segment {i} ({tier})"
            if tier not in tiers:
                errs.append(f"{at}: unknown tier (this channel has: {', '.join(tiers)})")
                continue
            rule = tiers[tier]
            if rule.get("needs") == "ref" and not g.get("ref"):
                errs.append(f"{at}: needs 'ref' (the verse it retells)")
            if rule.get("needs") == "cite":
                if not g.get("cite"):
                    errs.append(f"{at}: needs 'cite' (exact source, e.g. \"Book of Jasher 6:1\")")
                elif (tier, g["cite"]) not in cites:
                    errs.append(f"{at}: cite \"{g['cite']}\" is missing from sources_used")
            said_so = any(_has(text, p) for p in rule.get("attribution") or [])
            work = re.sub(r"[\s\d.:,;-]+$", "", str(g.get("cite") or "")).split(",")[0].strip().lower() or tier
            carried = run == (tier, True) or work in named   # said once already: tell the rest plainly
            run = (tier, said_so or carried)
            if said_so:
                named.add(work)
                said_count[work] = said_count.get(work, 0) + 1
                if said_count[work] == 3:
                    errs.append(f"{at}: '{work}' is named aloud a third time - say where it comes from ONCE (twice at "
                                f"most), the first time, then tell the rest plainly")
            if rule.get("attribution") and not said_so and not carried:
                errs.append(f"{at}: must say where it comes from (or follow straight on from a {tier} segment that does) "
                            f"(e.g. \"{rule['attribution'][0]} ...\"): \"{text[:70]}\"")
            if tier in ("drama", "teaching") and divine:      # colour and lessons never speak for God
                if QUOTED.search(text):
                    errs.append(f"{at}: {tier} can't contain quoted speech")
                for m in divine.finditer(text):
                    near = text[max(0, m.start() - 40):m.end() + 40].lower()
                    if any(re.search(rf"(?<!\w){v}(?!\w)", near) for v in verbs):
                        errs.append(f"{at}: puts words in {m.group(1)}'s mouth - only a scripture segment "
                                    f"(with its 'ref') may say what {m.group(1)} said: \"{text[:70]}\"")
                        break
        for term in kid:
            if _has(s.get("narration", ""), term):
                errs.append(f"{where}: kid-style word in narration: \"{term}\"")
        # old Bible wording: the channel retells everything in plain modern English (profile banned_terms.archaic)
        old = [t for t in archaic if _has(s.get("narration", ""), t)]
        if archaic:     # also -eth verbs (dieth, cometh); lower case only, so names like Nazareth pass
            old += [w for w in re.findall(r"\b[a-z]{2,}eth\b", s.get("narration", "")) if w not in ETH_OK]
        if old:
            errs.append(f"{where}: old Bible wording - say it in plain modern English: {', '.join(sorted(set(old)))}")

        # 3. image prompt bans
        prompt = s.get("image_prompt", "")
        full = filled_prompt(s, story)
        shows_divine = (face_names and face_names.search(full)) or \
            any(ph in face.get("placeholders", []) for ph in PLACEHOLDER.findall(prompt))
        if shows_divine:
            words = [w for w in face.get("face_words", []) if _has(full, w)]
            if words:
                errs.append(f"{where}: image would show God's/Jesus's face ({', '.join(words)}) - never show it")
            elif not any(_has(full, p) for p in face.get("hidden_phrases", [])):
                errs.append(f"{where}: image shows God/Jesus - say how the face stays hidden "
                            f"(e.g. \"{(face.get('hidden_phrases') or ['seen from behind'])[0]}\")")
        for term in kid:
            if _has(full, term):
                errs.append(f"{where}: kid-style word in image prompt: \"{term}\"")
        for term in studios:
            if _has(full, term):
                errs.append(f"{where}: studio/style name in image prompt: \"{term}\" - the channel style does the look")
        for ph in PLACEHOLDER.findall(prompt):
            if ph not in chars and ph not in places:
                errs.append(f"{where}: {{{ph}}} is not in characters or places")
        if s.get("era") and eras and s["era"] not in eras:
            errs.append(f"{where}: era '{s['era']}' isn't in the channel's visual.era_text ({', '.join(sorted(eras))})")

    for name, desc in {**chars, **places}.items():
        for term in studios:
            if _has(desc, term):
                errs.append(f"{name}: studio/style name in the description: \"{term}\"")
    if story.get("era") and eras and story["era"] not in eras:
        errs.append(f"era '{story['era']}' isn't in the channel's visual.era_text ({', '.join(sorted(eras))})")
    for tier, cite in cites:
        if tier not in tiers:
            errs.append(f"sources_used: unknown tier '{tier}'")

    # closing words to the viewer ('outro' tier) come last: once they start, only outro follows (with fast
    # cuts the closing lines may run over the last few scenes)
    if "outro" in tiers:
        flat = [(s.get("id"), g.get("tier")) for s in story["scenes"]
                for g in s.get("segments") or [] if isinstance(g, dict)]
        tags = [t for _, t in flat]
        if "outro" in tags:
            after = [sid for sid, t in flat[tags.index("outro"):] if t != "outro"]
            if after:
                errs.append(f"scene {flat[tags.index('outro')][0]}: 'outro' (closing words to the viewer) only goes "
                            f"at the very end - scene(s) {', '.join(map(str, sorted(set(after))))} still tell the story after it")

    # 3b. one action, one picture (fast-cut stories: a new image every few seconds)
    if (story.get("segments") is not None or any(sc.get("segments") for sc in story["scenes"])) and \
            fmt_seconds(story, channel) <= 4:
        errs += action_problems(story)

    # 4. open loops: every question raised is answered by a later (or the same) scene
    fmt, budget = word_budget(story, channel)
    ids = [s.get("id") for s in story["scenes"]]
    next_ep = 0
    for lp in story.get("open_loops") or []:
        q, o, a = str(lp.get("question", ""))[:60], lp.get("opened_scene"), lp.get("answered_scene")
        if o not in ids:
            errs.append(f"open loop \"{q}\": opened_scene {o} isn't a scene")
        elif a == 0 and fmt == "long":
            next_ep += 1
        elif a not in ids:
            errs.append(f"open loop \"{q}\": never answered (answered_scene {a})")
        elif ids.index(a) < ids.index(o):
            errs.append(f"open loop \"{q}\": answered in scene {a}, before it is opened in scene {o}")
    if next_ep > 1:
        errs.append(f"{next_ep} open loops are left for the next episode - only the tease may leave one")

    # 5. choppiness: fragment chains ("The altar splits. Prayer heals it.") lose a first-time listener
    min_avg = eng.get("min_avg_sentence_words")
    text = " ".join(s.get("narration", "") for s in story["scenes"])
    sentences = [x for x in re.split(r"[.!?]+[\"”’)]*\s+", text) if x.strip()]
    if min_avg and sentences:
        avg = len(text.split()) / len(sentences)
        if avg < min_avg:
            errs.append(f"narration averages {avg:.1f} words per sentence - too choppy to follow (aim for "
                        f"{min_avg}+): join fragments into full sentences that say who does what and why")

    # 5. length and opening
    words = sum(len(s.get("narration", "").split()) for s in story["scenes"])
    if budget and not budget[0] <= words <= budget[1]:
        errs.append(f"narration is {words} words; a {fmt} needs {budget[0]}-{budget[1]}")
    first = story["scenes"][0].get("narration", "") if story["scenes"] else ""
    for pat in eng.get("no_opening_patterns", []):
        if re.search(pat, first):
            errs.append(f"scene 1 opens with a reference/announcement, not the story: \"{first[:50]}\"")
            break
    return errs


def check_file(sid):
    path = os.path.join(SCENES_DIR, f"{sid}.json")
    if not os.path.exists(path):
        sys.exit(f"No such story: scenes/{sid}.json")
    story = json.load(open(path))
    channel = load_channel(story["channel"])
    errs = validate_story(story, source_text=cached_passage(story))
    if not errs:
        errs = run(story, channel) if is_engine_story(story) else []
    return path, story, errs


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("story")
    ap.add_argument("--approve", action="store_true",
                    help="set \"status\": \"approved\" if every check passes (only after YOU read it against the source)")
    a = ap.parse_args()
    path, story, errs = check_file(a.story)
    if errs:
        print(f"{a.story}: {len(errs)} problem(s) - fix them before approving:")
        for e in errs:
            print(f"  - {e}")
        sys.exit(1)
    print(f"{a.story}: all checks pass" + ("" if is_engine_story(story) else " (schema only - not a story-engine story)"))
    if a.approve:
        if story.get("status") == "approved":
            print("Already approved.")
            return
        story["status"] = "approved"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(story, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"Approved scenes/{a.story}.json. Next: python make_episode.py {a.story}")


if __name__ == "__main__":
    main()
