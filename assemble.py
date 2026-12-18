"""
Runs ON YOUR LAPTOP (CPU). Step 3: images + narration -> finished video.

Reads   images/<story>/scene_XX.png, images/<story>/audio/scene_XX.wav (from voice.py)
Writes  images/<story>/<story>.mp4

Each scene is shown for exactly as long as its narration, as a slow eased camera move with
depth parallax (see motion.py), crossfading into the next scene; the video fades in from and
out to black. Subtitles are timed from the narration and burned in, with names and key words in gold
(captions.keywords). On-screen layers (profile "overlays"): a title card over the opening (story
"title_card": two lines), a name tag the first time a character is seen and named (story "labels" or the
character's name), a verse tag on scenes that quote scripture
and an optional corner logo. A scene's "hits" add a camera shake or a light flare on one spoken word
(see motion.py), and motion "dust" floats faint dust over the whole video. A scene's "atmos" (storm, rain,
lightning, underwater, heartbeat, heat, godrays, night, embers, sea, memory) adds a full-frame atmosphere and its background sound, and
"sfx" adds one-off sounds; thunder follows every lightning flash and a boom every shake (see atmos.py). Format comes from the
channel profile (story "format" overrides). Background music comes from music/<channel>/
(see music.py for tracks, moods, volume, ducking, previews).
End card: the profile's "end_card" ({"short": "endcards/<channel>_short.mp4"}, drawn by endcard.py) is played after
the last scene, with its own sound; a story turns it off with "end_card": false.

Usage:
    python assemble.py                      # every story in images/
    python assemble.py joseph_part1         # just one
    python assemble.py joseph_part1 --track calm.mp3 --volume-db -16 --start 10
    python assemble.py --no-music
    python assemble.py --flat               # no depth parallax (plain Ken Burns)
    python assemble.py --no-effects         # ignore scene effects (fire flicker, swaying trees, atmos looks, ...)
    python assemble.py --no-sfx             # no sound effects (atmos sounds, thunder, booms)
    python assemble.py --transition dissolve --transition-s 1.0
    python assemble.py joseph_part1 --fresh     # ignore the render cache and redo every clip

Render cache: images/<story>/.work keeps each scene's moving clip and each encoded part (BATCH scenes) with a
key of everything that went into it, so a rerun only redoes what changed, and a crash loses one part at most.
The parts are joined without re-encoding and the finished sound is added last, so memory use stays about the
same however long the video is.
"""
import argparse, glob, json, os, shutil, sys, textwrap
import atmos as atm
import motion
import music as bgm
import re
from common import HERE, duration, load_story, ref_base, run, scene_pads_each, story_dirs, story_setting

# ---------- Look (keep fixed so every video matches) ----------
FPS = 30
BATCH = 8                   # scenes per encoded part: memory stays flat however long the video (one run over 38 full-HD clips needs >5 GB)
SIZES = {"short": (1080, 1920), "long": (1920, 1080)}
# Final video codec: AV1 (SVT-AV1 preset 8, CRF 24) matched x264 medium CRF 20 on quality (SSIM 0.9897 vs 0.9899)
# at 47% of the file size; it encodes ~1.8x slower. YouTube takes AV1 uploads.
FINAL_VIDEO = ["-c:v", "libsvtav1", "-preset", "8", "-crf", "24"]
SUB_FONT = "DejaVu Serif"
WORDS_PER_CAPTION = {"short": 6, "long": 10}
SHORT_MAX_S = 180            # YouTube Shorts are at most 3:00; assemble warns at this length
# Caption/overlay colours: profile/story captions.colors {text, accent, outline, box} as #RRGGBB overrides these.
# accent = names/key words, title line 2, tags, the spoken word when highlighting; box = behind tags/verse refs.
COLORS = {"text": "#FFFFFF", "accent": "#F0C84F", "outline": "#000000", "box": "#141414"}
PAL = {}


def ass_colour(hex_rgb, alpha=0):
    """#RRGGBB -> ASS &HAABBGGRR (alpha 0 = opaque, 255 = clear)."""
    h = hex_rgb.lstrip("#")
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def set_palette(colors=None):
    c = {**COLORS, **(colors or {})}
    PAL.update({k: ass_colour(v) for k, v in c.items()})
    PAL.update({k + "_tag": "&H" + ass_colour(v)[4:] + "&" for k, v in c.items()})   # inline \\c form: &HBBGGRR&


set_palette()

# Colour grades (profile/story "grade"): one look over every picture, applied before the captions so the
# text keeps its own colours. "memory": a story being remembered - warm amber, faded blacks, softer
# colour, a dark vignette and a little film grain.
GRADES = {
    "memory": ("eq=saturation=0.8:contrast=0.95:gamma=1.1,"
               "colorbalance=rs=0.05:gs=0.01:bs=-0.07:rm=0.06:gm=0.02:bm=-0.06:rh=0.05:gh=0.02:bh=-0.07,"
               "curves=all='0/0.07 0.5/0.5 1/0.94',vignette=angle=PI/5,noise=alls=4:allf=u"),
    "none": "",
}


def grade_filter(story, channel):
    g = story.get("grade", channel.get("grade", "none")) or "none"
    if g not in GRADES and "=" not in str(g):
        sys.exit(f"Unknown grade '{g}' (one of: {', '.join(GRADES)}, or an ffmpeg filter chain)")
    return GRADES.get(g, g)
OVERLAYS = {"title_s": 3.2, "name_tags": True, "verse_tags": True, "logo": None,
            "tag_s": 2.6}


# ---------- Key words (gold in the captions) ----------
def _bare(word):
    return re.sub(r"(’s|'s)$", "", re.sub(r"^\W+|\W+$", "", word)).lower()


def keywords(story):
    """Names: capitalised words that don't start a sentence (Adam, Eden, Herod)."""
    out = set()
    for sc in story["scenes"]:
        toks = sc.get("narration", "").split()
        for i, t in enumerate(toks):
            w = re.sub(r"^\W+", "", t)
            if not w[:1].isupper() or w in ("I", "I'm", "I'll") or i == 0 or re.search(r"[.!?:“\"]\W*$", toks[i - 1]):
                continue
            out.add(_bare(w))
    return out - {"", "the", "a", "an", "of", "and", "in", "on", "to", "for", "with", "his", "her", "my", "your"}


def paint(word, keys):
    return f"{{\\c{PAL['accent_tag']}}}{word}{{\\c{PAL['text_tag']}}}" if keys and _bare(word) in keys else word


# ---------- Subtitles ----------
def ass_time(t):
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def chunk_sizes(n_words, words_per):
    """Even chunks (13 words at 6 per caption -> 5+4+4, never a lone trailing word)."""
    n = max(1, -(-n_words // words_per))
    size, extra = divmod(n_words, n)
    return [size + (1 if k < extra else 0) for k in range(n)]


def timed_captions(timings, start, words_per, highlight=None, keys=None):
    """Chunks timed from the real word times (voice.py's words.json). Each caption stays up until
    the next one starts. highlight (an ASS colour) also colours the word being spoken; keys (keywords())
    are always gold."""
    events, i, sizes = [], 0, chunk_sizes(len(timings), words_per)
    for k, size in enumerate(sizes):
        chunk = timings[i:i + size]
        nxt = timings[i + size]["s"] if i + size < len(timings) else chunk[-1]["e"] + 0.15
        a, b = start + chunk[0]["s"], start + max(nxt, chunk[-1]["e"])
        if not highlight:
            events.append((a, b, " ".join(paint(w["w"], keys) for w in chunk)))
        else:
            for j, w in enumerate(chunk):
                wa = a if j == 0 else start + w["s"]
                wb = start + chunk[j + 1]["s"] if j + 1 < len(chunk) else b
                text = " ".join(f"{{\\c{highlight}}}{x['w']}{{\\c{PAL['text_tag']}}}" if x is w else paint(x["w"], keys)
                                for x in chunk)
                events.append((wa, wb, text))
        i += size
    return events


def load_timings(story_dir, scene):
    """Word times for the scene if voice.py made them for this exact narration, else None."""
    p = os.path.join(story_dir, "audio", f"scene_{scene['id']:02d}.words.json")
    if not os.path.exists(p):
        return None
    words = json.load(open(p)).get("words") or []
    return words if [w["w"] for w in words] == scene["narration"].split() else None


def scene_hits(scene, timings, lead_in):
    """The scene's "hits" (shake / flare) as {"type", "t" (clip seconds), "k", "x", "y"}: "word" lands it on
    the first spoken word that matches (needs voice.py's word times), else "at" seconds into the speech."""
    out = []
    for h in scene.get("hits") or []:
        if h.get("type") not in ("shake", "flare"):
            continue
        at = float(h.get("at", 0.0))
        if h.get("word") and timings:
            hit = next((x for x in timings if _bare(x["w"]) == _bare(h["word"])), None)
            if hit:
                at = float(hit["s"])
        out.append({**h, "t": lead_in + at, "k": float(h.get("strength", 1.0))})
    return out


def captions(text, start, length, words_per, keys=None):
    """Fallback without word times: chunks timed by their share of the characters."""
    words = text.split()
    # even chunks (13 words at 6 per caption -> 5+4+4, never a lone trailing word)
    n = max(1, -(-len(words) // words_per))
    size, extra = divmod(len(words), n)
    chunks, i = [], 0
    for k in range(n):
        step = size + (1 if k < extra else 0)
        chunks.append(" ".join(paint(x, keys) for x in words[i:i + step]))
        i += step
    total = sum(len(c) for c in chunks) or 1
    t, out = start, []
    for c in chunks:
        d = length * len(c) / total
        out.append((t, t + d, c))
        t += d
    return out


def write_ass(path, events, w, h, fmt, fade=True, font=SUB_FONT, layers=()):
    """events: captions (start, end, text). layers: (start, end, style, text) on the overlay styles."""
    size = int(h * (0.038 if fmt == "short" else 0.05))
    margin_v = int(h * (0.22 if fmt == "short" else 0.07))   # clear of the Shorts UI
    big = int(h * (0.04 if fmt == "short" else 0.065))
    tag = int(h * (0.022 if fmt == "short" else 0.03))
    ml = int(w * 0.08)
    shade = "&H70" + PAL["outline"][4:]              # soft drop shadow in the outline colour
    box = "&H30" + PAL["box"][4:]                    # tags: the box colour, slightly see-through
    head = textwrap.dedent(f"""\
        [Script Info]
        ScriptType: v4.00+
        PlayResX: {w}
        PlayResY: {h}
        WrapStyle: 0

        [V4+ Styles]
        Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
        Style: Default,{font},{size},{PAL['text']},{PAL['text']},{PAL['outline']},{shade},1,0,0,0,100,100,1,0,1,{max(2, size // 11)},{max(1, size // 18)},2,{ml},{ml},{margin_v},1
        Style: Title,{font},{big},{PAL['text']},{PAL['text']},{PAL['outline']},{shade},1,0,0,0,100,100,3,0,1,{max(3, big // 10)},{max(1, big // 16)},8,{ml},{ml},{int(h * 0.11)},1
        Style: Tag,{font},{tag},{PAL['text']},{PAL['text']},{box},&H00000000,1,0,0,0,100,100,4,0,3,{max(4, tag // 3)},0,2,{ml},{ml},{margin_v + int(size * 1.9)},1
        Style: Verse,{font},{tag},{PAL['accent']},{PAL['accent']},{box},&H00000000,0,1,0,0,100,100,1,0,3,{max(4, tag // 3)},0,1,{ml},{ml},{margin_v + int(size * 3.4)},1

        [Events]
        Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
        """)
    with open(path, "w") as f:
        f.write(head)
        for a, b, t in events:
            f.write(f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Default,,0,0,0,,"
                    f"{'{\\fad(120,120)}' if fade else ''}{t}\n")
        for a, b, style, t in layers:
            fx = "{\\fad(250,250)}" if style == "Title" else "{\\fad(150,150)}"
            f.write(f"Dialogue: 2,{ass_time(a)},{ass_time(b)},{style},,0,0,0,,{fx}{t}\n")


def overlay_layers(story, channel, starts, lengths, pads):
    """The on-screen layers (see the module docstring), as write_ass() layers."""
    ov = {**OVERLAYS, **(channel.get("overlays") or {}), **(story.get("overlays") or {})}
    out = []
    tc = story.get("title_card")
    if tc and ov.get("title_s"):
        lines = [str(x).strip().upper() for x in (tc if isinstance(tc, list) else [tc]) if str(x).strip()]
        if lines:
            text = lines[0] + "".join(f"\\N{{\\c{PAL['accent_tag']}}}{x}" for x in lines[1:2])
            out.append((0.0, min(float(ov["title_s"]), sum(lengths)), "Title", text))
    labels = story.get("labels") or {}
    chars = list(story.get("characters", {}))
    seen = set()
    for sc, t0, ln in zip(story["scenes"], starts, lengths):
        a, b = t0 + (pads[sc["id"]][0] if isinstance(pads, dict) else pads), t0 + ln
        if ov.get("name_tags"):
            words = {_bare(x) for x in sc.get("narration", "").split()}
            for ph in re.findall(r"\{([A-Z0-9_]+)\}", sc.get("image_prompt", "")):
                base = ref_base(ph, chars) if ph in chars else ph
                label = labels.get(ph) or labels.get(base)
                if not label and (labels or ph not in chars or _bare(base.replace("_", " ")) not in words):
                    continue        # an explicit labels block names exactly who/what gets a tag
                key = label or base
                if key in seen:
                    continue
                seen.add(key)
                out.append((a, min(b, a + float(ov["tag_s"])), "Tag", (label or base.replace("_", " ")).upper()))
                break               # one tag per scene
        q = sc.get("quote") or {}
        if ov.get("verse_tags") and q.get("ref"):
            out.append((a, b, "Verse", q["ref"].upper()))
    return out


def logo_path(story, channel):
    ov = {**OVERLAYS, **(channel.get("overlays") or {}), **(story.get("overlays") or {})}
    p = ov.get("logo")
    if not p:
        return None
    p = p if os.path.isabs(p) else os.path.join(HERE, p)
    if not os.path.exists(p):
        print(f"  (logo {p} not found - left out)")
        return None
    return p



def end_card_path(story, channel, fmt):
    """The end-card clip for this format (story "end_card" overrides the profile; false = none), or None."""
    ec = story.get("end_card", channel.get("end_card"))
    p = ec.get(fmt) if isinstance(ec, dict) else ec
    if not p or not isinstance(p, str):
        return None
    p = p if os.path.isabs(p) else os.path.join(HERE, p)
    if not os.path.exists(p):
        print(f"  (end card {p} not found - left out; python endcard.py draws it)")
        return None
    return p


# ---------- Video ----------
# ---------- render cache: images/<story>/.work keeps every scene clip and every encoded part with a key of
# everything that went into it; a rerun reuses whatever is unchanged (python assemble.py <id> --fresh to clear)
def _key(*parts):
    import hashlib
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _file_sig(path):
    st = os.stat(path)
    return [os.path.basename(path), st.st_size, st.st_mtime_ns]


def _code_sig(name):
    import hashlib
    return hashlib.sha1(open(os.path.join(HERE, name), "rb").read()).hexdigest()


def _cached(path, key):
    try:
        return os.path.exists(path) and open(path + ".key").read() == key
    except OSError:
        return False


def _store(path, key):
    """A finished render: <path>.part.mp4 -> <path>, then its key (a crash leaves no key, so it is redone)."""
    os.replace(path + ".part.mp4", path)
    with open(path + ".key", "w") as f:
        f.write(key)


def _prune(work, keep):
    keep = {os.path.abspath(k) for k in keep} | {os.path.abspath(k) + ".key" for k in keep}
    for f in glob.glob(os.path.join(work, "*")):
        if os.path.isfile(f) and os.path.abspath(f) not in keep and not f.endswith((".npy",)):
            os.remove(f)


def assemble_story(story_dir, music_overrides=None, use_music=True, motion_overrides=None, use_sfx=True, fresh=False):
    story, channel = load_story(story_dir)
    sid = os.path.basename(story_dir)
    fmt = story_setting(story, channel, "format", "short")
    mov = motion.resolve(story, channel)
    mov.update({k: v for k, v in (motion_overrides or {}).items() if v is not None})
    mix = bgm.resolve(story, channel, music_overrides)
    track = bgm.pick_track(mix, channel["name"], story["story"]) if use_music else None
    w, h = SIZES[fmt]
    work = os.path.join(story_dir, ".work")
    if fresh:
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)

    print(f"\n=== {sid} [{channel['name']}]: {len(story['scenes'])} scenes, {fmt} {w}x{h} ===")
    print(f"  motion: parallax {'on' if mov['parallax'] else 'off'} (strength {mov['strength']}), "
          f"{mov['transition']} {mov['transition_s']}s, fade in {mov['fade_in']}s / out {mov['fade_out']}s")
    if track:
        print(f"  music: {bgm.describe(mix, track)}")
    elif use_music and mix.get("track") != "none":
        print(f"  (no music: add tracks to music/{channel['name']}/"
              + (f" - mood: {channel['music_mood']})" if channel.get("music_mood") else ")"))

    scenes = story["scenes"]
    n = len(scenes)
    T = max(0.0, float(mov["transition_s"])) if n > 1 else 0.0
    cap = {**{"words": WORDS_PER_CAPTION[fmt], "highlight": False, "keywords": False, "font": SUB_FONT},
           **channel.get("captions", {}), **story.get("captions", {})}
    set_palette(cap.get("colors"))
    colour = PAL["accent_tag"] if cap["highlight"] is True else (cap["highlight"] or None)
    keys = keywords(story) if cap["keywords"] else None
    PADS = scene_pads_each(story, channel)      # scene id -> (lead_in, tail); ~0 where a sentence runs on
    lengths, starts, events, t, timed = [], [], [], 0.0, 0
    for s in scenes:
        img = os.path.join(story_dir, f"scene_{s['id']:02d}.png")
        wav = os.path.join(story_dir, "audio", f"scene_{s['id']:02d}.wav")
        if not os.path.exists(img):
            sys.exit(f"Missing image {img} - run python make_images.py first")
        if not os.path.exists(wav):
            sys.exit(f"Missing narration {wav} - run python voice.py {sid} first")
        speech = duration(wav)
        LEAD_IN, TAIL = PADS[s["id"]]
        lengths.append(LEAD_IN + speech + TAIL)
        starts.append(t)
        timings = load_timings(story_dir, s)
        if timings:
            events += timed_captions(timings, t + LEAD_IN, int(cap["words"]), colour, keys)
            timed += 1
        else:
            events += captions(s["narration"], t + LEAD_IN, speech, int(cap["words"]), keys)
        t += lengths[-1]
    total = t
    card = end_card_path(story, channel, fmt)
    card_s = duration(card) if card else 0.0
    if card:
        print(f"  end card: {os.path.relpath(card, HERE)} (+{card_s:.1f}s)")
    if fmt == "short" and total + card_s >= SHORT_MAX_S:
        # caught here, before minutes of rendering: YouTube won't treat a 3:00+ upload as a Short
        print(f"  WARNING: {total + card_s:.1f}s" + (f" with the end card" if card else "") + f" reaches the {SHORT_MAX_S}s Shorts limit - cut at least {total + card_s - SHORT_MAX_S + 0.5:.1f}s: shorten "
              f"the story's pacing \"tail\" (each scene's pause) or cut a line - don't speed the voice up.")

    # 1. one silent moving clip per scene; all but the last run T longer to overlap the crossfade
    clips = []
    dust = motion.Dust(w, h, float(mov["dust"])) if mov.get("dust") else None
    sfx_set = atm.resolve(story, channel)
    timeline = {}                     # scene id -> (start, length, [(shake time, strength)]) for the sound effects
    code = _code_sig("motion.py")     # a change to the motion code re-renders every clip,
    code_atmos = _code_sig("atmos.py")  # a change to atmos.py only the clips with an atmos
    clip_keys = []
    for i, (s, length) in enumerate(zip(scenes, lengths)):
        img = os.path.join(story_dir, f"scene_{s['id']:02d}.png")
        depth = None
        if mov["parallax"]:
            depth = motion.depth_map(img, os.path.join(story_dir, "depth", f"scene_{s['id']:02d}.npy"))
        move = motion.move_for(s, i)
        fx = motion.effect_masks(img, s.get("effects"), os.path.join(story_dir, "masks"), s["id"]) \
            if mov["effects"] else []
        clip = os.path.join(work, f"scene_{s['id']:02d}.mp4")
        hits = scene_hits(s, load_timings(story_dir, s), PADS[s["id"]][0]) if mov["effects"] else []
        kinds = atm.kinds_of(s) if mov["effects"] else []
        seconds = length + (T if i < n - 1 else 0)
        key = _key(code, code_atmos if kinds else None, _file_sig(img), w, h, FPS, round(seconds, 4), round(starts[i], 4), move, mov,
                   s.get("effects") if mov["effects"] else None, hits, kinds, mov.get("dust"))
        cached = _cached(clip, key)
        if not cached:
            look = atm.Visual(kinds, w, h, length, s["id"]) if kinds else None
            motion.render_clip(img, depth, clip + ".part.mp4", w, h, seconds, FPS, move, mov, fx,
                               hits=hits, t0=starts[i], dust=dust, atmos=look)
            _store(clip, key)
        timeline[s["id"]] = (starts[i], length, [(x["t"], x["k"]) for x in hits if x["type"] == "shake"])
        clips.append(clip)
        clip_keys.append(key)
        extra = [t for t, _, _ in fx] + kinds
        print(f"  scene {s['id']:02d}: {length:4.1f}s  {move}" + (f"  + {', '.join(extra)}" if extra else "")
              + ("  (cached)" if cached else ""), flush=True)

    layers = overlay_layers(story, channel, starts, lengths, PADS)

    # 2. narration on the same timeline (identical gaps), as one track
    voice = os.path.join(work, "voice.wav")
    bgm.narration_track(story_dir, story, voice, PADS)
    sfx_wav = None
    has_sounds = any(atm.kinds_of(s) or s.get("sfx") for s in scenes) \
        or (sfx_set["hit_booms"] and any(v[2] for v in timeline.values()))
    if use_sfx and sfx_set["on"] and mov["effects"] and has_sounds:
        def word_time(sc, word):
            tm = load_timings(story_dir, sc)
            hit = next((x for x in tm or [] if _bare(x["w"]) == _bare(word)), None)
            return PADS[sc["id"]][0] + float(hit["s"]) if hit else None
        track_fx = atm.sfx_track(scenes, timeline, total, sfx_set, word_time)
        sfx_wav = atm.write_mix_ready(track_fx, voice, os.path.join(work, "sfx.wav"), sfx_set["volume_db"], sfx_set.get("duck_db", 4.0))
        print(f"  sound effects: {', '.join(sorted({k for s in scenes for k in atm.kinds_of(s)})) or 'hits/sfx only'}"
              f" at {float(sfx_set['volume_db']):+.0f} dB under the voice")

    # 3. crossfades -> fades -> subtitles, + narration (+ music), one final encode
    ass = os.path.join(work, "subs.ass")
    write_ass(ass, events, w, h, fmt, fade=not colour, font=cap["font"], layers=layers)
    if layers:
        kinds = {}
        for _, _, st, _ in layers:
            kinds[st] = kinds.get(st, 0) + 1
        print("  overlays: " + ", ".join(f"{v} {k.lower()}" for k, v in kinds.items()))
    print(f"  captions: {timed}/{n} scenes timed from the words" + (" (highlighting each word)" if colour else "")
          + ("" if timed == n else " - run python voice.py for exact timing"))
    # 3a. the finished sound: narration (+ effects) (+ music), levelled once, as one wav
    audio = os.path.join(work, "audio.wav")
    cmd, graph = ["ffmpeg", "-y", "-i", voice], []
    si = None
    if sfx_wav:
        cmd += ["-i", sfx_wav]
        si = 1
    ni = 2 if sfx_wav else 1
    if track:
        inputs, chain = bgm.mix_args(mix, track, total, "[0:a]", ni, sfx_label=f"[{si}:a]" if sfx_wav else None)
        cmd += inputs
        graph.append(chain)
    elif sfx_wav:
        graph.append(f"[0:a][1:a]amix=inputs=2:duration=first:normalize=0,loudnorm=I={bgm.VOICE_LUFS}:TP=-1.5[a]")
    else:
        graph.append(f"[0:a]loudnorm=I={bgm.VOICE_LUFS}:TP=-1.5[a]")
    run(cmd + ["-filter_complex", ";".join(graph), "-map", "[a]", "-t", f"{total:.3f}",
               "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", audio])

    # 3b. the picture in segments of BATCH scenes, each encoded once and kept (cached) - memory stays the same
    #     however long the video is, and a crash or a changed scene costs one segment, not the whole video.
    #     A segment also decodes the scene before it, so the crossfade across its start is drawn exactly.
    print("  encoding the final video (narration, music, captions)...", flush=True)
    fo = min(float(mov["fade_out"]), total / 3)
    grade = grade_filter(story, channel)
    fades = ((f"fade=t=in:st=0:d={float(mov['fade_in']):.2f}," if float(mov["fade_in"]) > 0 else "")   # 0 = open hard
             + (f"fade=t=out:st={total - fo:.3f}:d={fo:.2f}," if fo > 0 else ""))                    # 0 = loop cleanly
    logo = logo_path(story, channel)
    ass_sig = _key(open(ass, encoding="utf-8").read())
    groups = [list(range(i, min(i + BATCH, n))) for i in range(0, n, BATCH)]
    frames = [round(starts[g[0]] * FPS) for g in groups] + [round(total * FPS)]
    segs = []
    for gi, idx in enumerate(groups):
        use = ([idx[0] - 1] if idx[0] > 0 else []) + idx
        t_chain = starts[use[0]]
        f0, f1 = frames[gi], frames[gi + 1]
        sf = round((f0 / FPS - t_chain) * FPS)
        pc, chain, lab, off = ["ffmpeg", "-y"], [], "[0:v]", 0.0
        for j, i in enumerate(use):
            pc += ["-i", clips[i]]
            if j:
                off += lengths[use[j - 1]]
                chain.append(f"{lab}[{j}:v]xfade=transition={mov['transition']}:duration={T:.3f}:offset={off:.3f}[p{j}]")
                lab = f"[p{j}]"
        vf = (f"{lab}settb=AVTB,fps={FPS},trim=start_frame={sf}:end_frame={sf + f1 - f0},"
              f"setpts=PTS-STARTPTS+{f0 / FPS:.6f}/TB," + (grade + "," if grade else "") + fades + f"subtitles='{ass}'")
        if logo:
            pc += ["-loop", "1", "-i", logo]
            lw, m = int(w * 0.075), int(w * 0.045)
            chain.append(vf + "[vs]")
            chain.append(f"[{len(use)}:v]scale={lw}:-1,format=rgba,colorchannelmixer=aa=0.85[lg];"
                         f"[vs][lg]overlay=W-w-{m}:{int(h * 0.04)}:shortest=1,format=yuv420p,setpts=PTS-STARTPTS[v]")
        else:
            chain.append(vf + ",format=yuv420p,setpts=PTS-STARTPTS[v]")
        seg = os.path.join(work, f"seg_{gi:02d}.mp4")
        key = _key([clip_keys[i] for i in use], ";".join(chain), ass_sig, FINAL_VIDEO, FPS,
                   _file_sig(logo) if logo else None)
        cached = _cached(seg, key)
        if not cached:
            run(pc + ["-filter_complex", ";".join(chain), "-map", "[v]", "-frames:v", str(f1 - f0),
                      *FINAL_VIDEO, "-r", str(FPS), "-an", "-f", "mp4", seg + ".part.mp4"])
            _store(seg, key)
        segs.append(seg)
        print(f"  part {gi + 1}/{len(groups)}: scenes {scenes[idx[0]]['id']}-{scenes[idx[-1]]['id']}"
              + ("  (cached)" if cached else ""), flush=True)

    # 3c. join the parts without re-encoding and add the sound
    #     The end card (encoded like the parts) is joined the same way; its sound goes after the story's.
    card_v = os.path.join(work, "endcard.mp4")
    if card:
        run(["ffmpeg", "-y", "-i", card, "-map", "0:v", "-c:v", "copy", "-an", "-f", "mp4", card_v])
        joined = os.path.join(work, "audio_card.wav")
        run(["ffmpeg", "-y", "-i", audio, "-i", card, "-filter_complex",
             f"[0:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS[s];[1:a]aresample=48000,aformat=channel_layouts=stereo[c];"
             "[s][c]concat=n=2:v=0:a=1[a]", "-map", "[a]", "-c:a", "pcm_s16le", "-ar", "48000", joined])
        os.replace(joined, audio)
    listing = os.path.join(work, "parts.txt")
    with open(listing, "w") as f:
        f.writelines(f"file '{os.path.abspath(x)}'\n" for x in segs + ([card_v] if card else []))
    out = os.path.join(story_dir, f"{sid}.mp4")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", listing, "-i", audio, "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", f"{total + card_s:.3f}",
         "-movflags", "+faststart", "-f", "mp4", out + ".part"])
    os.replace(out + ".part", out)     # only a finished file gets the real name
    for x in (voice, audio, listing, card_v) + ((sfx_wav,) if sfx_wav else ()):
        if os.path.exists(x):
            os.remove(x)
    _prune(work, clips + segs)
    print(f"  -> {out}  ({total + card_s:.1f}s" + (f", end card included" if card else "") + ")")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("stories", nargs="*", help="story names (default: all in images/)")
    bgm.add_mix_flags(ap)
    ap.add_argument("--music", dest="track", help=argparse.SUPPRESS)   # old name for --track
    ap.add_argument("--no-music", action="store_true", help="no background music")
    ap.add_argument("--flat", action="store_true", help="no depth parallax (plain Ken Burns)")
    ap.add_argument("--no-effects", action="store_true", help="ignore scene effects (fire, sway, atmos looks, ...)")
    ap.add_argument("--no-sfx", action="store_true", help="no sound effects (atmos sounds, thunder, booms)")
    ap.add_argument("--strength", type=float, help="parallax strength (1.0 default)")
    ap.add_argument("--transition", help="crossfade style: fade, dissolve, fadeblack, smoothleft, circleopen, ...")
    ap.add_argument("--transition-s", type=float, help="crossfade length (s)")
    ap.add_argument("--fresh", action="store_true", help="ignore the render cache (images/<story>/.work) and redo every clip")
    args = ap.parse_args()

    mo = {"parallax": False if args.flat else None, "effects": False if args.no_effects else None, "strength": args.strength,
          "transition": args.transition, "transition_s": args.transition_s}
    for d in story_dirs(args.stories):
        assemble_story(d, bgm.overrides_from(args), use_music=not args.no_music, motion_overrides=mo, use_sfx=not args.no_sfx, fresh=args.fresh)
