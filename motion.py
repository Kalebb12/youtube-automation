"""
Runs ON YOUR LAPTOP (CPU). Turns a still image into a slow, moving shot for assemble.py:

  - depth parallax ("2.5D"): a small depth model (Depth Anything V2 Small, Apache 2.0, ONNX on CPU)
    estimates what is near and far; as the camera drifts, near things move more than the
    background, so the still reads as a real camera move;
  - an eased camera move per scene (zoom in / zoom out / pan left / pan right), never the
    same move twice in a row;
  - ambient effects (a scene's "effects", written by the drafter with the image prompt): the target
    ("campfire", "palm trees", "sky") is found in the picture by text segmentation (CLIPSeg, Apache 2.0,
    ONNX on CPU) and only that region moves - fire flickers, trees sway, banners ripple, water shimmers,
    clouds drift, smoke drifts, light pulses, snakes slither. Small, slow, procedural; never on people;
  - frames are written straight into ffmpeg (no temp images).

Depth maps and effect masks are cached next to the images (images/<story>/depth/, masks/).
The depth model (~100 MB) and the segmenter (~140 MB) download once into models/.

    python motion.py masks <story> [--scenes 3 5]   # overlays of each effect's mask -> images/<story>/masks/
    python motion.py preview <story> <scene>        # one scene's moving clip, with its atmos, narration and sound
                                                    # effects -> images/<story>/preview_XX.mp4 (seconds, not minutes)

Settings (channel profile "motion" < story "motion"; a scene may set "move"):
    parallax      true/false  depth parallax on (false = flat Ken Burns)
    strength      parallax amount, 1.0 = default (0 = none, 2 = strong)
    zoom          how far zoom moves travel, e.g. 0.08 = 8%
    transition    crossfade style between scenes (ffmpeg xfade): fade, dissolve, fadeblack, smoothleft, ...
    transition_s  crossfade length in seconds
    fade_in       fade from black at the start (s)
    fade_out      fade to black at the end (s)
    effects       true/false  scene effects on
    dust          0 = off, 1 = faint floating dust over the whole video (0.5 fainter, 2 stronger)
"""
import json, os, re, subprocess, sys, urllib.request
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DEPTH_MODEL = os.path.join(HERE, "models", "depth_anything_v2_small.onnx")
DEPTH_URL = "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx"
SEG_MODEL = os.path.join(HERE, "models", "clipseg_rd64_quantized.onnx")
SEG_VOCAB = os.path.join(HERE, "models", "clipseg_vocab.json")
SEG_URL = "https://huggingface.co/Xenova/clipseg-rd64-refined/resolve/main/"   # ONNX of CIDAS/clipseg-rd64-refined
SEG_SIZE = 352
SEG_FOUND = 0.3        # peak probability below this = target not in the picture (effect skipped)
DEFAULTS = {"parallax": True, "strength": 1.0, "zoom": 0.08, "transition": "fade",
            "transition_s": 0.7, "fade_in": 0.6, "fade_out": 1.2, "effects": True, "dust": 0}
KEYS = tuple(DEFAULTS)
MOVES = ("zoom_in", "pan_right", "zoom_out", "pan_left")      # default cycle
MARGIN = 0.14          # extra canvas around the frame so moves/parallax never show an edge
PARALLAX = 0.022       # parallax shift at strength 1.0, as a fraction of frame width
# Encoder for working clips (deleted after the build): ultrafast CRF 10 is twice as fast as veryfast CRF 16 and
# closer to the source (SSIM 0.996 vs 0.992); the price is bigger temp files (~10 GB for a 20-minute video).
INTERMEDIATE = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv420p"]


def resolve(story, channel):
    s = dict(DEFAULTS)
    for layer in (channel.get("motion"), story.get("motion")):
        if layer:
            s.update({k: v for k, v in layer.items() if k in KEYS and v is not None})
    return s


def move_for(scene, index):
    """The scene's explicit "move", else the default cycle (never repeats back to back)."""
    m = scene.get("move")
    return m if m in MOVES else MOVES[index % len(MOVES)]


# ---------- Depth ----------
_session = None
def _depth_session():
    global _session
    if _session is None:
        if not os.path.exists(DEPTH_MODEL):
            os.makedirs(os.path.dirname(DEPTH_MODEL), exist_ok=True)
            print("Downloading depth model (one time, ~100 MB)...", flush=True)
            urllib.request.urlretrieve(DEPTH_URL, DEPTH_MODEL + ".part")
            os.replace(DEPTH_MODEL + ".part", DEPTH_MODEL)
        import onnxruntime as ort
        _session = ort.InferenceSession(DEPTH_MODEL, providers=["CPUExecutionProvider"])
    return _session


def depth_map(img_path, cache_path):
    """Relative depth in [0, 1], 1 = nearest, same size as the image. Cached as .npy."""
    import cv2
    stamp = f"{os.path.getsize(img_path)}-{int(os.path.getmtime(img_path))}"
    if os.path.exists(cache_path) and os.path.exists(cache_path + ".key") \
            and open(cache_path + ".key").read() == stamp:
        return np.load(cache_path)
    img = cv2.cvtColor(cv2.imread(img_path), cv2.COLOR_BGR2RGB)
    h, w = img.shape[:2]
    # model input: sides multiple of 14, long side ~770, ImageNet normalisation
    scale = 770 / max(h, w)
    ih, iw = max(14, round(h * scale / 14) * 14), max(14, round(w * scale / 14) * 14)
    x = cv2.resize(img, (iw, ih), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255.0
    x = (x - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
    x = x.transpose(2, 0, 1)[None]
    sess = _depth_session()
    out = sess.run(None, {sess.get_inputs()[0].name: x})[0].squeeze().astype(np.float32)
    out = cv2.resize(out, (w, h), interpolation=cv2.INTER_CUBIC)
    lo, hi = np.percentile(out, 2), np.percentile(out, 98)
    d = np.clip((out - lo) / max(hi - lo, 1e-6), 0, 1)           # larger = nearer (inverse depth)
    d = cv2.GaussianBlur(d, (0, 0), sigmaX=max(w, h) / 120)        # soft edges -> no tearing
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    np.save(cache_path, d.astype(np.float32))
    open(cache_path + ".key", "w").write(stamp)
    return d


# ---------- Effect masks (text segmentation) ----------
def _fetch(url, path, what):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    print(f"Downloading {what} (one time)...", flush=True)
    urllib.request.urlretrieve(url, path + ".part")
    os.replace(path + ".part", path)


_seg = None
def _seg_session():
    global _seg
    if _seg is None:
        if not os.path.exists(SEG_MODEL):
            _fetch(SEG_URL + "onnx/model_quantized.onnx", SEG_MODEL, "segmentation model, ~140 MB")
        if not os.path.exists(SEG_VOCAB):
            _fetch(SEG_URL + "vocab.json", SEG_VOCAB, "segmentation vocab, ~1 MB")
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.log_severity_level = 3              # a one-target batch triggers a harmless shape warning
        _seg = (ort.InferenceSession(SEG_MODEL, opts, providers=["CPUExecutionProvider"]),
                json.load(open(SEG_VOCAB, encoding="utf-8")))
    return _seg


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40]


def seg_probs(img_path, targets, cache_dir, scene_id):
    """{target: 352x352 probability map} for each text target. Cached per image + target."""
    import cv2, clip_tokens
    stamp = f"{os.path.getsize(img_path)}-{int(os.path.getmtime(img_path))}"
    out, todo = {}, []
    for t in targets:
        path = os.path.join(cache_dir, f"scene_{scene_id:02d}__{_slug(t)}.npy")
        if os.path.exists(path) and os.path.exists(path + ".key") and open(path + ".key").read() == stamp:
            out[t] = np.load(path)
        else:
            todo.append((t, path))
    if todo:
        sess, vocab = _seg_session()
        img = cv2.cvtColor(cv2.imread(img_path), cv2.COLOR_BGR2RGB)
        x = cv2.resize(img, (SEG_SIZE, SEG_SIZE), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255.0
        x = (x - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
        x = x.transpose(2, 0, 1)[None]
        toks = [clip_tokens.ids(t, vocab)[:77] for t, _ in todo]
        n = max(map(len, toks))
        ids = np.array([t + [vocab["<|endoftext|>"]] * (n - len(t)) for t in toks], np.int64)
        mask = np.array([[1] * len(t) + [0] * (n - len(t)) for t in toks], np.int64)
        logits = sess.run(None, {"input_ids": ids, "pixel_values": np.repeat(x, len(todo), 0),
                                 "attention_mask": mask})[0].reshape(len(todo), SEG_SIZE, SEG_SIZE)
        os.makedirs(cache_dir, exist_ok=True)
        for (t, path), lg in zip(todo, logits):
            p = (1 / (1 + np.exp(-lg))).astype(np.float32)
            np.save(path, p)
            open(path + ".key", "w").write(stamp)
            out[t] = p
    return out


def effect_masks(img_path, effects, cache_dir, scene_id):
    """[(type, mask, strength)] with soft masks in [0, 1] at the image's size. Targets the segmenter
    can't find are skipped with a note (better no effect than one on the wrong thing)."""
    import cv2
    effects = [e for e in effects or [] if e.get("type") in EFFECT_FNS and float(e.get("strength", 1)) > 0]
    if not effects:
        return []
    probs = seg_probs(img_path, list(dict.fromkeys(e["target"] for e in effects)), cache_dir, scene_id)
    h, w = cv2.imread(img_path).shape[:2]
    out = []
    for e in effects:
        p = probs[e["target"]]
        peak = float(p.max())
        if peak < SEG_FOUND:
            print(f"    scene {scene_id:02d}: effect {e['type']} skipped - \"{e['target']}\" not found "
                  f"in the picture (peak {peak:.2f})", flush=True)
            continue
        # relative to the peak, so small things (a lamp flame) still get a full-strength core
        m = np.clip((p - 0.5 * peak) / (0.35 * peak), 0, 1)        # only where the segmenter is sure
        m = cv2.resize(m, (w, h), interpolation=cv2.INTER_LINEAR)
        m = cv2.GaussianBlur(m, (0, 0), sigmaX=max(w, h) / 600)    # a narrow soft edge: no seams, little spill
        if e["type"] == "sway":
            m = m * _rooted(m)
        out.append((e["type"], m.astype(np.float32), float(e.get("strength", 1.0))))
    return out


def _rooted(m):
    """0 at the bottom of the mask in each column rising to 1 at its top, so plants bend from the
    root instead of sliding (a little motion stays low down: grass tips)."""
    import cv2
    below = np.cumsum(m[::-1], axis=0)[::-1]                  # mask at and below each row
    r = below / np.maximum(below[:1], 1e-3)                   # / column total: 1 at the top, 0 at the bottom
    r = cv2.GaussianBlur(r.astype(np.float32), (0, 0), sigmaX=m.shape[1] / 60)
    return 0.2 + 0.8 * np.clip(r * 1.15, 0, 1)


# ---------- Effects (procedural, per frame) ----------
# Each takes (m, X, Y, t, u, k): m = mask sampled at the frame's pixels (low res), X/Y = those pixels'
# positions in the source image (so patterns stay on the object while the camera moves), t = seconds,
# u = one pixel of motion at strength 1 (frame width / 1000), k = strength. Returns (dx, dy, gain):
# a displacement in source pixels and a brightness multiplier (None = unchanged).
TAU = 2 * np.pi


def _sway(m, X, Y, t, u, k):
    ph = X / (90 * u)
    dx = 3.5 * u * k * m * (np.sin(TAU * 0.28 * t + ph) + 0.35 * np.sin(TAU * 0.61 * t + 1.7 * ph + Y / (60 * u)))
    return dx, None, None


def _wave(m, X, Y, t, u, k):
    ph = X / (40 * u) + Y / (70 * u)
    dx = 1.8 * u * k * m * np.sin(TAU * 0.8 * t - ph)
    dy = 2.8 * u * k * m * np.sin(TAU * 0.8 * t - 1.3 * ph + 0.6)
    return dx, dy, None


def _water(m, X, Y, t, u, k):
    dx = 1.3 * u * k * m * np.sin(Y / (6 * u) - TAU * 0.5 * t + np.sin(X / (50 * u)))
    gain = 1 + 0.04 * k * m * np.sin(X / (25 * u) + Y / (8 * u) - TAU * 0.7 * t)
    return dx, None, gain


def _fire(m, X, Y, t, u, k):
    # heat shimmer scrolling upward + an irregular flicker of brightness
    dx = 1.2 * u * k * m * np.sin(Y / (9 * u) + TAU * 2.1 * t + np.sin(X / (20 * u)))
    dy = 1.5 * u * k * m * np.sin(Y / (14 * u) + TAU * 1.4 * t)
    fl = 0.5 * np.sin(TAU * 1.7 * t) + 0.3 * np.sin(TAU * 3.3 * t + 1) + 0.2 * np.sin(TAU * 5.9 * t + 2)
    local = 0.5 + 0.5 * np.sin(X / (30 * u) - TAU * 1.1 * t)
    gain = 1 + 0.09 * k * m * (0.6 * fl + 0.4 * local)
    return dx, dy, gain


def _smoke(m, X, Y, t, u, k):
    dx = 4.5 * u * k * m * np.sin(Y / (120 * u) + TAU * 0.12 * t)
    dy = 3 * u * k * m * np.sin(X / (110 * u) + TAU * 0.09 * t + 1.3)
    return dx, dy, None


def _drift(m, X, Y, t, u, k):
    # steady sideways drift, centred on the clip's middle; slight internal billow
    dx = m * (-2 * u * k * t + 1.5 * u * k * np.sin(Y / (60 * u) + TAU * 0.07 * t))
    return dx, None, None


def _glow(m, X, Y, t, u, k):
    return None, None, 1 + 0.07 * k * m * (0.5 + 0.5 * np.sin(TAU * t / 3.5 - np.pi / 2))


def _slither(m, X, Y, t, u, k):
    # a slow wave travelling along a snake's body: a long wavelength, so the coils seem to ripple and
    # tighten instead of the whole animal wobbling
    ph = (X + 0.6 * Y) / (55 * u)
    dx = 2.4 * u * k * m * np.sin(ph - TAU * 0.4 * t)
    dy = 1.8 * u * k * m * np.sin(1.3 * ph - TAU * 0.4 * t + 0.8)
    return dx, dy, None


EFFECT_FNS = {"slither": _slither, "sway": _sway, "wave": _wave, "water": _water, "fire": _fire, "smoke": _smoke,
              "drift": _drift, "glow": _glow}


# ---------- Hits and dust (screen-space accents, not tied to the picture) ----------
# A scene's "hits": [{"type": "shake" | "flare", "word": "drove" | "at": 0.4, "strength": 1.0,
#                     "x": 0.5, "y": 0.3 (flare centre, fractions of the frame)}]
# - shake: a sharp camera jolt that dies away in ~0.4 s (an impact, a door slamming);
# - flare: a warm burst of light that blooms in ~0.1 s and fades over ~0.7 s (a reveal, a horn blast).
# Use them on the few beats that are real hits; on every scene they stop meaning anything.
# The "dust" motion setting floats faint motes of dust over the whole video, in screen space, timed on the
# video's own clock so the motes carry on unbroken through crossfades.
SHAKE_PX = 26          # peak jolt at strength 1.0, output px at 1080 wide
SHAKE_DECAY = 0.12     # seconds for the jolt to fall to 1/e
FLARE_RISE, FLARE_FALL = 0.08, 0.55


def _shake(t, hits, unit):
    """(dx, dy, zoom kick) of the camera at clip time t."""
    dx = dy = kick = 0.0
    for h in hits:
        if h["type"] != "shake" or t < h["t"]:
            continue
        u = t - h["t"]
        env = float(np.exp(-u / SHAKE_DECAY)) * h["k"]
        if env < 0.01:
            continue
        a = SHAKE_PX * unit * env
        dx += a * (np.sin(u * 83.0) + 0.5 * np.sin(u * 131.0 + 1.3))
        dy += a * (np.cos(u * 71.0 + 0.7) + 0.5 * np.sin(u * 113.0))
        kick += 0.025 * env
    return float(dx), float(dy), float(kick)


def _flare_layer(w, h):
    """A warm radial glow plus a horizontal streak, centred, at 2x the frame so it can be moved."""
    ys, xs = np.mgrid[-h:h, -w:w].astype(np.float32)
    r = np.sqrt(xs ** 2 + ys ** 2) / w
    glow = np.exp(-(r / 0.35) ** 2) * 0.9 + np.exp(-(r / 0.08) ** 2) * 0.8
    streak = np.exp(-(ys / (h * 0.006)) ** 2) * np.exp(-(np.abs(xs) / (w * 0.7)) ** 1.5) * 0.6
    a = np.clip(glow + streak, 0, 1.6)
    warm = np.array([0.55, 0.85, 1.0], np.float32)        # BGR: amber-white
    return a[..., None] * warm


def _flare(frame, t, hits, layer):
    h, w = frame.shape[:2]
    out = None
    for hit in hits:
        if hit["type"] != "flare" or t < hit["t"] - FLARE_RISE:
            continue
        u = t - hit["t"]
        env = (1 + u / FLARE_RISE) if u < 0 else float(np.exp(-u / FLARE_FALL))
        env *= hit["k"]
        if env < 0.01:
            continue
        cx, cy = int(w * hit.get("x", 0.5)), int(h * hit.get("y", 0.35))
        crop = layer[h - cy:2 * h - cy, w - cx:2 * w - cx]
        out = frame.astype(np.float32) if out is None else out
        out += crop * (255 * env)
        out *= 1 + 0.12 * env                                     # the whole frame lifts with the burst
    return frame if out is None else np.clip(out, 0, 255).astype(np.uint8)


class Dust:
    """Faint floating motes, positions a function of the video's absolute time (seamless across clips)."""
    N = 64

    def __init__(self, w, h, strength=1.0):
        rng = np.random.default_rng(7)
        self.w, self.h, self.k = w, h, float(strength)
        self.x0 = rng.uniform(0, 1, self.N)
        self.y0 = rng.uniform(0, 1, self.N)
        self.vx = rng.uniform(-0.006, 0.010, self.N)         # frames-widths per second: slow drift
        self.vy = rng.uniform(-0.012, -0.002, self.N)         # gently rising
        self.ph = rng.uniform(0, 6.28, self.N)
        self.size = np.where(rng.uniform(0, 1, self.N) < 0.15, rng.uniform(7, 13, self.N),
                             rng.uniform(2.0, 4.2, self.N)) * w / 1080
        self.alpha = np.where(self.size > 6 * w / 1080, rng.uniform(0.08, 0.16, self.N),
                              rng.uniform(0.30, 0.60, self.N))
        self.sprites = {}

    def _sprite(self, r):
        key = round(r * 2) / 2
        if key not in self.sprites:
            n = int(key * 3) + 2
            ys, xs = np.mgrid[-n:n + 1, -n:n + 1].astype(np.float32)
            self.sprites[key] = np.exp(-(xs ** 2 + ys ** 2) / (2 * (key * 0.6) ** 2))
        return self.sprites[key]

    def apply(self, frame, t):
        out = frame.copy()          # only the small patches under motes are converted to float and back
        h, w = self.h, self.w
        col = np.array([200, 225, 245], np.float32)           # BGR: warm pale dust catching light
        for i in range(self.N):
            x = ((self.x0[i] + self.vx[i] * t + 0.01 * np.sin(t * 0.7 + self.ph[i])) % 1.0) * w
            y = ((self.y0[i] + self.vy[i] * t) % 1.0) * h
            tw = 0.75 + 0.25 * np.sin(t * 1.9 + self.ph[i] * 3)    # a slow twinkle
            s = self._sprite(self.size[i])
            n = s.shape[0] // 2
            xi, yi = int(x), int(y)
            x0, x1, y0, y1 = max(0, xi - n), min(w, xi + n + 1), max(0, yi - n), min(h, yi + n + 1)
            if x0 >= x1 or y0 >= y1:
                continue
            a = s[y0 - yi + n:y1 - yi + n, x0 - xi + n:x1 - xi + n] * (self.alpha[i] * tw * self.k)
            region = out[y0:y1, x0:x1].astype(np.float32)
            region += (col - region) * a[..., None]
            out[y0:y1, x0:x1] = np.clip(region, 0, 255).astype(np.uint8)
        return out


# ---------- Rendering ----------
def _ease(t):
    return t * t * (3 - 2 * t)          # smoothstep: starts and ends gently


def render_clip(img_path, depth, out_path, w, h, seconds, fps, move, settings, effects=(), hits=(), t0=0.0, dust=None,
                atmos=None):
    """Write a silent clip of `seconds` with an eased camera move + depth parallax, plus any
    `effects` from effect_masks() moving inside their masks, `hits` ({"type", "t", "k"}: shakes and
    flares at clip time t), `atmos` (an atmos.Visual: rain, lightning, underwater... over the whole frame)
    and `dust` (a Dust, drawn at video time t0 + clip time)."""
    import cv2
    src = cv2.imread(img_path)
    # cover the output frame plus a margin, keeping aspect
    cw, ch = int(w * (1 + MARGIN)), int(h * (1 + MARGIN))
    s = max(cw / src.shape[1], ch / src.shape[0])
    base = cv2.resize(src, (round(src.shape[1] * s), round(src.shape[0] * s)), interpolation=cv2.INTER_CUBIC)
    bh, bw = base.shape[:2]
    if depth is None or not settings["parallax"]:
        dep = np.full((bh, bw), 0.5, np.float32)
    else:
        dep = cv2.resize(depth, (bw, bh), interpolation=cv2.INTER_LINEAR)
    dep = (dep - float(dep.mean())).astype(np.float32)   # centred: background moves one way, foreground the other
    fx = [(EFFECT_FNS[t], cv2.resize(m, (bw, bh), interpolation=cv2.INTER_LINEAR), k)
          for t, m, k in effects] if settings.get("effects", True) else []
    LO = 4                                          # effect fields are smooth: compute at 1/4 size
    unit = w / 1000                                 # base px ~ output px (zoom stays near 1)

    zoom = float(settings["zoom"])
    par = PARALLAX * float(settings["strength"]) * w
    pan = (bw - w / 1.04) / 2 * 0.85                # how far a pan can travel inside the margin
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    xs -= w / 2
    ys -= h / 2

    flare_layer = _flare_layer(w, h) if any(x["type"] == "flare" for x in hits) else None
    frames = max(1, round(seconds * fps))
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
         "-r", str(fps), "-i", "-", "-an", *INTERMEDIATE, out_path], stdin=subprocess.PIPE)
    try:
        for f in range(frames):
            p = _ease(f / max(1, frames - 1))
            if move == "zoom_in":
                z, cx, drift = 1.0 + zoom * p, 0.0, (p - 0.5) * 2
            elif move == "zoom_out":
                z, cx, drift = 1.0 + zoom * (1 - p), 0.0, (0.5 - p) * 2
            elif move == "pan_right":
                z, cx, drift = 1.04, pan * (p - 0.5) * 2, (p - 0.5) * 2
            else:  # pan_left
                z, cx, drift = 1.04, pan * (0.5 - p) * 2, (0.5 - p) * 2
            sx, sy, kick = _shake(f / fps, hits, unit) if hits else (0.0, 0.0, 0.0)
            z += kick
            # where each output pixel comes from in the base image: xs / z + ox, ys / z + oy before parallax.
            # That map is affine, so the depth under it is one warpAffine; the maps are then built with
            # multi-threaded addWeighted. Same result as the numpy form (to float rounding), about twice as fast.
            ox, oy = bw / 2 + cx + sx, bh / 2 + sy
            M = np.float32([[1 / z, 0, ox - (w / 2) / z], [0, 1 / z, oy - (h / 2) / z]])
            # parallax: shift by local depth (sampled at the pre-parallax position), opposite to the camera
            d = cv2.warpAffine(dep, M, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REFLECT)
            shift = par * drift
            mx = cv2.addWeighted(xs, 1 / z, d, -shift, ox)
            my = cv2.addWeighted(ys, 1 / z, d, -shift * 0.25 * (1 if move.startswith("zoom") else 0), oy)
            gain, inside = None, None
            if fx:
                inside = np.zeros((h, w), np.float32)      # where any target is, in this frame
                for _, msk, _ in fx:
                    np.maximum(inside, cv2.remap(msk, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT),
                               out=inside)
                plain = cv2.remap(base, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
                lx, ly = mx[::LO, ::LO], my[::LO, ::LO]
                ddx, ddy, gain = np.zeros_like(lx), np.zeros_like(lx), None
                tt = f / fps - seconds / 2
                for fn, msk, k in fx:
                    m = cv2.remap(msk, lx, ly, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
                    a, b, g = fn(m, lx, ly, tt, unit, k)
                    if a is not None:
                        ddx += a
                    if b is not None:
                        ddy += b
                    if g is not None:
                        gain = g if gain is None else gain * g
                mx = mx + cv2.resize(ddx, (w, h), interpolation=cv2.INTER_LINEAR)
                my = my + cv2.resize(ddy, (w, h), interpolation=cv2.INTER_LINEAR)
            frame = cv2.remap(base, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            if gain is not None:
                g = cv2.resize(gain.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
                frame = cv2.multiply(frame, cv2.merge([g, g, g]), dtype=cv2.CV_8U)    # rounds and clips to 0..255
            if inside is not None:
                # outside the targets the picture is exactly the plain frame: nothing around them moves
                # (blendLinear: the same mix as numpy's frame*a + plain*(1-a), ten times faster)
                frame = cv2.blendLinear(frame, plain, inside, 1 - inside)
            if flare_layer is not None:
                frame = _flare(frame, f / fps, hits, flare_layer)
            if atmos is not None:
                frame = atmos.apply(frame, f / fps)
            if dust is not None:
                frame = dust.apply(frame, t0 + f / fps)
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
    except BrokenPipeError:
        pass
    if proc.wait() != 0:
        sys.exit(f"ffmpeg failed while writing {out_path}")


# ---------- CLI: check masks / preview one scene ----------
def _story_and_settings(sid):
    from common import IMAGES_DIR, load_channel
    story = json.load(open(os.path.join(HERE, "scenes", f"{sid}.json")))
    channel = load_channel(story["channel"])
    return story, channel, os.path.join(IMAGES_DIR, sid), resolve(story, channel)


def main(argv=None):
    import argparse, cv2
    ap = argparse.ArgumentParser(description="Effect masks and single-scene previews.")
    ap.add_argument("cmd", choices=("masks", "preview"))
    ap.add_argument("story")
    ap.add_argument("scene", nargs="?", type=int, help="preview: the scene id")
    ap.add_argument("--scenes", nargs="*", type=int, help="masks: only these scene ids")
    ap.add_argument("--seconds", type=float, help="preview length (default: the scene's real length, else 6)")
    a = ap.parse_args(argv)
    a.seconds_given, a.seconds = a.seconds, a.seconds or 6.0
    story, channel, d, mov = _story_and_settings(a.story)
    mdir = os.path.join(d, "masks")
    if a.cmd == "masks":
        n = 0
        for s in story["scenes"]:
            if (a.scenes and s["id"] not in a.scenes) or not s.get("effects"):
                continue
            img = os.path.join(d, f"scene_{s['id']:02d}.png")
            if not os.path.exists(img):
                print(f"  scene {s['id']:02d}: no image yet")
                continue
            base = cv2.imread(img)
            for t, m, _ in effect_masks(img, s["effects"], mdir, s["id"]):
                ov = base.astype(np.float32)
                ov[..., 2] = np.clip(ov[..., 2] + m * 170, 0, 255)
                ov[..., :2] *= (1 - 0.35 * m)[..., None]
                out = os.path.join(mdir, f"check_{s['id']:02d}_{t}.jpg")
                cv2.imwrite(out, ov.astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 85])
                print(f"  scene {s['id']:02d}: {t:<6} {s['effects'][[e['type'] for e in s['effects']].index(t)]['target']!r}"
                      f"  covers {100 * (m > 0.5).mean():4.1f}%  -> {os.path.relpath(out, HERE)}")
                n += 1
        print(f"{n} mask(s). Red = what moves. Wrong area? Change the target word, or drop the effect.")
        return
    if a.scene is None:
        sys.exit("preview needs a scene id")
    s = next((x for x in story["scenes"] if x["id"] == a.scene), None)
    if not s:
        sys.exit(f"no scene {a.scene} in {a.story}")
    import atmos as atm
    from assemble import SIZES, load_timings, scene_hits, _bare
    from common import duration, scene_pads_each, story_setting
    w, h = SIZES[story_setting(story, channel, "format", "short")]
    img = os.path.join(d, f"scene_{s['id']:02d}.png")
    if not os.path.exists(img):
        sys.exit(f"scene {s['id']} has no image yet")
    wav = os.path.join(d, "audio", f"scene_{s['id']:02d}.wav")
    lead, tail = scene_pads_each(story, channel)[s["id"]]
    # the scene's real length when it has narration (so hits, flashes and sounds land where they will)
    seconds = lead + duration(wav) + tail if os.path.exists(wav) and a.seconds_given is None else a.seconds
    depth = depth_map(img, os.path.join(d, "depth", f"scene_{s['id']:02d}.npy")) if mov["parallax"] else None
    fx = effect_masks(img, s.get("effects"), mdir, s["id"]) if mov["effects"] else []
    timings = load_timings(d, s)
    hits = scene_hits(s, timings, lead) if mov["effects"] else []
    kinds = atm.kinds_of(s) if mov["effects"] else []
    look = atm.Visual(kinds, w, h, seconds, s["id"]) if kinds else None
    out = os.path.join(d, f"preview_{s['id']:02d}.mp4")
    silent = out + ".silent.mp4"
    render_clip(img, depth, silent, w, h, seconds, 30, move_for(s, s["id"] - 1), mov, fx, hits=hits, atmos=look)
    # sound: the narration (if any) + the scene's sound effects
    import soundfile as sf
    n = int(seconds * atm.SR)
    voice = np.zeros(n, np.float32)
    if os.path.exists(wav):
        v = atm.load_audio(wav)
        i = int(lead * atm.SR)
        voice[i:i + len(v)] = v[:max(0, n - i)]
    tmp_v, tmp_f = out + ".voice.wav", out + ".sfx.wav"
    sf.write(tmp_v, voice, atm.SR)
    sset = atm.resolve(story, channel)
    shakes = [(x["t"], x["k"]) for x in hits if x["type"] == "shake"]

    def word_time(sc, word):
        hit = next((x for x in timings or [] if _bare(x["w"]) == _bare(word)), None)
        return lead + float(hit["s"]) if hit else None
    track = atm.sfx_track([s], {s["id"]: (0.0, seconds, shakes)}, seconds, sset, word_time) if sset["on"] \
        else np.zeros(n, np.float32)
    atm.write_mix_ready(track, tmp_v, tmp_f, sset["volume_db"], sset.get("duck_db", 4.0))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", silent, "-i", tmp_v, "-i", tmp_f, "-filter_complex",
                    "[1:a][2:a]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", out], check=True)
    for f in (silent, tmp_v, tmp_f):
        os.remove(f)
    print(f"Wrote {os.path.relpath(out, HERE)}  ({seconds:.1f}s; "
          f"{', '.join([t for t, _, _ in fx] + kinds) or 'no effects'}"
          f"{'; sounds: ' + ', '.join(e.get('sound', '?') for e in s.get('sfx') or []) if s.get('sfx') else ''})")


if __name__ == "__main__":
    main()
