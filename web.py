"""
Runs ON YOUR LAPTOP. A local web interface for the whole pipeline: stories, scenes, takes, portraits,
drafting (API or copy-paste chat), rendering, voice, video, channels, ideas, library - in one page.

Usage:
    python web.py                 # http://127.0.0.1:8765
    python web.py --port 9000

Standard library only. It listens on 127.0.0.1 (this computer only) and has no login, so don't expose it.
Every action runs the existing scripts (script.py, chat_draft.py, make_images.py, make_episode.py, voice.py,
assemble.py, refs.py, pick.py, checks.py, ideas.py, playlists.py, library.py) as background jobs, so their
rules and gates still apply; their output streams to the Jobs page. Approving is a button a HUMAN clicks
after reading the story; engine stories (with segments) are approved through `checks.py --approve`.
"""
import argparse, glob, json, mimetypes, os, re, shutil, signal, subprocess, sys, threading, time
import atmos
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from common import (IMAGES_DIR, SCENES_DIR, channel_names, image_problems, load_channel, load_dotenv,
                    validate_story)

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, "web")
CHANNELS_DIR = os.path.join(HERE, "channels")
REFS_DIR = os.path.join(HERE, "refs")
IDEAS_DIR = os.path.join(HERE, "ideas")
PROMPTS_DIR = os.path.join(HERE, "prompts")
STORY_ID = re.compile(r"^[a-z0-9_-]+$")
NAME = re.compile(r"^[A-Za-z0-9_-]+$")
TAKE = re.compile(r"scene_(\d+)_s(\d+)\.png$")
REF_TAKE = re.compile(r"^(.+)_s(\d+)\.png$")
PY = sys.executable
load_dotenv()


# ---------- background jobs ----------
JOBS, JOBS_LOCK = {}, threading.Lock()


class Job:
    def __init__(self, jid, label, argv, story=None):
        self.id, self.label, self.argv, self.story = jid, label, argv, story
        self.out, self.code, self.started, self.ended = "", None, time.time(), None
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen(argv, cwd=HERE, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1, env=env,
                                     start_new_session=True)     # own process group: Stop ends its children too
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.out += line
        self.code = self.proc.wait()
        self.ended = time.time()

    def info(self, since=0):
        return {"id": self.id, "label": self.label, "story": self.story, "cmd": " ".join(self.argv[1:]),
                "running": self.code is None, "code": self.code, "started": self.started, "ended": self.ended,
                "out": self.out[since:], "len": len(self.out)}


def start_job(label, script, args, story=None):
    with JOBS_LOCK:
        jid = str(len(JOBS) + 1)
        JOBS[jid] = Job(jid, label, [PY, script] + [str(a) for a in args], story)
    print(f"[job {jid}] {label}: {script} {' '.join(map(str, args))}")
    return JOBS[jid]


def opt(args, flag, value):
    if value not in (None, "", False):
        args += [flag] if value is True else [flag, str(value)]
    return args


def story_arg(p):
    s = str(p.get("story") or "")
    if not STORY_ID.match(s):
        raise ValueError("bad story id")
    return s


def build_action(p):
    """action name + params -> (label, script, args, story). Only these commands can be run."""
    a = p.get("action")
    if a == "make_episode":
        s = story_arg(p)
        return f"Make episode {s}", "make_episode.py", opt([s], "--backend", p.get("backend")), s
    if a == "render":
        s = story_arg(p)
        if p.get("only") and not re.match(r"^\d+(,\d+)*$", str(p["only"])):
            raise ValueError("only must look like 3,5")
        takes = int(p["takes"]) if p.get("takes") else None
        args = opt(opt(opt([s], "--only", p.get("only")), "--takes", takes), "--backend", p.get("backend"))
        return f"Render {s}" + (f" scenes {p['only']}" if p.get("only") else ""), "make_images.py", args, s
    if a == "voice":
        s = story_arg(p)
        return f"Voice {s}", "voice.py", opt([s], "--names-ok", bool(p.get("names_ok"))), s
    if a == "assemble":
        s = story_arg(p)
        args = opt(opt(opt(opt([s], "--no-music", bool(p.get("no_music"))), "--flat", bool(p.get("flat"))),
                       "--no-effects", bool(p.get("no_effects"))), "--no-sfx", bool(p.get("no_sfx")))
        args = opt(args, "--fresh", bool(p.get("fresh")))
        return f"Assemble {s}", "assemble.py", args, s
    if a == "preview":
        s = story_arg(p)
        if not str(p.get("scene", "")).isdigit():
            raise ValueError("scene must be a number")
        return f"Preview {s} scene {p['scene']}", "motion.py", ["preview", s, str(int(p["scene"]))], s
    if a == "checks":
        s = story_arg(p)
        return f"Checks {s}", "checks.py", opt([s], "--approve", bool(p.get("approve"))), s
    if a == "refs_make":
        s = story_arg(p)
        args = ["make", s]
        if p.get("redo"):
            if not NAME.match(str(p["redo"])):
                raise ValueError("bad name")
            args += ["--redo", p["redo"]]
        return f"Portraits for {s}", "refs.py", opt(args, "--backend", p.get("backend")), s
    if a == "refs_pick":
        s = story_arg(p)
        if not NAME.match(str(p.get("name"))) or not str(p.get("seed")).isdigit():
            raise ValueError("bad portrait name/seed")
        return f"Approve portrait {p['name']}", "refs.py", ["pick", s, p["name"], p["seed"]], s
    if a == "draft":
        args = ["--channel", p["channel"], "--brief", p["brief"]]
        for k in ("passage", "id", "continue_from", "provider", "scenes"):
            opt(args, "--" + k.replace("_", "-"), p.get(k))
        opt(args, "--no-critic", bool(p.get("no_critic")))
        return f"Draft ({p.get('provider') or 'default'}): {p['brief'][:40]}", "script.py", args, p.get("id")
    if a == "chat_prompt":
        args = ["prompt", "--channel", p["channel"], "--brief", p["brief"]]
        for k in ("passage", "id", "continue_from", "scenes"):
            opt(args, "--" + k.replace("_", "-"), p.get(k))
        return f"Chat prompt: {p['brief'][:40]}", "chat_draft.py", args, p.get("id")
    if a == "chat_import":
        name = str(p.get("name") or "")
        if not NAME.match(name):
            raise ValueError("bad prompt name")
        os.makedirs(PROMPTS_DIR, exist_ok=True)
        reply = os.path.join(PROMPTS_DIR, f"{name}.reply.json")
        with open(reply, "w", encoding="utf-8") as f:
            f.write(p.get("reply") or "")
        return f"Import chat reply {name}", "chat_draft.py", ["import", name, reply], None
    if a == "engine":
        step, target = p.get("step"), str(p.get("target") or "")
        if step not in ("init", "research", "beats", "write") or not re.match(r"^[a-z0-9_-]+/[a-z0-9_-]+$", target):
            raise ValueError("engine needs step init|research|beats|write and target series/ep")
        args = [step, target]
        for k in ("channel", "idea", "passage", "title", "format", "continue_from", "provider", "playlist"):
            opt(args, "--" + k.replace("_", "-"), p.get(k))
        for k in ("force", "redo_beats", "no_critic"):
            opt(args, "--" + k.replace("_", "-"), bool(p.get(k)))
        return f"Engine {step} {target}", "script.py", args, target.replace("/", "_")
    if a == "ideas":
        args = ["--channel", p["channel"], "--n", str(int(p.get("n") or 20))]
        opt(opt(args, "--type", p.get("type")), "--provider", p.get("provider"))
        return f"Ideas for {p['channel']}", "ideas.py", args, None
    if a == "playlist":
        s = story_arg(p)
        if p.get("playlist"):
            return f"Playlist {s} -> {p['playlist']}", "playlists.py", ["add", s, p["playlist"]], s
        return f"Playlist remove {s}", "playlists.py", ["remove", s], s
    if a == "playlists":
        return "Playlists", "playlists.py", opt(["list"], "--channel", p.get("channel")), None
    if a == "library_search":
        return f"Library: {p.get('q', '')[:30]}", "library.py", ["search", str(p.get("q") or "")], None
    if a == "library_build":
        return "Build library", "library.py", ["build"], None
    if a == "music_list":
        return "Music tracks", "music.py", ["list"], None
    raise ValueError(f"unknown action {a!r}")


# ---------- progress ----------
SCENE_LINE = re.compile(r"^  scene (\d+): ", re.M)
PART_LINE = re.compile(r"^  part (\d+)/(\d+):", re.M)
TRACKED = ("make_episode.py", "voice.py", "assemble.py", "make_images.py", "refs.py", "takes.py", "script.py",
           "chat_draft.py", "ideas.py", "library.py")


def n_scenes(sid):
    try:
        return len(json.load(open(os.path.join(SCENES_DIR, f"{sid}.json"), encoding="utf-8"))["scenes"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def story_of(script, args):
    pos = [a for a in args if not a.startswith("-")]
    if script == "refs.py":
        pos = pos[1:]                      # refs.py make <story>
    if script == "script.py" and pos and pos[0] in ("init", "research", "beats", "write"):
        return pos[1].replace("/", "_") if len(pos) > 1 else None
    return pos[0] if pos and STORY_ID.match(pos[0]) and script in (
        "make_episode.py", "voice.py", "assemble.py", "make_images.py", "refs.py", "takes.py") else None


def step_progress(script, sid, log, started):
    """(fraction 0-1 or None, phase text) for one step; from its output when we have it, else from files."""
    n = n_scenes(sid) if sid else 0
    d = os.path.join(IMAGES_DIR, sid) if sid else None
    if script == "voice.py":
        if log is not None:
            done = len(set(SCENE_LINE.findall(log)))
            if "total narration" in log:
                return 1.0, "narration done - checking"
            if not done and "Loading the speech" in log:
                return 0.0, "loading the speech-recognition model"
        else:                              # outside the panel: new audio files since the start (cached ones don't count)
            done = len([p for p in glob.glob(os.path.join(d, "audio", "scene_*.words.json")) if os.path.getmtime(p) >= started])
        return (done / n if n else None), f"narration: scene {done} of {n}" + ("" if log is not None else " (new only)")
    if script == "assemble.py":
        if log is not None:
            done = len(set(SCENE_LINE.findall(log)))
            final = "encoding the final video" in log
            if " -> " in log:
                return 1.0, "video written"
            parts = PART_LINE.findall(log)
            if final and parts:
                k, m = int(parts[-1][0]), int(parts[-1][1])
                if k < m:
                    return 0.88 + 0.1 * k / m, f"encoding the video: part {k + 1} of {m}"
                return 0.98, "joining the parts and adding the sound"
        else:
            # finished clips have a .key file next to them (the render cache keeps them between runs)
            clips = glob.glob(os.path.join(d, ".work", "scene_*.mp4.key"))
            done = len(clips)
            final = os.path.exists(os.path.join(d, f"{sid}.mp4.part")) or bool(glob.glob(os.path.join(d, ".work", "seg_*")))
        if final:
            return 0.9, "encoding the video in parts (narration, music, captions)"
        if n and done >= n:
            return 0.88, "joining the clips"
        return (0.88 * done / n if n else None), f"moving clips: scene {done} of {n}"
    if script in ("make_images.py", "takes.py"):
        if log is None:
            new = [p for p in glob.glob(os.path.join(d, "scene_*.png")) + glob.glob(os.path.join(d, "takes", "*.png"))
                   if os.path.getmtime(p) >= started]
            return None, f"{len(new)} image(s) saved so far"
        m = re.findall(r"\((\d+) image\(s\)", log)
        total = sum(map(int, m))
        saved = log.count("  saved ")
        if "[" in log and "min]" in log and not total:          # Kaggle: status lines only
            return None, "Kaggle job: " + log.strip().splitlines()[-1].strip()
        return (min(saved / total, 1.0) if total else None), f"images: {saved} of {total or '?'} saved"
    if script == "refs.py":
        m = re.search(r"Portraits to make: (.+?) \((\d+) takes", log or "")
        saved = (log or "").count("  saved ")
        total = len(m.group(1).split(", ")) * int(m.group(2)) if m else 0
        return (saved / total if total else None), f"portraits: {saved} of {total or '?'} saved"
    last = [l for l in (log or "").splitlines() if l.strip()]
    return None, (last[-1].strip()[:120] if last else "working…")


def progress(script, args, log, started):
    sid = story_of(script, args)
    if script != "make_episode.py":
        frac, phase = step_progress(script, sid, log, started)
        return sid, frac, phase
    if log is None:                        # outside the panel: which step is running is found from its child
        return sid, None, "making the episode"
    marks = [(m.start(), int(m.group(1))) for m in re.finditer(r"\[(\d)/3\]", log)]
    if not marks:
        return sid, 0.0, "starting"
    pos, k = marks[-1]
    sub = log[pos:]
    child = {1: "make_images.py", 2: "voice.py", 3: "assemble.py"}[k]
    frac, phase = step_progress(child, sid, sub, started)
    if "Done: images/" in log:
        return sid, 1.0, "done"
    if k == 1 and "all current - skipped" in sub:
        frac = 1.0
    return sid, (k - 1 + (frac or 0)) / 3, f"step {k}/3 - {phase}"


def boot_time():
    for line in open("/proc/stat"):
        if line.startswith("btime"):
            return int(line.split()[1])
    return 0


def outside_processes():
    """Pipeline scripts running in this project that the panel didn't start (e.g. from a terminal)."""
    ours = {j.proc.pid for j in JOBS.values() if j.code is None}
    found = []
    if not os.path.isdir("/proc"):
        return found
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            argv = open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace").split("\0")[:-1]
            if len(argv) < 2 or "python" not in os.path.basename(argv[0]) or argv[1] not in TRACKED:
                continue
            if os.path.realpath(os.readlink(f"/proc/{pid}/cwd")) != os.path.realpath(HERE):
                continue
            fields = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
            ppid = int(fields[1])
            started = boot_time() + int(fields[19]) / os.sysconf("SC_CLK_TCK")    # field 22: start, in ticks after boot
            found.append({"pid": int(pid), "ppid": ppid, "script": argv[1], "args": argv[2:], "started": started})
        except (OSError, ValueError, IndexError):
            continue
    pids = {p["pid"] for p in found}
    # children of our own jobs are already shown through the job; a child of an outside make_episode
    # is shown as that run's current step
    out = []
    for p in found:
        if p["pid"] in ours or p["ppid"] in ours or os.getpgid(p["pid"]) in ours:
            continue
        if p["ppid"] in pids:
            continue
        child = next((c for c in found if c["ppid"] == p["pid"]), None)
        out.append((p, child))
    return out


def activity():
    now, items = time.time(), []
    for j in JOBS.values():
        if j.code is not None and now - (j.ended or now) > 8:
            continue
        sid, frac, phase = progress(os.path.basename(j.argv[1]), j.argv[2:], j.out, j.started)
        if j.code is not None:
            frac, phase = (1.0, "done") if j.code == 0 else (frac, f"failed (exit {j.code})")
        items.append({"source": "panel", "id": j.id, "label": j.label, "story": sid or j.story, "frac": frac,
                      "phase": phase, "started": j.started, "running": j.code is None, "code": j.code})
    for p, child in outside_processes():
        sid, frac, phase = progress(p["script"], p["args"], None, p["started"])
        if child:                                              # make_episode run from a terminal
            step = {"make_images.py": 1, "voice.py": 2, "assemble.py": 3}.get(child["script"])
            _, cf, cphase = progress(child["script"], child["args"], None, child["started"])
            frac = (step - 1 + (cf or 0)) / 3 if step else None
            phase = f"step {step}/3 - {cphase}" if step else cphase
        items.append({"source": "outside", "id": f"pid{p['pid']}", "pid": p["pid"],
                      "label": f"{p['script'][:-3].replace('_', ' ')} {' '.join(p['args'])}".strip(),
                      "story": sid, "frac": frac, "phase": phase, "started": p["started"], "running": True, "code": None})
    for it in items:
        el = now - it["started"]
        it["elapsed"] = el
        counted = re.search(r"\d+ of \d+", it["phase"] or "")      # only a real count gives an honest estimate
        it["eta"] = (el * (1 - it["frac"]) / it["frac"]
                     if counted and it["running"] and it["frac"] and 0.04 < it["frac"] < 1 else None)
    return items


# ---------- reading the project ----------
def media_url(path):
    rel = os.path.relpath(path, HERE).replace(os.sep, "/")
    try:
        v = int(os.path.getmtime(path))
    except OSError:
        v = 0
    return f"/media/{rel}?v={v}"


def story_summary(path):
    try:
        st = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"story": os.path.basename(path)[:-5], "error": str(e)}
    sid = st.get("story") or os.path.basename(path)[:-5]
    d = os.path.join(IMAGES_DIR, sid)
    scenes = st.get("scenes") or []
    rendered = sum(os.path.exists(os.path.join(d, f"scene_{s.get('id', 0):02d}.png")) for s in scenes)
    video = os.path.join(d, f"{sid}.mp4")
    first = os.path.join(d, "scene_01.png")
    return {"story": sid, "title": st.get("title", ""), "channel": st.get("channel"), "status": st.get("status"),
            "scenes": len(scenes), "rendered": rendered, "playlist": st.get("playlist"),
            "engine": any("segments" in s for s in scenes),
            "words": sum(len(str(s.get("narration", "")).split()) for s in scenes),
            "thumb": media_url(first) if os.path.exists(first) else None,
            "video": media_url(video) if os.path.exists(video) else None,
            "mtime": os.path.getmtime(path)}


def style_info(channel):
    """The channel's style presets for the pickers. A preset's full `style` = its look + the channel's own suffix
    (era, people, guards), i.e. whatever follows visual.style_text in the channel's `style`."""
    vis = channel.get("visual") or {}
    base, look = channel.get("style", ""), vis.get("style_text", "")
    suffix = base[len(look):] if look and base.startswith(look) else ""
    presets = []
    for p in vis.get("style_presets") or []:
        sample = os.path.join(HERE, p["sample"]) if p.get("sample") else None
        presets.append({"id": p["id"], "name": p["name"], "note": p.get("note", ""), "look": p["look"],
                        "style": p["look"] + suffix,
                        "sample": media_url(sample) if sample and os.path.exists(sample) else None})
    return {"presets": presets, "default": vis.get("style_default"), "channel_style": base}


def set_channel_style(name, preset_id):
    cpath = os.path.join(CHANNELS_DIR, f"{name}.json")
    ch = json.load(open(cpath, encoding="utf-8"))
    info = style_info(ch)
    p = next((x for x in info["presets"] if x["id"] == preset_id), None)
    if not p:
        raise ValueError(f"no style preset '{preset_id}'")
    if not ch.get("visual", {}).get("style_text") or not ch.get("style", "").startswith(ch["visual"]["style_text"]):
        raise ValueError("the channel's `style` doesn't start with visual.style_text - edit the profile by hand")
    backup = os.path.join(CHANNELS_DIR, "backups", f"{name}.{time.strftime('%Y-%m-%d-%H%M%S')}.before-style-{preset_id}.json")
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    shutil.copy(cpath, backup)
    ch["style"] = p["style"]
    ch["visual"]["style_text"] = p["look"]
    ch["visual"]["style_default"] = preset_id
    write_json(cpath, ch)
    return os.path.relpath(backup, HERE)


def story_detail(sid):
    path = os.path.join(SCENES_DIR, f"{sid}.json")
    raw = open(path, encoding="utf-8").read()
    st = json.loads(raw)
    d = os.path.join(IMAGES_DIR, sid)
    takes = {}
    for p in sorted(glob.glob(os.path.join(d, "takes", "scene_*_s*.png"))):
        m = TAKE.search(p)
        takes.setdefault(int(m.group(1)), []).append({"seed": int(m.group(2)), "url": media_url(p)})
    assets = {}
    for s in st.get("scenes") or []:
        i = s.get("id", 0)
        img, wav = os.path.join(d, f"scene_{i:02d}.png"), os.path.join(d, "audio", f"scene_{i:02d}.wav")
        prev = os.path.join(d, f"preview_{i:02d}.mp4")
        assets[i] = {"image": media_url(img) if os.path.exists(img) else None,
                     "audio": media_url(wav) if os.path.exists(wav) else None,
                     "preview": media_url(prev) if os.path.exists(prev) else None,
                     "takes": takes.get(i, [])}
    problems, warnings = [], []
    try:
        problems = validate_story(st)
        if not problems:
            warnings = image_problems(st, load_channel(st["channel"]))
    except Exception as e:      # a half-edited file must still open
        problems = [f"validation crashed: {e}"]
    try:
        styles = style_info(load_channel(st["channel"]))
    except Exception:
        styles = {"presets": [], "default": None, "channel_style": ""}
    video = os.path.join(d, f"{sid}.mp4")
    desc = os.path.join(d, "description.txt")
    return {"story": st, "mtime": os.path.getmtime(path), "assets": assets, "problems": problems,
            "warnings": warnings, "video": media_url(video) if os.path.exists(video) else None,
            "description": open(desc, encoding="utf-8").read() if os.path.exists(desc) else None,
            "atmos": {"looks": atmos.ATMOS, "sounds": atmos.sound_names()},
            "styles": styles,
            "engine_dir": os.path.relpath(engine_dir(sid), HERE) if engine_dir(sid) else None,
            "jobs": [j.info()["id"] for j in JOBS.values() if j.story == sid and j.code is None]}


def refs_listing(channel):
    base = os.path.join(REFS_DIR, channel)
    approved = [{"name": os.path.basename(p)[:-4], "url": media_url(p),
                 "desc": (json.load(open(p[:-4] + ".json")).get("desc") if os.path.exists(p[:-4] + ".json") else None)}
                for p in sorted(glob.glob(os.path.join(base, "*.png")))]
    takes = {}
    for p in sorted(glob.glob(os.path.join(base, "takes", "*_s*.png"))):
        m = REF_TAKE.match(os.path.basename(p))
        if m:
            takes.setdefault(m.group(1), []).append({"seed": int(m.group(2)), "url": media_url(p),
                                                     "mtime": os.path.getmtime(p)})
    users = {}      # character name -> stories (newest first) that use it, so "Approve" knows a story to pass
    for sp in sorted(glob.glob(os.path.join(SCENES_DIR, "*.json")), key=os.path.getmtime, reverse=True):
        try:
            st = json.load(open(sp, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if st.get("channel") == channel:
            for name in st.get("characters") or {}:
                users.setdefault(name, []).append(st.get("story"))
    return {"approved": approved, "takes": takes, "users": users}


def chat_prompts():
    out = []
    for p in sorted(glob.glob(os.path.join(PROMPTS_DIR, "*.job.json")), key=os.path.getmtime, reverse=True):
        name = os.path.basename(p)[:-9]
        out.append({"name": name, "fix": os.path.exists(os.path.join(PROMPTS_DIR, f"{name}.fix.md")),
                    "saved": os.path.exists(os.path.join(SCENES_DIR, f"{name}.json"))})
    return out


# ---------- deleting (to .trash/, so a wrong click can be undone by moving the files back) ----------
TRASH_DIR = os.path.join(HERE, ".trash")
TRASH_DAYS = 7


def empty_old_trash():
    """Erase trash folders older than TRASH_DAYS (by when they were deleted). Runs at start-up and hourly."""
    cutoff = time.time() - TRASH_DAYS * 86400
    for d in glob.glob(os.path.join(TRASH_DIR, "*")):
        try:
            if os.path.isdir(d) and os.path.getmtime(d) < cutoff:
                shutil.rmtree(d)
                print(f"[trash] erased {os.path.relpath(d, HERE)} (older than {TRASH_DAYS} days)")
        except OSError as e:
            print(f"[trash] could not erase {d}: {e}")
    if os.path.isdir(TRASH_DIR) and not os.listdir(TRASH_DIR):
        os.rmdir(TRASH_DIR)


def trash_janitor():
    while True:
        empty_old_trash()
        time.sleep(3600)
STORIES_DIR = os.path.join(HERE, "stories")


def story_busy(sid):
    """True while a panel job or a terminal run is working on this story."""
    if any(j.story == sid and j.code is None for j in JOBS.values()):
        return True
    return any(story_of(p["script"], p["args"]) == sid for p, _ in outside_processes())


def engine_dir(sid):
    """stories/<series>/<name>/ for an engine story (its id is series_name), or None."""
    for d in glob.glob(os.path.join(STORIES_DIR, "*", "*")):
        series, name = d.split(os.sep)[-2:]
        if os.path.isdir(d) and f"{series}_{name}" == sid:
            return d
    return None


def trash(sid, paths, manifest_scenes=None):
    """Move `paths` (inside the project) to .trash/<time>_<sid>/, keeping their relative paths. With
    manifest_scenes (a set of scene ids, or "all") the matching images/manifest.json entries go too.
    Returns the trash folder (relative) and how many files/folders were moved."""
    base = os.path.join(TRASH_DIR, time.strftime("%Y%m%d-%H%M%S") + f"_{sid}")
    dest, n = base, 1
    while os.path.exists(dest):            # a fresh folder per delete, so nothing ever collides
        n += 1
        dest = f"{base}_{n}"
    moved = 0
    for p in paths:
        if not os.path.lexists(p):
            continue
        rel = os.path.relpath(p, HERE)
        if rel.startswith(".."):
            raise ValueError(f"refusing to delete outside the project: {p}")
        os.makedirs(os.path.dirname(os.path.join(dest, rel)), exist_ok=True)
        os.replace(p, os.path.join(dest, rel))
        moved += 1
    mpath = os.path.join(IMAGES_DIR, "manifest.json")
    if manifest_scenes and os.path.exists(mpath):
        manifest = json.load(open(mpath, encoding="utf-8"))
        entries = manifest.get(sid) or []
        gone = entries if manifest_scenes == "all" else [e for e in entries if e.get("id") in manifest_scenes]
        if gone:
            os.makedirs(dest, exist_ok=True)
            write_json(os.path.join(dest, "manifest_entries.json"), {sid: gone})
            kept = [e for e in entries if e not in gone]
            if kept:
                manifest[sid] = kept
            else:
                manifest.pop(sid, None)
            write_json(mpath, manifest)
    return os.path.relpath(dest, HERE), moved


def delete_story_files(sid, p):
    """What the Delete buttons remove. what = story | video | images | scene | take."""
    what = p.get("what")
    d = os.path.join(IMAGES_DIR, sid)
    if what == "story":
        paths = [os.path.join(SCENES_DIR, f"{sid}.json"), d] + glob.glob(os.path.join(PROMPTS_DIR, f"{sid}.*"))
        if p.get("engine_notes") and engine_dir(sid):
            paths.append(engine_dir(sid))
        return trash(sid, paths, "all")
    if what == "video":
        return trash(sid, [os.path.join(d, f"{sid}.mp4"), os.path.join(d, f"{sid}.mp4.part"), os.path.join(d, ".work")])
    if what == "images":
        paths = glob.glob(os.path.join(d, "scene_*.png")) + [os.path.join(d, x) for x in ("takes", "depth", "masks")]
        return trash(sid, paths, "all")
    if what == "scene":
        i = int(p["scene"])
        paths = [os.path.join(d, f"scene_{i:02d}.png")]
        for sub in ("depth", "masks"):      # made from the image, so they'd be wrong for a new one
            paths += glob.glob(os.path.join(d, sub, f"scene_{i:02d}.*")) + glob.glob(os.path.join(d, sub, f"scene_{i:02d}__*"))
        return trash(sid, paths, {i})
    if what == "take":
        i, seed = int(p["scene"]), int(p["seed"])
        return trash(sid, [os.path.join(d, "takes", f"scene_{i:02d}_s{seed}.png")])
    raise ValueError("what must be story, video, images, scene or take")


def safe_media(rel):
    """Files the UI may show: images/, refs/, music/ only, never outside the project."""
    full = os.path.realpath(os.path.join(HERE, rel))
    for top in ("images", "refs", "music"):
        root = os.path.realpath(os.path.join(HERE, top))
        if full.startswith(root + os.sep):
            return full
    return None


# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text", "application/json")) else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store" if ctype == "application/json" else "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def err(self, code, msg):
        self.send(code, {"error": msg})

    def handle(self):
        # The browser hangs up mid-reply all the time (seeking or leaving a video, reloading): not an error.
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def same_origin(self):
        """Block other web pages from driving this server (no login, so check where requests come from)."""
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).netloc == self.headers.get("Host")

    def send_file(self, path, cache="max-age=86400"):
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        size = os.path.getsize(path)
        rng = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        with open(path, "rb") as f:
            if rng and ctype.startswith(("video", "audio")):      # seeking in <video>/<audio>
                start = int(rng.group(1) or 0)
                end = min(int(rng.group(2) or size - 1), size - 1)
                f.seek(start)
                data = f.read(end - start + 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                data = f.read()
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        path, q = unquote(u.path), parse_qs(u.query)
        try:
            if path in ("/", "/index.html"):
                # the script and styles get a ?v=<mtime> URL, so a browser never runs an old cached copy
                html = open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8").read()
                for name in ("app.js", "style.css"):
                    v = int(os.path.getmtime(os.path.join(WEB_DIR, name)))
                    html = html.replace(f'"/web/{name}"', f'"/web/{name}?v={v}"')
                return self.send(200, html, "text/html")
            if path.startswith("/web/"):
                full = os.path.realpath(os.path.join(WEB_DIR, path[5:]))
                if full.startswith(os.path.realpath(WEB_DIR) + os.sep) and os.path.isfile(full):
                    return self.send_file(full, "no-cache")
                return self.err(404, "not found")
            if path.startswith("/media/"):
                full = safe_media(path[7:])
                if full and os.path.isfile(full):
                    return self.send_file(full)
                return self.err(404, "not found")
            if path == "/api/overview":
                stories = [story_summary(p) for p in sorted(glob.glob(os.path.join(SCENES_DIR, "*.json")))
                           if not p.endswith("dataset-metadata.json")]
                chans = []
                for n in channel_names():
                    try:
                        c = load_channel(n)
                        chans.append({"name": n, "display_name": c.get("display_name", n),
                                      "playlists": [{"id": pl["id"], "title": pl.get("title", pl["id"])}
                                                    for pl in c.get("playlists") or []]})
                    except Exception as e:
                        chans.append({"name": n, "display_name": n, "error": str(e), "playlists": []})
                return self.send(200, {"stories": stories, "channels": chans, "prompts": chat_prompts(),
                                       "backend": os.environ.get("IMAGE_BACKEND", "agnes"),
                                       "provider": os.environ.get("LLM_PROVIDER", "gemini")})
            m = re.match(r"^/api/story/([a-z0-9_-]+)$", path)
            if m:
                if not os.path.exists(os.path.join(SCENES_DIR, f"{m.group(1)}.json")):
                    return self.err(404, "no such story")
                return self.send(200, story_detail(m.group(1)))
            m = re.match(r"^/api/refs/([A-Za-z0-9_-]+)$", path)
            if m:
                return self.send(200, refs_listing(m.group(1)))
            m = re.match(r"^/api/channel/([A-Za-z0-9_-]+)$", path)
            if m and m.group(1) in channel_names():
                p = os.path.join(CHANNELS_DIR, f"{m.group(1)}.json")
                return self.send(200, {"text": open(p, encoding="utf-8").read(), "mtime": os.path.getmtime(p),
                                       "styles": style_info(load_channel(m.group(1)))})
            m = re.match(r"^/api/ideas/([A-Za-z0-9_-]+)$", path)
            if m:
                p = os.path.join(IDEAS_DIR, f"{m.group(1)}.md")
                return self.send(200, {"text": open(p, encoding="utf-8").read() if os.path.exists(p) else ""})
            m = re.match(r"^/api/prompt/([A-Za-z0-9_-]+)$", path)
            if m:
                base = os.path.join(PROMPTS_DIR, m.group(1))
                read = lambda ext: open(base + ext, encoding="utf-8").read() if os.path.exists(base + ext) else None
                return self.send(200, {"prompt": read(".prompt.md"), "fix": read(".fix.md"), "job": read(".job.json")})
            if path == "/api/activity":
                return self.send(200, activity())
            if path == "/api/jobs":
                return self.send(200, [dict(j.info(), out=j.out[-400:]) for j in reversed(list(JOBS.values()))])
            m = re.match(r"^/api/jobs/(\d+)$", path)
            if m and m.group(1) in JOBS:
                return self.send(200, JOBS[m.group(1)].info(int((q.get("since") or ["0"])[0])))
            self.err(404, "not found")
        except Exception as e:
            self.err(500, f"{type(e).__name__}: {e}")

    def do_POST(self):
        if not self.same_origin():
            return self.err(403, "cross-origin request refused")
        path = urlparse(self.path).path
        try:
            p = self.body()
            if path == "/api/run":
                try:
                    label, script, args, story = build_action(p)
                except (KeyError, ValueError) as e:
                    return self.err(400, f"bad request: {e}")
                return self.send(200, start_job(label, script, args, story).info())
            m = re.match(r"^/api/jobs/(\d+)/stop$", path)
            if m and m.group(1) in JOBS:
                job = JOBS[m.group(1)]
                if job.code is None:
                    try:
                        os.killpg(job.proc.pid, signal.SIGTERM)      # the script AND its voice/assemble/ffmpeg children
                    except ProcessLookupError:
                        pass
                return self.send(200, {"ok": True})
            m = re.match(r"^/api/channel/([A-Za-z0-9_-]+)/style$", path)
            if m and m.group(1) in channel_names():
                try:
                    backup = set_channel_style(m.group(1), p["preset"])
                except (KeyError, ValueError) as e:
                    return self.err(400, str(e))
                return self.send(200, {"ok": True, "backup": backup})
            m = re.match(r"^/api/story/([a-z0-9_-]+)/pick$", path)
            if m:
                import pick
                pick.choose(m.group(1), int(p["scene"]), int(p["seed"]))
                return self.send(200, {"ok": True})
            m = re.match(r"^/api/story/([a-z0-9_-]+)/delete$", path)
            if m:
                sid = m.group(1)
                if story_busy(sid):
                    return self.err(409, "a job is running on this story - stop it first")
                try:
                    where, moved = delete_story_files(sid, p)
                except (KeyError, ValueError) as e:
                    return self.err(400, f"bad request: {e}")
                print(f"[delete] {sid} {p.get('what')}: {moved} item(s) -> {where}")
                return self.send(200, {"ok": True, "moved": moved, "trash": where})
            m = re.match(r"^/api/story/([a-z0-9_-]+)/status$", path)
            if m:
                sid = m.group(1)
                spath = os.path.join(SCENES_DIR, f"{sid}.json")
                st = json.load(open(spath, encoding="utf-8"))
                status = p.get("status")
                if status not in ("draft", "approved"):
                    return self.err(400, "status must be draft or approved")
                if status == "approved" and any("segments" in s for s in st["scenes"]):
                    # engine stories: approval only through the automatic checks
                    return self.send(200, {"job": start_job(f"Checks + approve {sid}", "checks.py",
                                                            [sid, "--approve"], sid).info()})
                if status == "approved":
                    probs = validate_story(st)
                    if probs:
                        return self.err(400, "fix these first:\n" + "\n".join(probs))
                st["status"] = status
                write_json(spath, st)
                return self.send(200, {"ok": True})
            self.err(404, "not found")
        except Exception as e:
            self.err(500, f"{type(e).__name__}: {e}")

    def do_PUT(self):
        if not self.same_origin():
            return self.err(403, "cross-origin request refused")
        path = urlparse(self.path).path
        try:
            p = self.body()
            m = re.match(r"^/api/story/([a-z0-9_-]+)$", path)
            if m:
                spath = os.path.join(SCENES_DIR, f"{m.group(1)}.json")
                if os.path.exists(spath) and p.get("mtime") and abs(os.path.getmtime(spath) - p["mtime"]) > 1e-3:
                    return self.err(409, "the file changed on disk since you opened it (a job or another "
                                         "tab wrote it) - reload, then redo your edit")
                st = p["story"]
                if st.get("story") != m.group(1):
                    return self.err(400, "the 'story' id can't be changed here")
                old = json.load(open(spath, encoding="utf-8")) if os.path.exists(spath) else {}
                if old.get("status") != "approved" and st.get("status") == "approved":
                    return self.err(400, "use the Approve button to approve (it runs the checks)")
                write_json(spath, st)
                return self.send(200, {"ok": True, "mtime": os.path.getmtime(spath),
                                       "problems": validate_story(st)})
            m = re.match(r"^/api/channel/([A-Za-z0-9_-]+)$", path)
            if m and m.group(1) in channel_names():
                cpath = os.path.join(CHANNELS_DIR, f"{m.group(1)}.json")
                try:
                    data = json.loads(p["text"])
                except ValueError as e:
                    return self.err(400, f"not valid JSON: {e}")
                if p.get("mtime") and abs(os.path.getmtime(cpath) - p["mtime"]) > 1e-3:
                    return self.err(409, "the profile changed on disk - reload first")
                write_json(cpath, data)
                return self.send(200, {"ok": True, "mtime": os.path.getmtime(cpath)})
            self.err(404, "not found")
        except Exception as e:
            self.err(500, f"{type(e).__name__}: {e}")


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    threading.Thread(target=trash_janitor, daemon=True).start()
    print(f"Pipeline control panel: http://127.0.0.1:{args.port}   (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
