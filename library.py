"""
Runs ON YOUR LAPTOP. The source library: public-domain texts (KJV, Apocrypha, Josephus, Jasher, 1 Enoch,
Ginzberg's Legends of the Jews) plus your own fact cards in library/notes/, cut into citable units
(a verse, a numbered section, a paragraph under a heading) and indexed with SQLite full-text search
(stdlib, offline, no API). The story engine's research step (python script.py research <series>/<ep>)
searches it, so every history/tradition note in research.md comes with an exact citation and an
excerpt that is checked word for word against the text.

    python library.py build                 # download what's missing (library/raw/) and (re)build library/library.db
    python library.py list                  # sources, tiers, unit counts
    python library.py search "Melchizedek bread wine" [--source josephus_antiquities] [--n 10]
    python library.py show "Josephus, Antiquities 8.15.4"     # the exact text of a citation (also ranges:
    python library.py show "Book of Jasher 7:24-29"           #   "Genesis 14:17-20", or a prefix: "1 Enoch 6")

library/sources.json lists the texts (URL, parser, citation format, tier, how to attribute it aloud).
library/notes/*.md are your own fact cards (history tier), one per line:
    - Ahab fought Shalmaneser III at Qarqar in 853 BC with 2,000 chariots. -- Kurkh Monolith, British Museum (https://...)
Re-run build after adding notes.
"""
import argparse, json, os, re, sqlite3, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "library")
RAW = os.path.join(LIB, "raw")
NOTES = os.path.join(LIB, "notes")
DB = os.path.join(LIB, "library.db")
MANIFEST = os.path.join(LIB, "sources.json")
STOP = set("a an and are as at be by for from has have he her his how i in into is it its of on or she that the "
           "their them they this to was were what when where which who whom why will with did does do not".split())
SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "with", "from", "into"}
BOOK_ALIASES = {"psalm": "Psalms", "song of songs": "Song of Solomon", "canticles": "Song of Solomon",
                "revelations": "Revelation", "qoheleth": "Ecclesiastes"}


def manifest():
    return json.load(open(MANIFEST, encoding="utf-8"))["sources"]


# ---------- Text helpers ----------
def norm(text):
    """For matching excerpts: lower case, letters and digits only, single spaces."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def tidy(text):
    text = " ".join(text.split())
    text = re.sub(r"\s+([,;:.!?])", r"\1", text)          # OCR "word ;" -> "word;"
    return text.strip()


def roman(s):
    vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
    total = 0
    for i, ch in enumerate(s):
        v = vals[ch]
        total += -v if i + 1 < len(s) and vals[s[i + 1]] > v else v
    return total


def num(s):
    s = s.strip().rstrip(".")
    return int(s) if s.isdigit() else roman(s.upper())


def title_case(heading):
    words = heading.lower().split()
    return " ".join(w if i and w in SMALL else w[:1].upper() + w[1:] for i, w in enumerate(words))


def body_lines(raw, src):
    """Lines of the text proper: after Gutenberg's START marker and the source's 'start' line, before END."""
    lines = raw.replace("\r", "").replace("﻿", "").split("\n")
    if any("*** START OF" in l for l in lines):
        lines = lines[next(i for i, l in enumerate(lines) if "*** START OF" in l) + 1:]
    end = next((i for i, l in enumerate(lines) if "*** END OF" in l), len(lines))
    lines = lines[:end]
    if src.get("start"):
        hits = [i for i, l in enumerate(lines) if l.rstrip() == src["start"]]
        k = src.get("start_occurrence", 1)
        if len(hits) < k:
            sys.exit(f"{src['id']}: start line {src['start']!r} not found - has the download changed?")
        lines = lines[hits[k - 1]:]
    drops = [re.compile(p) for p in src.get("drop_lines", [])]
    return [l for l in lines if not any(d.search(l.strip()) for d in drops)]


def paragraphs(lines):
    out, cur = [], []
    for l in lines + [""]:
        if l.strip():
            cur.append(l.strip())
        elif cur:
            out.append(" ".join(cur))
            cur = []
    return out


# ---------- Parsers: each yields (group, n, cite_fields, text) ----------
# group = the unit's chapter / section (context never crosses it); n = its position in the group.
def parse_bcv(lines, src):
    """KJV, Gutenberg #30: 'Book 01 Genesis' headings, verses '01:001:001 text' wrapped over lines."""
    books, cur = {}, None
    for l in lines:
        m = re.match(r"^Book (\d\d) (.+?)\s*$", l)
        if m:
            books[int(m.group(1))] = m.group(2)
            continue
        m = re.match(r"^(\d\d):(\d\d\d):(\d\d\d) (.*)", l)
        if m:
            if cur:
                yield cur
            b, c, v = (int(x) for x in m.group(1, 2, 3))
            book = books.get(b) or sys.exit(f"kjv: no heading for book {b}")
            cur = (f"{book} {c}", v, {"book": book, "chapter": c, "verse": v}, m.group(4))
        elif cur and l.strip():
            cur = (cur[0], cur[1], cur[2], cur[3] + " " + l.strip())
        elif cur:
            yield cur
            cur = None
    if cur:
        yield cur


def parse_titled_verses(lines, src):
    """Apocrypha, Gutenberg #124: a book title line, then 'c:v text' verses."""
    book, cur = None, None
    for l in lines:
        title = next((v for k, v in src["books"].items() if l.startswith(k)), None) if not l.startswith(" ") else None
        m = re.match(r"^(\d+):(\d+) (.*)", l)
        if title and not m:
            if cur:
                yield cur
            book, cur = title, None
        elif m and book:
            if cur:
                yield cur
            c, v = int(m.group(1)), int(m.group(2))
            cur = (f"{book} {c}", v, {"book": book, "chapter": c, "verse": v}, m.group(3))
        elif cur and l.strip():
            cur = (cur[0], cur[1], cur[2], cur[3] + " " + l.strip())
        elif cur:
            yield cur
            cur = None
    if cur:
        yield cur


def parse_book_chapter_section(lines, src):
    """Josephus (Whiston): 'BOOK I.' / 'CHAPTER 1.' headings, numbered sections '1. text'; Whiston's
    FOOTNOTES blocks (his comments, not Josephus) are skipped."""
    book, chapter, cur, notes = 0, 0, None, False
    for p in paragraphs(lines):
        m_b = re.match(r"^BOOK ([IVXLC]+|\d+)\.", p)
        m_c = re.match(r"^CHAPTER (\d+)\.", p)
        if m_b or m_c:
            if cur:
                yield cur
                cur = None
            if m_b:
                book, chapter = num(m_b.group(1)), 0
            else:
                chapter = int(m_c.group(1))
            notes = False
            continue
        if p.startswith("FOOTNOTES"):
            if cur:
                yield cur
                cur = None
            notes = True
            continue
        if notes or re.match(r"^\d+ \(return\)", p):
            continue
        m = re.match(r"^(\d+)\.\s+(.*)", p)
        if m and book:
            if cur:
                yield cur
            s = int(m.group(1))
            cur = (f"{book}.{chapter}", s, {"book": book, "chapter": chapter, "section": s}, m.group(2))
        elif cur:
            cur = (cur[0], cur[1], cur[2], cur[3] + " " + p)
    if cur:
        yield cur


def marker(k):
    """A verse number in a scanned text: '12. ', OCR slips '1 2. ', '12a. ', '12 . ', or '12 And' (no dot)."""
    d = " ?".join(str(k))
    return re.compile(rf"(?:^|(?<=\s)){d}a? ?\.\s|(?:^|(?<=\s)){k}\s+(?=[A-Z])")


def split_numbered(text):
    """'1. And ... 2. And ...' -> [(1, text), (2, text)]. Numbers must run in order (a missing one is
    skipped), so a stray number inside a verse doesn't split it."""
    first = re.match(r"\s*(\d+) ?\.", text)
    out, n, pos, last = [], int(first.group(1)) if first else 1, 0, None     # a chapter may resume at verse 12
    while True:
        best = None
        for k in (n, n + 1, n + 2):
            m = marker(k).search(text, pos)
            if m and (best is None or m.start() < best[1].start()):
                best = (k, m)
        if not best:
            break
        k, m = best
        if last:
            out.append((last[0], text[last[1]:m.start()]))
        last, n, pos = (k, m.end()), k + 1, m.end()
    if last:
        out.append((last[0], text[last[1]:]))
    elif text.strip():
        out.append((1, text))           # a one-verse chapter has no number
    return out


def chapter_number(raw, src, prev):
    """A scanned chapter numeral: the source's 'chapter_fixes' first (misread ones, e.g. "XxiIll" = 23),
    then lower-case l/i/x read as I/I/X; a repeat of the previous number (a misread next one) = prev + 1.
    Chapters may go back (1 Enoch prints 91-93 out of order), so the number is read, not counted."""
    key = raw.replace(" ", "")
    if key in src.get("chapter_fixes", {}):
        return src["chapter_fixes"][key]
    c = num(key.replace("l", "I").replace("i", "I").replace("x", "X"))
    return prev + 1 if c == prev else c


def parse_chapter_verses(lines, src):
    """Jasher / Enoch (scanned editions): 'CHAPTER n.' lines, verses numbered inline '12. text'."""
    pat = re.compile(src["chapter_line"])
    chapters, cur = [], None
    for l in lines:
        m = pat.match(l.strip())
        if m:
            c = chapter_number(m.group(1), src, chapters[-1][0] if chapters else 0)
            cur = [c, []]
            chapters.append(cur)
        elif cur:
            cur[1].append(l)
    for c, ls in chapters:
        text = " ".join(" ".join(ls).split())
        text = re.sub(r"(?<= )\|(?= )", "I", text).replace("|", "]")      # OCR: '|' for I or ]
        for v, t in split_numbered(text):
            yield (str(c), v, {"chapter": c, "verse": v}, t)


def parse_headings(lines, src):
    """Ginzberg: ALL-CAPS section headings; one unit per paragraph, cited by its heading."""
    heading, n = None, 0
    head = re.compile(r"^[A-Z][A-Z0-9 ,'’\-]{2,}$")
    for p in paragraphs(lines):
        if head.match(p) and len(p) < 80:
            heading, n = title_case(p), 0
            continue
        if heading:
            n += 1
            yield (heading, n, {"heading": heading, "vol": src.get("vol", "")}, re.sub(r"\[\d+\]", "", p))


PARSERS = {"bcv": parse_bcv, "titled_verses": parse_titled_verses, "book_chapter_section": parse_book_chapter_section,
           "chapter_verses": parse_chapter_verses, "headings": parse_headings}


def parse_notes():
    """library/notes/*.md: one fact per '- ' line, 'fact -- source' (or 'fact (https://...)')."""
    out = []
    for f in sorted(os.listdir(NOTES)) if os.path.isdir(NOTES) else []:
        if not f.endswith(".md") or f.lower() == "readme.md":
            continue
        topic = f[:-3]
        for i, line in enumerate(open(os.path.join(NOTES, f), encoding="utf-8"), 1):
            line = line.strip()
            if not line.startswith("- "):
                continue
            parts = re.split(r"\s+(?:--|—)\s+", line[2:], maxsplit=1)
            fact, cite = parts[0], (parts[1] if len(parts) > 1 else "")
            if not cite:
                m = re.search(r"\((https?://[^)]+)\)\s*$", fact)
                cite = m.group(1) if m else f"notes/{f}"
            out.append((topic, i, cite.strip(), tidy(fact)))
    return out


# ---------- Build ----------
def fetch(src):
    os.makedirs(RAW, exist_ok=True)
    path = os.path.join(RAW, f"{src['id']}.txt")
    if os.path.exists(path) and os.path.getsize(path) > 10000:
        return path
    print(f"  downloading {src['id']} ({src['url']})...")
    req = urllib.request.Request(src["url"], headers={"User-Agent": "story-pipeline-library/1.0"})
    for attempt in range(3):
        try:
            data = urllib.request.urlopen(req, timeout=120).read()
            break
        except Exception as e:
            if attempt == 2:
                sys.exit(f"Couldn't download {src['id']}: {e}")
            time.sleep(5)
    if len(data) < 10000:
        sys.exit(f"{src['id']}: download is only {len(data)} bytes - the URL may have moved (library/sources.json)")
    open(path, "wb").write(data)
    return path


def build(only=None):
    srcs = manifest()
    if os.path.exists(DB + ".tmp"):
        os.remove(DB + ".tmp")
    con = sqlite3.connect(DB + ".tmp")
    con.executescript("""
        DROP TABLE IF EXISTS units; DROP TABLE IF EXISTS sources; DROP TABLE IF EXISTS fts;
        CREATE TABLE sources (id TEXT PRIMARY KEY, title TEXT, tier TEXT, say TEXT, context INTEGER, url TEXT);
        CREATE TABLE units (id INTEGER PRIMARY KEY, source TEXT, grp TEXT, n INTEGER, cite TEXT, text TEXT);
        CREATE INDEX units_grp ON units(source, grp, n);
        CREATE INDEX units_cite ON units(cite);
        CREATE VIRTUAL TABLE fts USING fts5(text, cite, content='units', content_rowid='id',
                                            tokenize='porter unicode61');""")
    for src in srcs:
        raw = open(fetch(src), encoding="utf-8", errors="replace").read()
        units = [(g, n, src["cite"].format(**{"vol": src.get("vol", ""), **f}), tidy(t))
                 for g, n, f, t in PARSERS[src["format"]](body_lines(raw, src), src)]
        units = [u for u in units if u[3]]
        if not units:
            sys.exit(f"{src['id']}: parsed 0 units - check its format/start in library/sources.json")
        con.execute("INSERT INTO sources VALUES (?,?,?,?,?,?)", (src["id"], src["title"], src["tier"],
                    src.get("say", ""), src.get("context", 1), src["url"]))
        con.executemany("INSERT INTO units (source, grp, n, cite, text) VALUES (?,?,?,?,?)",
                        [(src["id"], *u) for u in units])
        print(f"  {src['id']:22} {len(units):6} units  ({src['tier']})")
    notes = parse_notes()
    con.execute("INSERT INTO sources VALUES ('notes', 'Your fact cards (library/notes/*.md)', 'history', '', 0, '')")
    con.executemany("INSERT INTO units (source, grp, n, cite, text) VALUES ('notes',?,?,?,?)", notes)
    print(f"  {'notes':22} {len(notes):6} units  (history)")
    con.execute("INSERT INTO fts(fts) VALUES ('rebuild')")
    con.commit()
    con.close()
    os.replace(DB + ".tmp", DB)
    print(f"Built {os.path.relpath(DB, HERE)} ({os.path.getsize(DB) / 1e6:.0f} MB)")


# ---------- Query ----------
def connect():
    if not os.path.exists(DB):
        sys.exit("No source library yet - run: python library.py build   (downloads ~20 MB of public-domain texts)")
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def available():
    return os.path.exists(DB)


def sources_info():
    with connect() as con:
        return {r["id"]: dict(r) for r in con.execute("SELECT * FROM sources")}


def fts_query(q):
    """Free text -> an FTS5 OR-query: quoted phrases kept, stop words dropped."""
    parts = []
    for tok in re.findall(r'"[^"]+"|[\w\']+', q):
        if tok.startswith('"'):
            words = re.findall(r"\w+", tok)
            if words:
                parts.append('"' + " ".join(words) + '"')
        else:
            w = re.sub(r"\W", "", tok)
            if w and w.lower() not in STOP and len(w) > 1:
                parts.append(f'"{w}"')
    return " OR ".join(parts)


def search(q, n=10, sources=None, per_source=None, exclude_sources=()):
    """Best units for a query: [{id, source, grp, n, cite, text, score}] (lower score = better)."""
    fq = fts_query(q)
    if not fq:
        return []
    with connect() as con:
        rows = con.execute("SELECT u.id, u.source, u.grp, u.n, u.cite, u.text, bm25(fts) AS score FROM fts "
                           "JOIN units u ON u.id = fts.rowid WHERE fts MATCH ? ORDER BY score LIMIT ?",
                           (fq, max(n * 20, 200))).fetchall()
    out, count = [], {}
    for r in rows:
        if (sources and r["source"] not in sources) or r["source"] in exclude_sources:
            continue
        if per_source and count.get(r["source"], 0) >= per_source:
            continue
        count[r["source"]] = count.get(r["source"], 0) + 1
        out.append(dict(r))
        if len(out) >= n:
            break
    return out


def range_cite(units):
    """The citation for consecutive units: 'Book of Jasher 7:24-26', or the shared heading."""
    first, last = units[0], units[-1]
    if first["cite"] == last["cite"]:
        return first["cite"]
    if ":" in first["cite"] and last["cite"].startswith(first["cite"].rsplit(":", 1)[0] + ":"):
        return f"{first['cite']}-{last['cite'].rsplit(':', 1)[1]}"     # verses of one chapter
    return f"{first['cite']} to {last['cite']}"


def passage_of(unit, context=None):
    """A hit with its neighbours (same chapter/section): {source, grp, lo, hi, units, cite, text}."""
    with connect() as con:
        ctx = context if context is not None else con.execute(
            "SELECT context FROM sources WHERE id=?", (unit["source"],)).fetchone()["context"]
        rows = [dict(r) for r in con.execute(
            "SELECT id, source, grp, n, cite, text FROM units WHERE source=? AND grp=? AND n BETWEEN ? AND ? ORDER BY n",
            (unit["source"], unit["grp"], unit["n"] - ctx, unit["n"] + ctx))]
    return make_passage(rows)


def make_passage(rows):
    return {"source": rows[0]["source"], "grp": rows[0]["grp"], "lo": rows[0]["n"], "hi": rows[-1]["n"],
            "units": rows, "cite": range_cite(rows), "text": " ".join(r["text"] for r in rows)}


def merge_passages(ps):
    """Join passages from the same chapter/section that overlap or touch."""
    out = []
    for p in ps:
        same = next((q for q in out if q["source"] == p["source"] and q["grp"] == p["grp"]
                     and p["lo"] <= q["hi"] + 1 and q["lo"] <= p["hi"] + 1), None)
        if not same:
            out.append(p)
            continue
        rows = {r["id"]: r for r in same["units"] + p["units"]}
        same.update(make_passage(sorted(rows.values(), key=lambda r: r["n"])))
    return out


def locate(excerpt, passage):
    """Which units of a passage contain the excerpt (word for word, ignoring case and punctuation)?
    Returns the exact citation, or None if the excerpt isn't there."""
    want = norm(excerpt)
    if not want:
        return None
    spans, pos = [], 0
    for r in passage["units"]:
        t = norm(r["text"])
        spans.append((pos, pos + len(t), r))
        pos += len(t) + 1
    full = " ".join(norm(r["text"]) for r in passage["units"])
    at = full.find(want)
    if at < 0:
        return None
    hit = [r for a, b, r in spans if a < at + len(want) and b > at]
    return range_cite(hit)


def show(cite):
    """Units for a citation: exact, a verse range ('Genesis 14:17-20') or a prefix ('1 Enoch 6')."""
    with connect() as con:
        rows = con.execute("SELECT * FROM units WHERE cite=? ORDER BY id", (cite,)).fetchall()
        m = re.match(r"^(.*\d+):(\d+)-(\d+)$", cite)
        if not rows and m:
            lo, hi = int(m.group(2)), int(m.group(3))
            rows = [r for r in con.execute("SELECT * FROM units WHERE cite LIKE ? ORDER BY id", (m.group(1) + ":%",))
                    if lo <= r["n"] <= hi]
        if not rows:
            rows = con.execute("SELECT * FROM units WHERE cite LIKE ? ORDER BY id LIMIT 200",
                               (cite.rstrip(".:") + "%",)).fetchall()
    return [dict(r) for r in rows]


# ---------- Scripture passages (KJV from the library) ----------
def book_name(name, con):
    want = " ".join(name.split()).lower()
    want = BOOK_ALIASES.get(want, want).lower()
    names = {re.sub(r"\s+\d+$", "", r[0]) for r in con.execute("SELECT DISTINCT grp FROM units WHERE source='kjv'")}
    exact = next((b for b in names if b.lower() == want), None)
    if exact:
        return exact
    # an abbreviation: 'Gen', 'Ps', '1 Kgs' -> the one book whose name starts with it ('1 Kgs' -> '1 K...')
    short = want.rstrip(".").replace(" ", "")
    hits = [b for b in names if b.lower().replace(" ", "").startswith(short)] if len(short) >= 2 else []
    if not hits and len(short) >= 3:    # '1 Kgs', 'Jdg': letters in order ('1kgs' ~ '1kings')
        hits = [b for b in names if re.fullmatch(".*".join(map(re.escape, short)) + ".*",
                                                b.lower().replace(" ", "")) and b.lower()[0] == short[0]]
    return hits[0] if len(hits) == 1 else None


def passage(ref, source="kjv"):
    """'Genesis 37:1-11', 'Exodus 1:8-2:10', 'Psalm 110', 'Genesis 14:17-20, 22' -> (label, lines)
    with lines like 'Genesis 37:3 Now Israel loved Joseph...' (bible-api.com style). None if the book
    isn't in the library."""
    m = re.match(r"^\s*((?:\d\s*)?[A-Za-z][A-Za-z ]*?)\s+(\d.*)$", ref)
    if not m:
        sys.exit(f"Can't read the reference {ref!r} (e.g. \"Genesis 37:1-11\")")
    with connect() as con:
        book = book_name(m.group(1), con)
        if not book:
            return None
        spans, chap = [], None
        for part in re.split(r"\s*,\s*", m.group(2).strip()):
            r = re.match(r"^(\d+)(?::(\d+))?(?:\s*-\s*(\d+)(?::(\d+))?)?$", part)
            if not r:
                sys.exit(f"Can't read {part!r} in {ref!r}")
            a, b, c, d = r.groups()
            if b is None and chap is not None and c is None and ":" not in part and len(spans):
                spans.append((chap, int(a), chap, int(a)))          # '..., 22' = verse 22 of the same chapter
                continue
            if b is None:                                            # whole chapter(s): 'Psalm 110', 'Genesis 1-2'
                spans.append((int(a), 1, int(c or a), 999))
            elif c is None:
                spans.append((int(a), int(b), int(a), int(b)))
            elif d is None:
                spans.append((int(a), int(b), int(a), int(c)))
            else:
                spans.append((int(a), int(b), int(c), int(d)))
            chap = spans[-1][2]
        lines = []
        for c1, v1, c2, v2 in spans:
            for c in range(c1, c2 + 1):
                lo, hi = (v1 if c == c1 else 1), (v2 if c == c2 else 999)
                rows = con.execute("SELECT n, text FROM units WHERE source=? AND grp=? AND n BETWEEN ? AND ? ORDER BY n",
                                   (source, f"{book} {c}", lo, hi)).fetchall()
                if not rows:
                    sys.exit(f"{ref}: {book} {c}:{lo} isn't in the KJV")
                lines += [f"{book} {c}:{n} {t}" for n, t in rows]
    label = f"{book} {m.group(2).strip()}"
    return label, "\n".join(lines)


def canon_ref(ref):
    """'Psalm 110:4' -> 'Psalms 110:4' (the KJV's book name; first verse of a range). Unchanged if unknown."""
    m = re.match(r"^\s*(.+?) (\d+):(\d+)", ref or "")
    if not m or not available():
        return (ref or "").strip()
    with connect() as con:
        book = book_name(m.group(1), con)
    return f"{book or m.group(1)} {m.group(2)}:{m.group(3)}"


def verse_exists(ref):
    """'Genesis 14:18' (or a range 'Genesis 14:18-20': its first verse) is a KJV verse in the library."""
    m = re.match(r"^(.+?) (\d+):(\d+)", ref.strip())
    if not m or not available():
        return False
    with connect() as con:
        book = book_name(m.group(1), con)
        return bool(book and con.execute("SELECT 1 FROM units WHERE source='kjv' AND grp=? AND n=?",
                                         (f"{book} {m.group(2)}", int(m.group(3)))).fetchone())


# ---------- CLI ----------
def main():
    ap = argparse.ArgumentParser(description="The source library: build it, search it, look up a citation.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build", help="download missing texts to library/raw/ and rebuild library/library.db")
    sub.add_parser("list", help="sources, tiers and unit counts")
    p = sub.add_parser("search", help="full-text search")
    p.add_argument("query")
    p.add_argument("--source", action="append", help="only this source id (repeatable)")
    p.add_argument("--n", type=int, default=10)
    p = sub.add_parser("show", help="the exact text for a citation, a verse range or a prefix")
    p.add_argument("cite")
    a = ap.parse_args()
    if a.cmd == "build":
        return build()
    if a.cmd == "list":
        with connect() as con:
            for r in con.execute("SELECT s.id, s.tier, s.title, COUNT(u.id) FROM sources s LEFT JOIN units u "
                                 "ON u.source = s.id GROUP BY s.id ORDER BY s.rowid"):
                print(f"  {r[0]:22} {r[1]:10} {r[3]:6}  {r[2]}")
        return
    if a.cmd == "search":
        for h in search(a.query, a.n, a.source):
            print(f"\n[{h['source']}] {h['cite']}\n  {h['text'][:400]}{'...' if len(h['text']) > 400 else ''}")
        return
    rows = show(a.cite)
    if not rows:
        sys.exit(f"Nothing in the library is cited as {a.cite!r}")
    for r in rows:
        print(f"{r['cite']}  {r['text']}\n")


if __name__ == "__main__":
    main()
