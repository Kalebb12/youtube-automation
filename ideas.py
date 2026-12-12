"""
Runs ON YOUR LAPTOP. Story ideas with a hidden angle: lesser-known stories, the world behind a famous one,
real questions people ask, labelled traditions, unexpected viewpoints - from the channel profile's
"angle" block.

    python ideas.py --channel bible --n 20               # -> ideas/bible.md (new rows added to the table)
    python ideas.py --channel bible --n 10 --type real_question
    python ideas.py --channel bible --provider claude
    python script.py init ehud/part1 --channel bible --idea 3   # start an episode from row 3

The angle types in the profile's angle.favour (bible: hidden_story, myth_bust) get about two thirds of the ideas.
Each idea is offered to the profile's playlists (bible: myths, dark); a type a playlist owns always goes in it.

ideas/<channel>.md is a table: # | title | angle type | hook line | why people won't know it | sources to check | playlist.
The first "source to check" is the passage the episode would fetch. Ideas that repeat a story already in
stories/ or scenes/ (or a row already in the table) are dropped: same or very similar title, or an
overlapping passage. Every idea is a lead, not a fact - the research file is where it gets checked.
"""
import argparse, difflib, json, os, re, sys
from common import SCENES_DIR, load_channel, playlist_for_type, playlist_of

HERE = os.path.dirname(os.path.abspath(__file__))
IDEAS_DIR = os.path.join(HERE, "ideas")
STORIES_DIR = os.path.join(HERE, "stories")
COLUMNS = ["#", "title", "angle type", "hook line", "why people won't know it", "sources to check", "playlist"]
ROUNDS = 3                     # ask again (with the new exclusions) if duplicates were dropped
SIMILAR = 0.78                 # title similarity that counts as the same story


def ideas_path(channel_name):
    return os.path.join(IDEAS_DIR, f"{channel_name}.md")


def _cell(text):
    return " ".join(str(text).replace("|", "/").split())


def load_ideas(channel_name):
    """Rows of ideas/<channel>.md as dicts (keys: num, title, angle_type, hook, why, sources, passage, playlist).
    Older tables without the playlist column still load (playlist "")."""
    p = ideas_path(channel_name)
    rows = []
    if not os.path.exists(p):
        return rows
    for line in open(p, encoding="utf-8"):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) not in (len(COLUMNS) - 1, len(COLUMNS)) or not cells[0].isdigit():
            continue
        srcs = [x.strip() for x in cells[5].split(" · ") if x.strip()]
        rows.append({"num": int(cells[0]), "title": cells[1], "angle_type": cells[2], "hook": cells[3],
                     "why": cells[4], "sources": srcs, "passage": srcs[0] if srcs else "",
                     "playlist": cells[6] if len(cells) > 6 and cells[6] not in ("-", "none") else ""})
    return rows


def write_ideas(channel, rows):
    os.makedirs(IDEAS_DIR, exist_ok=True)
    a = channel.get("angle", {})
    out = [f"# Story ideas: {channel['display_name']}", "",
           f"Promise: {a.get('promise', '')}  ",
           "Leads, not facts: check every one in its research file. Start one with "
           f"`python script.py init <series>/<ep> --channel {channel['name']} --idea <#>`.", "",
           "| " + " | ".join(COLUMNS) + " |", "|" + "|".join("---" for _ in COLUMNS) + "|"]
    for r in rows:
        out.append("| " + " | ".join([str(r["num"]), _cell(r["title"]), _cell(r["angle_type"]), _cell(r["hook"]),
                                      _cell(r["why"]), " · ".join(_cell(s) for s in r["sources"]),
                                      _cell(r.get("playlist") or "-")]) + " |")
    open(ideas_path(channel["name"]), "w", encoding="utf-8").write("\n".join(out) + "\n")


# ---------- What exists already ----------
def norm_title(t):
    t = re.sub(r"\(part \d+\)|part \d+|\bep(isode)? \d+", " ", t.lower())
    return " ".join(re.findall(r"[a-z0-9']+", t))


PASSAGE = re.compile(r"^\s*((?:[1-3]\s)?[A-Za-z][A-Za-z ]*?)\s+(\d+)(?::(\d+))?(?:\s*[-–]\s*(?:(\d+):)?(\d+))?")


def passage_span(p):
    """'Judges 3:12-30' -> ('judges', (3, 12), (3, 30)); whole chapters -> verses 1-999. None if unreadable."""
    m = PASSAGE.match(p or "")
    if not m:
        return None
    book, c1, v1, c2, v2 = m.groups()
    c1 = int(c1)
    if v1 is None:                                  # "Genesis 6" or "Numbers 13-14"
        end_c = int(v2) if v2 else c1
        return book.strip().lower(), (c1, 1), (end_c, 999)
    start = (c1, int(v1))
    end = (int(c2) if c2 else c1, int(v2)) if v2 else start
    return book.strip().lower(), start, end


def overlaps(a, b):
    """Same book, overlapping verses. Only the main (first) passage of a 'A; B; C' list counts, so a question
    that also cites a verse of another story isn't a repeat of it."""
    sa, sb = passage_span(a.split(";")[0].strip()), passage_span(b.split(";")[0].strip())
    return bool(sa and sb and sa[0] == sb[0] and sa[1] <= sb[2] and sb[1] <= sa[2])


def existing(channel_name):
    """(titles, passages) already used: scenes/*.json, stories/*/*/research.md, ideas/<channel>.md."""
    titles, passages = [], []
    if os.path.isdir(SCENES_DIR):
        for f in os.listdir(SCENES_DIR):
            if f.endswith(".json"):
                try:
                    s = json.load(open(os.path.join(SCENES_DIR, f)))
                except (OSError, json.JSONDecodeError):
                    continue
                if s.get("channel") != channel_name:
                    continue
                titles.append(s.get("title", ""))
                passages.append(s.get("passage") or (s.get("source") or {}).get("passage", ""))
    if os.path.isdir(STORIES_DIR):
        for root, _, files in os.walk(STORIES_DIR):
            if "research.md" in files:
                head = open(os.path.join(root, "research.md"), encoding="utf-8").read().split("\n## ")[0]
                if re.search(rf"^channel:\s*{re.escape(channel_name)}\s*$", head, re.M) is None:
                    continue
                t = re.search(r"^# (.+)$", head, re.M)
                p = re.search(r"^passage:\s*(.+)$", head, re.M)
                titles.append(t.group(1) if t else "")
                passages.append(p.group(1) if p else "")
    for r in load_ideas(channel_name):
        titles.append(r["title"])
        passages.append(r["passage"])
    return [t for t in titles if t], [p for p in passages if p]


def duplicate_of(idea, titles, passages):
    t = norm_title(idea["title"])
    for other in titles:
        if t and difflib.SequenceMatcher(None, t, norm_title(other)).ratio() >= SIMILAR:
            return f"title like \"{other}\""
    p = (idea.get("sources") or [""])[0]
    for other in passages:
        if overlaps(p, other):
            return f"passage overlaps {other}"
    return None


# ---------- The LLM ----------
def schema(types, playlists=()):
    props = {
        "title": {"type": "string", "description": "working title, 2-8 words"},
        "angle_type": {"type": "string", "enum": types},
        "hook": {"type": "string", "description": "the first spoken line of the video: the craziest moment of the story, unexplained (or the question)"},
        "why_unknown": {"type": "string", "description": "why most people won't know this"},
        "sources": {"type": "array", "items": {"type": "string"},
                    "description": "first: the Bible passage, e.g. 'Judges 3:12-30'; then outside sources to check "
                                   "(exact: 'Josephus, Antiquities 5.4', 'Book of Jasher 9')"}}
    required = ["title", "angle_type", "hook", "why_unknown", "sources"]
    if playlists:
        props["playlist"] = {"type": "string", "enum": list(playlists) + ["none"],
                             "description": "the playlist this idea belongs in, or none"}
        required.append("playlist")
    return {"type": "object", "properties": {"ideas": {"type": "array", "items": {
        "type": "object", "properties": props, "required": required}}}, "required": ["ideas"]}


def prompt(channel, n, only_type):
    a = channel.get("angle") or sys.exit(f"channel '{channel['name']}' has no \"angle\" block - see channels/example.json")
    types = [t for t in a["story_types"] if not only_type or t["type"] == only_type]
    if not types:
        sys.exit(f"--type must be one of {', '.join(t['type'] for t in a['story_types'])}")
    tlist = "\n".join(f"- {t['type']}: {t['desc']} (like: {', '.join(t.get('examples', []))})"
                      + (f"; never: {'; '.join(t['avoid'])}" if t.get("avoid") else "") for t in types)
    n_rule = channel.get("narrator", {})
    names = [t["type"] for t in types]
    fav = [t for t in a.get("favour", []) if t in names]
    spread = (f"Give {n} story ideas, about two thirds of them {' or '.join(fav)} (the channel's strongest types), "
              f"the rest spread across the other types:" if fav and len(fav) < len(names) else
              f"Give {n} story ideas, spread across these angle types:")
    pls = channel.get("playlists") or []
    pl_rule = ("\nPLAYLISTS (series viewers binge, one after another) - put each idea in the one it fits, or none:\n"
               + "\n".join(f"- {p['id']}: \"{p['title']}\" - {p.get('desc', '')}"
                           + (f" (every {', '.join(p['angle_types'])} idea goes here)" if p.get("angle_types") else "")
                           for p in pls) + "\n") if pls else ""
    return f"""You find story ideas for the faceless YouTube channel "{channel['display_name']}".
Channel promise: {a['promise']}
Narrator: {n_rule.get('persona', '')}.

{spread}
{tlist}
{pl_rule}
Every idea must be real: a story, verse, custom or tradition that actually exists in the sources you name - no
invented facts, no fake hidden codes. The examples above show the KIND of idea; don't just repeat them.
NEVER: {'; '.join(a.get('avoid', []))}.

For each: title, angle_type, hook (the first spoken line - drop the viewer straight into the craziest moment of the story, told without
explanation (the video rewinds and explains it later), or the question,
never a reference or "Did you know"), why_unknown (one line), sources (first the exact Bible passage the
episode is built on, as 'Book chapter:verse-verse' - a question that spans books lists its passages in one
source separated by ';', main one first, e.g. 'Genesis 14:17-20; Psalm 110:4; Hebrews 7:1-3'; then the outside sources a researcher should check, exactly
named){", playlist" if pls else ""}. Return JSON."""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--channel", required=True)
    ap.add_argument("--n", type=int, default=20, help="how many new ideas (default 20)")
    ap.add_argument("--type", help="only this angle type (e.g. hidden_story, myth_bust, real_question)")
    ap.add_argument("--provider", help="gemini (default, falls back to groq) | groq | claude | agnes")
    ap.add_argument("--model")
    a = ap.parse_args()
    import script as v1
    from story_engine import LLM
    if a.provider and a.provider not in v1.PROVIDERS:
        sys.exit(f"--provider must be one of {', '.join(v1.PROVIDERS)}")
    channel = load_channel(a.channel)
    system = prompt(channel, a.n, a.type)
    types = [t["type"] for t in channel["angle"]["story_types"] if not a.type or t["type"] == a.type]
    playlists = [p["id"] for p in channel.get("playlists") or []]
    titles, passages = existing(channel["name"])
    rows = load_ideas(channel["name"])
    llm = LLM(a.provider, a.model)
    got, dropped = [], []
    for rnd in range(1, ROUNDS + 1):
        want = a.n - len(got)
        if want <= 0:
            break
        user = ("ALREADY DONE OR LISTED - don't suggest these or anything built on the same passage:\n"
                + "\n".join(f"- {t}" for t in titles) + "\n" if titles else "")
        user += f"\nGive {want} new ideas."
        print(f"Asking {llm} for {want} idea(s)" + (f" (round {rnd})" if rnd > 1 else "") + "...", flush=True)
        raw = llm(system.replace(f"Give {a.n} story ideas", f"Give {want} story ideas"), user, schema(types, playlists))
        for idea in raw.get("ideas") or []:
            if not all(str(idea.get(k, "")).strip() for k in ("title", "hook")) or not idea.get("sources"):
                continue
            if idea.get("angle_type") not in types:
                continue
            bound = playlist_for_type(channel, idea["angle_type"])
            idea["playlist"] = bound["id"] if bound else (
                idea.get("playlist") if playlist_of(channel, idea.get("playlist")) else "")
            why = duplicate_of(idea, titles, passages)
            if why:
                dropped.append(f"{idea['title']} ({why})")
                continue
            got.append(idea)
            titles.append(idea["title"])
            passages.append(idea["sources"][0])
            if len(got) >= a.n:
                break
    start = max((r["num"] for r in rows), default=0)
    for i, idea in enumerate(got, 1):
        rows.append({"num": start + i, "title": idea["title"], "angle_type": idea["angle_type"],
                     "hook": idea["hook"], "why": idea["why_unknown"], "sources": idea["sources"],
                     "playlist": idea["playlist"]})
    if got:
        write_ideas(channel, rows)
    print(f"\n{len(got)} new idea(s) -> {os.path.relpath(ideas_path(channel['name']), HERE)} "
          f"({len(rows)} in the table)")
    for idea, n in zip(got, range(start + 1, start + len(got) + 1)):
        print(f"  {n:3}. [{idea['angle_type']}] {idea['title']} - {idea['sources'][0]}"
              + (f"  (playlist: {idea['playlist']})" if idea["playlist"] else ""))
    if dropped:
        print(f"\nDropped {len(dropped)} duplicate(s): " + "; ".join(dropped))
    if got:
        print(f"\nStart one: python script.py init <series>/<ep> --channel {channel['name']} --idea <#>")


if __name__ == "__main__":
    main()
