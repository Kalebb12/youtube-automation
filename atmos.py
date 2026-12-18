"""
Atmosphere and sound effects: what a scene FEELS like, on top of the moving picture.

A scene's "atmos" (one name or a list) adds a full-frame look while its clip renders (motion.render_clip calls
Visual.apply on every frame, before the crossfades and captions, so text never warps) and, unless sound
effects are off, a matching background sound under the narration:

    storm       rain streaks + lightning flashes       | wind, rain, waves; thunder after every flash
    rain        rain streaks                           | rain
    lightning   flashes through cracks + flickering    | a muffled storm; thunder after every flash
                lamplight (indoors during a storm)
    underwater  teal water, light patterns, drifting   | deep rumble, bubbles
                specks, rising bubbles, a slow wobble
    heartbeat   the light pulses like a heartbeat,     | heartbeat, low drone
                tight dark vignette (inside something)
    heat        heat shimmer, white-hot glare          | dry hot wind
    godrays     light slowly breaking through          | a soft calm air
    night       cold blue-black grade, dark edges,     | a low night wind
                slow breathing shadows (dread, dusk)
    embers      sparks rising off fires, warm flicker  | fire crackle
    sea         a boat rocking gently on calm water    | water lapping the hull, timber creaks
    memory      flashback: warm faded tone, soft glow, | a soft hush
                dreamy edges, faint film flicker
    candle      one oil lamp in a dark room: warm     | a small flame fluttering, a quiet room
                grade, deep dark corners, the light
                flickering and swaying
    outdoors    (no change to the picture)             | a soft daytime breeze, distant birds

A scene's "sfx" adds one-off sounds: [{"sound": "whale", "word": "swallowed" | "at": 0.5, "volume_db": 0}].
Built-in (generated, no files needed): thunder, boom, whale, splash, bubbles, chariots, crowd, whoosh, arrow,
whizz, quill, trumpets, cheer, sword, tear, door. Every "shake" hit also gets a
boom automatically ("sfx": {"hit_booms": false} turns that off).

Real recordings sound better than generated ones: put royalty-free files in sfx/ and they are used instead -
  sfx/<sound>.wav|mp3|ogg|flac        a one-off (e.g. sfx/thunder.mp3; several: sfx/thunder/*.mp3, one picked per use)
  sfx/bed_<atmos>.wav|mp3|ogg|flac    a background loop for that atmos (e.g. sfx/bed_storm.mp3)
Any other name in sfx/ (sfx/crowd.mp3) becomes a sound you can use in a scene's "sfx" too.

Settings (channel profile "sfx" < story "sfx"):
    on          true/false   sound effects on (the picture effects stay)
    volume_db   level of the background sounds against the narration, e.g. -9 = 9 dB quieter than the voice
    duck_db     how much further the sounds dip while the narration speaks (default 4; 0 = no dip)
    hit_booms   true/false   a boom on every "shake" hit

    python atmos.py list            # the atmospheres and sounds available (built-in + your sfx/ files)
"""
import glob, os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SFX_DIR = os.path.join(HERE, "sfx")
SR = 48000
AUDIO_EXT = (".wav", ".mp3", ".ogg", ".flac", ".m4a")

ATMOS = {
    "storm": "a storm outdoors at sea or on land: rain, lightning, wind",
    "rain": "rain without lightning",
    "lightning": "indoors during a storm: lightning flashes through cracks, flickering lamplight",
    "underwater": "under the sea or a river: teal water, light patterns, bubbles",
    "heartbeat": "inside something dark and alive (a belly, a pit, a tomb): the light pulses like a heartbeat",
    "heat": "scorching sun, desert, fever: heat shimmer and glare",
    "godrays": "light breaking through after darkness or a storm: the light slowly grows",
    "night": "night or dusk outdoors, dread: cold dark grade, slow breathing shadows, low wind",
    "embers": "campfires, torches, a burning city: sparks rising, warm flicker, fire crackle",
    "sea": "in a boat on calm water: the picture rocks gently, water laps the hull, timbers creak",
    "memory": "a flashback to something earlier: warm faded tone, soft glow, dreamy edges, faint flicker",
    "candle": "indoors by one oil lamp at night: warm grade, dark corners, the light flickers and sways",
    "outdoors": "outside by day (a road, a field, a courtyard): no change to the picture, a soft breeze and distant birds",
}
BUILTIN_SOUNDS = {
    "thunder": "a thunder crack and long rumble",
    "boom": "a deep impact boom (every shake hit gets one)",
    "whale": "a low eerie call of a huge sea creature",
    "splash": "something heavy hitting water",
    "bubbles": "a burst of bubbles",
    "chariots": "an army of horses and chariot wheels thundering closer, building to a roar",
    "crowd": "a desperate crowd surging and shouting, many feet stampeding",
    "whoosh": "a soft rising rush of air, for cutting into or out of a flashback",
    "arrow": "an arrow (or a slung stone) whistling past and thudding into wood or earth",
    "whizz": "something small flying fast past the ear, no impact (a stone from a sling, a near miss)",
    "quill": "a reed pen scratching across papyrus, a few strokes",
    "trumpets": "ancient silver trumpets sounding a royal fanfare, several blasts overlapping",
    "cheer": "a joyful crowd: shouting, rhythmic clapping, rising and falling (a coronation, a victory)",
    "sword": "a blade drawn from its sheath with a metallic ring",
    "tear": "heavy cloth ripping (a garment torn in grief or rage)",
    "door": "a heavy wooden door swinging shut with a deep thud and a bolt",
}
DEFAULTS = {"on": True, "volume_db": -9.0, "hit_booms": True, "duck_db": 4.0}
FLASH_KINDS = ("storm", "lightning")


def resolve(story, channel):
    s = dict(DEFAULTS)
    for layer in (channel.get("sfx"), story.get("sfx")):
        if isinstance(layer, dict):
            s.update({k: v for k, v in layer.items() if k in DEFAULTS and v is not None})
    return s


def kinds_of(scene):
    a = scene.get("atmos")
    if not a:
        return []
    return [k for k in ([a] if isinstance(a, str) else a) if k in ATMOS]


def file_sounds():
    """name -> list of files, from sfx/<name>.ext and sfx/<name>/*.ext (beds are bed_<atmos>)."""
    out = {}
    if not os.path.isdir(SFX_DIR):
        return out
    for p in sorted(os.listdir(SFX_DIR)):
        full = os.path.join(SFX_DIR, p)
        name, ext = os.path.splitext(p)
        if os.path.isfile(full) and ext.lower() in AUDIO_EXT:
            out.setdefault(name.lower(), []).append(full)
        elif os.path.isdir(full):
            fs = [f for f in sorted(glob.glob(os.path.join(full, "*"))) if os.path.splitext(f)[1].lower() in AUDIO_EXT]
            if fs:
                out.setdefault(p.lower(), []).extend(fs)
    return out


def sound_names():
    return sorted(set(BUILTIN_SOUNDS) | {k for k in file_sounds() if not k.startswith("bed_")})


def flashes(scene_id, seconds, kinds):
    """Lightning flash times (clip seconds) - the same numbers for the picture and the thunder."""
    if not any(k in FLASH_KINDS for k in kinds):
        return []
    rng = np.random.default_rng(1000 + int(scene_id))
    n = 1 if seconds < 3 else 2
    ts = sorted(rng.uniform(0.15, max(0.3, seconds - 0.6), n))
    return [(float(t), float(rng.uniform(0.7, 1.0))) for t in ts]


# ---------------------------------------------------------------- picture
class Visual:
    """Full-frame atmosphere for one scene's clip. apply(frame_bgr_uint8, clip_time) -> frame.
    Everything runs on 8-bit frames with OpenCV (fast, multithreaded); heavy fields are computed small."""

    def __init__(self, kinds, w, h, scene_seconds, scene_id):
        import cv2
        self.cv2 = cv2
        self.kinds, self.w, self.h, self.sid = list(kinds), w, h, int(scene_id)
        self.flashes = flashes(scene_id, scene_seconds, self.kinds)
        self.seconds = scene_seconds
        rng = np.random.default_rng(scene_id)
        u = w / 1080                                                    # sizes are tuned at 1080 wide
        self.u = u
        if any(k in ("storm", "rain") for k in self.kinds):
            near = self._rain(rng, 260, 70 * u, 160 * u, max(1, round(2 * u)), 0.55)
            far = self._rain(rng, 700, 25 * u, 60 * u, 1, 0.35)
            self.near = np.clip(near * 255, 0, 255).astype(np.uint8)
            self.far = np.clip(far * 255, 0, 255).astype(np.uint8)
        if "underwater" in self.kinds:
            n = 260
            self.sp = (rng.uniform(0, w, n), rng.uniform(0, h, n), rng.uniform(0.2, 1, n), rng.uniform(1, 3, n) * u)
            m = 38
            self.bub = (rng.uniform(0, w, m), rng.uniform(0, h, m), rng.uniform(3, 11, m) * u,
                        rng.uniform(60, 180, m) * u, rng.uniform(0, 6.28, m))
            lo = 4
            ys, xs = np.mgrid[0:h:lo, 0:w:lo].astype(np.float32)
            self.cxs, self.cys = xs / u, ys / u
            self.cfall = np.linspace(1.0, 0.25, ys.shape[0], dtype=np.float32)[:, None]
            teal = np.array([0.75, 0.62, 0.22], np.float32) * 0.6                          # BGR
            self.tealM = 0.55 * np.eye(3, dtype=np.float32) + teal[:, None] * np.full((1, 3), 1 / 3, np.float32)
        if "embers" in self.kinds:
            n = 140
            self.em = (rng.uniform(0, w, n), rng.uniform(0, h, n), rng.uniform(40, 150, n) * u,
                       rng.uniform(2.0, 5.5, n) * u, rng.uniform(0, 6.28, n), rng.uniform(0.5, 1.0, n))
        if "night" in self.kinds:
            nv = self._vignette(1.3)
            self.nvig = cv2.merge([np.clip(nv * 255, 0, 255).astype(np.uint8)] * 3)
            self.nightM = np.diag(np.array([1.02, 0.82, 0.68], np.float32))                    # BGR: cold blue
        if "memory" in self.kinds:
            mv = self._vignette(1.1)
            self.mvig = cv2.merge([np.clip((0.35 + 0.65 * mv) * 255, 0, 255).astype(np.uint8)] * 3)
            grey = np.array([0.114, 0.587, 0.299], np.float32)                                  # BGR luma
            tint = np.array([0.80, 0.98, 1.12], np.float32)                                      # BGR: warm, faded
            self.memM = 0.45 * np.eye(3, dtype=np.float32) + 0.55 * tint[:, None] * grey[None, :]
        if "candle" in self.kinds:
            ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
            grey = np.array([0.114, 0.587, 0.299], np.float32)
            tint = np.array([0.62, 0.90, 1.18], np.float32)                                      # BGR: lamp-warm
            self.candM = 0.55 * np.diag(tint) + 0.45 * tint[:, None] * grey[None, :]
            lo = 4
            self.lxs, self.lys = xs[::lo, ::lo] / w, ys[::lo, ::lo] / h
        if any(k in ("underwater", "heartbeat") for k in self.kinds):
            v = self._vignette(1.6 if "heartbeat" in self.kinds else 0.9)
            self.vig = cv2.merge([np.clip(v * 255, 0, 255).astype(np.uint8)] * 3)
        if any(k in ("underwater", "heat") for k in self.kinds):
            self.X = np.tile(np.arange(w, dtype=np.float32), (h, 1))
            self.Y = np.tile(np.arange(h, dtype=np.float32)[:, None], (1, w))
            self.yv = np.arange(h, dtype=np.float32)
            self.xv = np.arange(w, dtype=np.float32)
            self.heatM = np.diag(np.array([0.97, 1.0, 1.03], np.float32))   # BGR: a touch warmer

    def _rain(self, rng, n, lmin, lmax, thick, alpha):
        cv2, w, h = self.cv2, self.w, self.h
        H = h * 2
        lay = np.zeros((H, w), np.float32)
        for _ in range(n):
            x, y = rng.integers(-int(200 * self.u), w), rng.integers(0, H)
            L = int(rng.uniform(lmin, lmax))
            cv2.line(lay, (int(x), int(y)), (int(x + L * 0.22), int(y + L)), float(rng.uniform(0.4, 1.0)), thick, cv2.LINE_AA)
        lay = cv2.GaussianBlur(lay, (0, 0), 0.8)
        top = np.maximum(lay[:h], lay[h:])                              # one tile of height h, used twice
        return np.concatenate([top, top]) * alpha

    def _vignette(self, k):
        ys, xs = np.mgrid[0:self.h, 0:self.w].astype(np.float32)
        d = np.sqrt(((xs - self.w / 2) / (self.w / 2)) ** 2 + ((ys - self.h / 2) / (self.h / 2)) ** 2)
        return np.clip(1 - k * np.clip(d - 0.45, 0, None) ** 1.5, 0, 1).astype(np.float32)

    def _flash(self, t):
        e = 0.0
        for ft, k in self.flashes:
            d = t - ft
            if 0 <= d < 0.6:
                e = max(e, k * (np.exp(-d * 18) + (0.7 * np.exp(-(d - 0.12) * 12) if d > 0.12 else 0)))
        return float(min(e, 1.3))

    def _bloom(self, img, div, sigma, thresh, k):
        cv2 = self.cv2
        small = cv2.resize(img, (self.w // div, self.h // div), interpolation=cv2.INTER_AREA)
        bl = cv2.subtract(cv2.GaussianBlur(small, (0, 0), sigma), (thresh, thresh, thresh, 0))
        bl = cv2.resize(bl, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
        return cv2.addWeighted(img, 1.0, bl, float(k), 0)

    def apply(self, frame, t):
        cv2, w, h, u = self.cv2, self.w, self.h, self.u
        img = frame
        ks = self.kinds
        if "underwater" in ks:
            dx = (5 * u * np.sin(self.yv * 0.012 / u + t * 2.0))[:, None]
            dy = (3 * u * np.sin(self.xv * 0.010 / u + t * 1.6))[None, :]
            img = cv2.remap(img, self.X + dx, self.Y + dy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            img = cv2.transform(img, self.tealM)
            xs, ys = self.cxs, self.cys
            v = (np.sin(xs * 0.021 + t * 1.3 + np.sin(ys * 0.013 + t * 0.7) * 2.1)
                 + np.sin(ys * 0.017 - t * 1.1 + np.sin(xs * 0.011 - t * 0.9) * 2.3)
                 + np.sin((xs + ys) * 0.012 + t * 0.8))
            c = np.clip(v / 3.0, 0, 1) ** 3 * self.cfall
            caus = cv2.merge([np.clip(c * x, 0, 255).astype(np.uint8) for x in (76, 82, 46)])
            img = cv2.add(img, cv2.resize(caus, (w, h), interpolation=cv2.INTER_LINEAR))
            ov = np.zeros((h, w), np.uint8)
            px, py, pa, pr = self.sp
            for x, y, a, r in zip(px, py, pa, pr):
                cv2.circle(ov, (int((x + 14 * u * t + 20 * u * np.sin(t + y)) % w), int((y - 22 * u * t * a) % h)),
                           max(1, int(r)), int(a * 90), -1, cv2.LINE_AA)
            bx, by, br, bv, bp = self.bub
            for x, y, r, v_, p in zip(bx, by, br, bv, bp):
                yy = int((y - v_ * t) % (h + 40)) - 20                                       # rising, wrapping
                cx = int(x + 6 * u * np.sin(t * 3 + p))
                cv2.circle(ov, (cx, yy), max(1, int(r)), 140, 1, cv2.LINE_AA)
                cv2.circle(ov, (cx - int(r * 0.35), yy - int(r * 0.35)), max(1, int(r * 0.25)), 200, -1, cv2.LINE_AA)
            img = cv2.add(img, cv2.cvtColor(cv2.GaussianBlur(ov, (0, 0), 0.7), cv2.COLOR_GRAY2BGR))
            img = cv2.multiply(img, self.vig, scale=1 / 255)
        if "heat" in ks:
            # a faint haze rising off the ground: strongest at the bottom, nothing in the sky; slow, small
            lo = np.clip((self.yv / h - 0.35) / 0.65, 0, 1) ** 1.5
            dx = (1.1 * u * np.sin(self.yv * 0.06 / u + t * 4.0) * lo)[:, None]
            dy = (0.6 * u * np.sin(self.xv * 0.04 / u + t * 3.2))[None, :] * lo[:, None]
            img = cv2.remap(img, self.X + dx, self.Y + dy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            img = self._bloom(img, 4, 4.5, 170, 0.28 + 0.06 * np.sin(t * 1.5))      # a little glare on the brightest parts
            img = cv2.transform(img, self.heatM)
        if "heartbeat" in ks:
            beat = (t * 1.15) % 1.0                                                          # ~69 bpm lub-dub
            p = np.exp(-(beat / 0.06) ** 2) + 0.6 * np.exp(-((beat - 0.22) / 0.06) ** 2)
            img = cv2.multiply(img, self.vig, scale=(0.78 + 0.32 * p) / 255)
        if "night" in ks:
            img = cv2.transform(img, self.nightM)
            breath = 0.86 + 0.08 * np.sin(t * 2 * np.pi / 4.5)                                  # slow, uneasy
            img = cv2.multiply(img, self.nvig, scale=breath / 255)
        if "embers" in ks:
            flick = 1 + 0.05 * np.sin(t * 17) * np.sin(t * 5.3) + 0.03 * np.sin(t * 31)
            img = cv2.convertScaleAbs(img, alpha=flick)
            ov = np.zeros((h, w), np.uint8)
            ex, ey, ev, er, ep, ea = self.em
            for x, y, v_, r, p, a in zip(ex, ey, ev, er, ep, ea):
                yy = int((y - v_ * t) % (h + 60)) - 30                                         # rising, wrapping
                xx = int(x + 18 * u * np.sin(t * 1.7 + p) + 10 * u * t)
                life = 0.55 + 0.45 * np.sin(t * 6 + p * 3)
                cv2.circle(ov, (xx, yy), max(1, int(r)), int(255 * a * life), -1, cv2.LINE_AA)
            glow = cv2.GaussianBlur(ov, (0, 0), 6 * u)
            core = cv2.GaussianBlur(ov, (0, 0), 0.8)
            sp = cv2.add(core, cv2.multiply(glow, 2.2))
            col = cv2.merge([cv2.multiply(sp, 0.25), cv2.multiply(sp, 0.62), sp])               # BGR: orange
            img = cv2.add(img, col)
        if "sea" in ks:
            # a boat on calm water: a slow roll and bob (a little zoom hides the edges)
            ph = 2 * np.pi * t / 4.6 + self.sid
            ang = 0.9 * np.sin(ph)
            M = cv2.getRotationMatrix2D((w / 2, h * 0.6), ang, 1.035)
            M[1, 2] += 7 * u * np.sin(ph * 1.7 + 1.0)
            img = cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        if "memory" in ks:
            img = cv2.transform(img, self.memM)
            soft = cv2.resize(cv2.GaussianBlur(cv2.resize(img, (w // 4, h // 4), interpolation=cv2.INTER_AREA), (0, 0), 2.5),
                              (w, h), interpolation=cv2.INTER_LINEAR)
            img = cv2.addWeighted(img, 0.72, soft, 0.28, 0)                                    # dreamy softness
            img = self._bloom(img, 6, 6, 120, 0.45)
            img = cv2.multiply(img, self.mvig, scale=(1 + 0.025 * np.sin(t * 19) * np.sin(t * 6.1)) / 255)
        if "candle" in ks:
            # one small flame: the pool of light breathes and sways a little, the corners stay dark
            fl = (0.06 * np.sin(t * 13.0) * np.sin(t * 4.7 + 1) + 0.035 * np.sin(t * 29.0 + self.sid)
                  + 0.025 * np.sin(t * 2.1))
            cx = 0.5 + 0.03 * np.sin(t * 1.3 + self.sid)
            cy = 0.55 + 0.02 * np.sin(t * 1.7)
            d = np.sqrt(((self.lxs - cx) / 0.62) ** 2 + ((self.lys - cy) / 0.55) ** 2)
            pool = np.clip(1.08 + fl - 0.85 * np.clip(d - 0.25, 0, None) ** 1.3, 0.18, 1.2).astype(np.float32)
            pool = cv2.resize(pool, (w, h), interpolation=cv2.INTER_LINEAR)
            img = cv2.transform(img, self.candM)
            img = np.clip(img.astype(np.float32) * pool[:, :, None], 0, 255).astype(np.uint8)
            img = self._bloom(img, 6, 5, 150, 0.35 + 3 * fl)
        if "godrays" in ks:
            img = self._bloom(img, 8, 5, 128, 0.9 * min(1.0, t / max(self.seconds, 0.1)))
        if any(x in ks for x in FLASH_KINDS):
            e = self._flash(t)
            if "lightning" in ks and "storm" not in ks:
                e *= 0.6
                img = cv2.convertScaleAbs(img, alpha=1 + 0.04 * np.sin(t * 23) * np.sin(t * 7.3))   # flicker
            if e > 0:
                img = cv2.convertScaleAbs(img, alpha=1 + 1.4 * e)
                img = cv2.add(img, (e * 0.35 * 255, e * 0.35 * 235, e * 0.35 * 210, 0))   # cold blue-white
        if any(x in ks for x in ("storm", "rain")):
            H = self.near.shape[0] // 2
            o1, o2 = int((-t * 2600 * u) % H), int((-t * 1500 * u) % H)                      # falling
            r = cv2.add(self.near[o1:o1 + h], self.far[o2:o2 + h])
            e = self._flash(t) if "storm" in ks else 0.0
            img = cv2.addWeighted(img, 0.93, cv2.cvtColor(r, cv2.COLOR_GRAY2BGR), 0.75 * (0.55 + 0.8 * e), 5)
        return img


# ---------------------------------------------------------------- sound
def _noise(n, rng):
    return rng.standard_normal(n).astype(np.float32)


def _filt(x, lo=None, hi=None, order=2):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    g = np.ones_like(f)
    if hi:
        g /= np.sqrt(1 + (f / hi) ** (2 * order))
    if lo:
        g /= np.sqrt(1 + (lo / np.maximum(f, 1e-3)) ** (2 * order))
    return np.fft.irfft(X * g, len(x)).astype(np.float32)


def _env(n, a, r):
    e = np.ones(n, np.float32)
    na, nr = min(n, int(a * SR)), min(n, int(r * SR))
    if na:
        e[:na] *= np.linspace(0, 1, na)
    if nr:
        e[-nr:] *= np.linspace(1, 0, nr)
    return e


def _rms(x):
    return float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0


def _norm_rms(x, target):
    r = _rms(x)
    return x * (target / r) if r > 1e-9 else x


def _norm_peak(x, target):
    p = float(np.abs(x).max()) if len(x) else 0.0
    return x * (target / p) if p > 1e-9 else x


def load_audio(path):
    """Any audio file -> mono float32 at SR (via ffmpeg)."""
    import subprocess
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).copy()


def _loop_to(x, n):
    if len(x) >= n:
        return x[:n]
    reps = int(np.ceil(n / len(x)))
    return np.tile(x, reps)[:n]


BED_LEVEL = {"storm": 0.55, "rain": 0.7, "lightning": 0.45, "underwater": 0.8, "heartbeat": 0.9, "heat": 0.35, "godrays": 0.3,
             "night": 0.45, "embers": 0.5, "sea": 0.6, "memory": 0.25,
             "candle": 0.22, "outdoors": 0.3}


def bed(kind, seconds, rng, files):
    """A background loop for an atmos, at a standard loudness (rms 0.1 x its level)."""
    n = max(1, int(seconds * SR))
    if f"bed_{kind}" in files:
        x = _loop_to(load_audio(files[f"bed_{kind}"][int(rng.integers(len(files[f'bed_{kind}'])))]), n)
    else:
        t = np.arange(n) / SR
        if kind in ("storm", "rain", "lightning"):
            rain = _filt(_noise(n, rng), 1500, 9000) * 0.10
            if kind == "rain":
                x = rain
            else:
                # storm: softer, darker rain (bright hiss sat right on top of the voice) and lighter waves
                rain = _filt(_noise(n, rng), 1200, 5500) * 0.06
                wind = _filt(_noise(n, rng), 180, 900) * (0.55 + 0.45 * np.sin(2 * np.pi * 0.13 * t)
                                                          * np.sin(2 * np.pi * 0.05 * t + 1)) * 0.35
                waves = _filt(_noise(n, rng), None, 300, 1) * 1.6 * (0.5 + 0.5 * np.sin(2 * np.pi * 0.21 * t) ** 8)
                x = rain + wind + waves
                if kind == "lightning":                                   # heard through the planks
                    x = _filt(x, None, 700, 2)
        elif kind == "underwater":
            x = _filt(_filt(_noise(n, rng), None, 90, 1), None, 120, 1) * 9 + _bubbles(rng, seconds) * 0.6
        elif kind == "heartbeat":
            x = _heartbeat(seconds) * 0.8 + _filt(_noise(n, rng), None, 70, 1) * 5
        elif kind == "night":
            x = _filt(_noise(n, rng), 90, 500) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.06 * t) * np.sin(2 * np.pi * 0.023 * t + 2))
        elif kind == "embers":
            x = _crackle(rng, seconds) + _filt(_noise(n, rng), None, 160, 1) * 2.5
        elif kind == "sea":
            x = _lapping(rng, seconds) + _creaks(rng, seconds)
        elif kind == "memory":
            # a hush: soft air with a faint high shimmer slowly swelling
            x = _filt(_noise(n, rng), 120, 500) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.05 * t) ** 2) \
                + _filt(_noise(n, rng), 5000, 9000) * 0.12 * (0.5 + 0.5 * np.sin(2 * np.pi * 0.11 * t))
        elif kind == "candle":
            # a still room at night: faint low room tone and a small flame fluttering, a rare tiny crackle
            room = _filt(_noise(n, rng), 40, 180) * 0.8
            flut = _filt(_noise(n, rng), 300, 1400) * (0.35 + 0.65 * np.abs(np.sin(2 * np.pi * 0.9 * t)
                                                                          * np.sin(2 * np.pi * 0.37 * t + 1)))
            x = room + flut * 0.5 + _crackle(rng, seconds) * 0.15
        elif kind == "heat":
            # a low, dry wind in slow gusts (a bright hiss sounded like tape noise under the voice)
            x = _filt(_filt(_noise(n, rng), 60, 350), None, 400) * (0.35 + 0.65 * np.sin(2 * np.pi * 0.07 * t) ** 2)
        elif kind == "outdoors":
            # open air by day: a gentle breeze in slow swells and a few far-off birds
            x = _filt(_noise(n, rng), 120, 700) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.06 * t) ** 2) \
                + _birds(rng, seconds) * 0.5
        else:   # godrays: soft calm air
            x = _filt(_noise(n, rng), 150, 600) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.07 * t) ** 2)
    return _norm_rms(x, 0.1 * BED_LEVEL.get(kind, 0.5))


def _bubbles(rng, seconds):
    n = max(1, int(seconds * SR))
    out = np.zeros(n, np.float32)
    for _ in range(int(seconds * 9)):
        L = int(rng.uniform(0.02, 0.07) * SR)
        t = np.arange(L) / SR
        f0 = rng.uniform(300, 900)
        b = np.sin(2 * np.pi * np.cumsum(f0 * (1 + t * 25)) / SR) * np.exp(-t * 60)
        _place(out, rng.uniform(0, max(0.01, seconds - 0.1)), b.astype(np.float32), rng.uniform(0.05, 0.18))
    return out


def _birds(rng, seconds):
    """Distant birdsong: a few small chirps in loose phrases, high and quiet."""
    n = max(1, int(seconds * SR))
    out = np.zeros(n, np.float32)
    k = rng.uniform(0.3, 2.0)
    while k < seconds - 0.5:
        f0 = rng.uniform(2600, 4200)
        for j in range(int(rng.integers(2, 6))):
            L = int(rng.uniform(0.05, 0.12) * SR)
            t = np.arange(L) / SR
            f = f0 * (1 + rng.uniform(-0.25, 0.35) * t / t[-1])
            chirp = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.sin(np.pi * t / t[-1]) ** 2
            _place(out, k + j * rng.uniform(0.11, 0.2), chirp.astype(np.float32), rng.uniform(0.25, 0.6))
        k += rng.uniform(1.5, 4.5)
    return _filt(out, 1800, 6000)


def _crackle(rng, seconds):
    """Fire: dense tiny pops and the odd loud snap."""
    n = max(1, int(seconds * SR))
    out = np.zeros(n, np.float32)
    for _ in range(int(seconds * 40)):
        L = int(rng.uniform(0.002, 0.012) * SR)
        pop = _filt(rng.standard_normal(L).astype(np.float32), 1500, 9000) * np.exp(-np.arange(L) / SR * 400)
        g = rng.uniform(0.6, 2.5) if rng.random() < 0.08 else rng.uniform(0.05, 0.35)
        _place(out, rng.uniform(0, max(0.01, seconds - 0.02)), pop.astype(np.float32), g)
    return out


def _lapping(rng, seconds):
    """Small waves slapping a wooden hull, under a slow low swell."""
    n = max(1, int(seconds * SR))
    t = np.arange(n) / SR
    out = np.zeros(n, np.float32)
    k = rng.uniform(0, 0.5)
    while k < seconds:
        L = int(rng.uniform(0.25, 0.5) * SR)
        tt = np.arange(L) / SR
        slap = _filt(rng.standard_normal(L).astype(np.float32), 250, rng.uniform(900, 1800)) \
            * (1 - np.exp(-tt * 60)) * np.exp(-tt * rng.uniform(9, 16))
        _place(out, k, slap.astype(np.float32), rng.uniform(0.4, 1.0))
        k += rng.uniform(0.45, 1.1)
    swell = _filt(_noise(n, rng), None, 220, 1) * 1.8 * (0.5 + 0.5 * np.sin(2 * np.pi * t / 4.6) ** 2)
    return out + swell


def _creaks(rng, seconds):
    """An old boat's timbers: now and then a slow, rough, gliding creak."""
    n = max(1, int(seconds * SR))
    out = np.zeros(n, np.float32)
    k = rng.uniform(0.5, 2.0)
    while k < seconds:
        L = int(rng.uniform(0.35, 0.7) * SR)
        tt = np.arange(L) / SR
        f = rng.uniform(140, 260) * (1 + rng.uniform(-0.25, 0.25) * tt / tt[-1]) * (1 + 0.04 * rng.standard_normal(L).cumsum() / np.sqrt(L))
        ph = 2 * np.pi * np.cumsum(f) / SR
        grain = (np.sin(ph * 7) > 0.6).astype(np.float32)                                       # stick-slip roughness
        x = (np.sin(ph) + 0.6 * np.sin(2 * ph) + 0.4 * np.sin(3 * ph)) * (0.5 + 0.5 * grain) * _env(L, 0.08, 0.2)
        _place(out, k, _filt(x.astype(np.float32), 120, 2500), rng.uniform(0.04, 0.09))
        k += rng.uniform(2.5, 5.5)
    return out


def _whoosh(rng, seconds=1.4):
    """Air rushing past, rising in pitch to a soft peak and falling away."""
    n = int(seconds * SR)
    t = np.arange(n) / SR
    e = np.sin(np.pi * np.clip(t / seconds, 0, 1)) ** 2.5
    lo = _filt(_noise(n, rng), 150, 600)
    hi = _filt(_noise(n, rng), 1200, 5000) * 0.6
    mix = np.clip(t / (seconds * 0.6), 0, 1)
    return ((lo * (1 - mix) + hi * mix) * e).astype(np.float32)


def _heartbeat(seconds):
    out = np.zeros(max(1, int(seconds * SR)), np.float32)
    per = 1 / 1.15                                        # in step with the picture's pulse
    L = int(0.25 * SR)
    tt = np.arange(L) / SR
    for k in range(int(seconds / per) + 1):
        for off, g in ((0.0, 1.0), (0.22 * per, 0.6)):
            _place(out, k * per + off, (np.sin(2 * np.pi * 48 * tt) * np.exp(-tt * 22) * g).astype(np.float32), 0.9)
    return out


ONE_SHOT_PEAK = {"thunder": 0.6, "boom": 0.5, "whale": 0.35, "splash": 0.5, "bubbles": 0.3, "chariots": 0.6, "crowd": 0.55, "whoosh": 0.35,
                 "arrow": 0.5, "whizz": 0.4, "quill": 0.3,
                 "trumpets": 0.5, "cheer": 0.5, "sword": 0.45, "tear": 0.45, "door": 0.55}


def one_shot(name, rng, files, strength=1.0):
    """A one-off sound at a standard peak level. None if the name is unknown."""
    if name in files:
        x = load_audio(files[name][int(rng.integers(len(files[name])))])
        return _norm_peak(x, ONE_SHOT_PEAK.get(name, 0.45) * strength)
    if name == "thunder":
        n = int(3.2 * SR)
        t = np.arange(n) / SR
        crack = _filt(_noise(n, rng), 800, 6000) * np.exp(-t * 14) * 0.9
        rumble = _filt(_filt(_noise(n, rng), None, 120, 1), None, 160, 1) * 9
        rumble *= (1 - np.exp(-t * 20)) * np.exp(-t * 1.1) * (1 + 0.5 * np.sin(t * 13) * np.sin(t * 3.1))
        x = crack + rumble
    elif name == "boom":
        n = int(1.6 * SR)
        t = np.arange(n) / SR
        x = np.sin(2 * np.pi * (55 * np.exp(-t * 2.5) + 30) * t) * np.exp(-t * 3.5) * 0.9 \
            + _filt(_noise(n, rng), None, 200, 1) * 3 * np.exp(-t * 6)
    elif name == "whale":
        n = int(3.4 * SR)
        t = np.arange(n) / SR
        f = 95 * np.exp(-t * 0.25) + 6 * np.sin(2 * np.pi * 4.5 * t)
        ph = 2 * np.pi * np.cumsum(f) / SR
        x = (np.sin(ph) + 0.5 * np.sin(2 * ph + 0.3) + 0.25 * np.sin(3 * ph)) * _env(n, 0.8, 1.4)
    elif name == "splash":
        n = int(1.4 * SR)
        t = np.arange(n) / SR
        x = _filt(_noise(n, rng), 300, 7000) * np.exp(-t * 5) * (1 - np.exp(-t * 80)) \
            + _filt(_noise(n, rng), None, 250, 1) * 4 * np.exp(-t * 7)
    elif name == "bubbles":
        x = _bubbles(rng, 1.5)
    elif name == "chariots":
        x = _chariots(rng, 4.5)
    elif name == "crowd":
        x = _crowd(rng, 4.0)
    elif name == "whoosh":
        x = _whoosh(rng)
    elif name == "arrow":
        x = _flyby(rng, 0.55)
        n = int(0.9 * SR)
        t = np.arange(n) / SR
        thud = np.sin(2 * np.pi * (140 * np.exp(-t * 18) + 70) * t) * np.exp(-t * 22) \
            + _filt(_noise(n, rng), 900, 4000) * 0.5 * np.exp(-t * 90)                      # the shaft biting wood
        thud += np.sin(2 * np.pi * 210 * t) * np.exp(-t * 9) * 0.25 * np.sin(2 * np.pi * 24 * t)   # the shaft quivering
        out = np.zeros(len(x) + n, np.float32)
        out[:len(x)] += x
        _place(out, 0.5, thud.astype(np.float32), 1.1)
        x = out
    elif name == "whizz":
        x = _flyby(rng, 0.7)
    elif name == "quill":
        x = _quill(rng, 1.8)
    elif name == "trumpets":
        x = _trumpets(rng, 4.0)
    elif name == "cheer":
        x = _cheer(rng, 4.5)
    elif name == "sword":
        x = _sword(rng)
    elif name == "tear":
        x = _tear(rng, 1.0)
    elif name == "door":
        x = _door(rng)
    else:
        return None
    return _norm_peak(x.astype(np.float32), ONE_SHOT_PEAK.get(name, 0.45) * strength)


def _flyby(rng, seconds):
    """Something small and fast passing the ear: a whistling band of air that rises then drops (Doppler)."""
    n = int(seconds * SR)
    t = np.arange(n) / SR
    u = t / seconds
    e = np.exp(-((u - 0.6) / 0.22) ** 2)
    f = 2600 - 1500 * np.tanh((u - 0.6) * 6)                     # high coming in, low going away
    ph = 2 * np.pi * np.cumsum(f) / SR
    tone = np.sin(ph) * 0.15 * e
    air = np.zeros(n, np.float32)
    for k in range(6):                                           # the air band follows the pitch, a slice at a time
        a, b = k * n // 6, (k + 1) * n // 6
        fc = float(f[(a + b) // 2])
        air[a:b] = _filt(_noise(b - a, rng), fc * 0.5, fc * 1.6)
    return ((air * e + tone) * _env(n, 0.01, 0.05)).astype(np.float32)


def _quill(rng, seconds):
    """A reed pen on papyrus: short scratchy strokes with tiny pauses between letters."""
    n = int(seconds * SR)
    out = np.zeros(n, np.float32)
    k = 0.05
    while k < seconds - 0.1:
        L = int(rng.uniform(0.06, 0.22) * SR)
        tt = np.arange(L) / SR
        grit = (rng.random(L) < 0.25).astype(np.float32) * rng.standard_normal(L).astype(np.float32)
        stroke = _filt(grit + 0.3 * rng.standard_normal(L).astype(np.float32), 2500, 8000) * _env(L, 0.01, 0.03)
        _place(out, k, stroke.astype(np.float32), rng.uniform(0.5, 1.0))
        k += L / SR + rng.uniform(0.03, 0.18)
    return out


def _chariots(rng, seconds):
    """A host of horses and wheels: many galloping hooves (3-beat clusters) and a wheel rumble, swelling closer."""
    n = int(seconds * SR)
    t = np.arange(n) / SR
    swell = np.clip(t / (seconds * 0.8), 0, 1) ** 1.6 * _env(n, 0.05, 0.6)
    out = np.zeros(n, np.float32)
    L = int(0.05 * SR)
    tt = np.arange(L) / SR
    for _ in range(18):                                              # 18 horses, each its own stride
        per = rng.uniform(0.36, 0.46)
        f0 = rng.uniform(70, 140)
        k = rng.uniform(0, per)
        while k < seconds:
            for off in (0.0, 0.07, 0.15):
                hit = (np.sin(2 * np.pi * f0 * tt) * np.exp(-tt * 70)
                       + _filt(rng.standard_normal(L).astype(np.float32), 600, 3000) * 0.25 * np.exp(-tt * 120))
                _place(out, k + off + rng.uniform(-0.01, 0.01), hit.astype(np.float32), rng.uniform(0.3, 0.7))
            k += per
    rumble = _filt(_filt(_noise(n, rng), None, 90, 1), None, 140, 1) * 14 * (1 + 0.3 * np.sin(t * 9))
    rattle = _filt(_noise(n, rng), 1200, 4000) * 0.15 * (0.6 + 0.4 * np.sin(t * 41) ** 2)
    return ((out + rumble + rattle) * swell).astype(np.float32)


def _crowd(rng, seconds):
    """Many voices (vowel-like noise bands, syllable-rate swells) over a low rumble of running feet, surging in."""
    n = int(seconds * SR)
    t = np.arange(n) / SR
    surge = np.clip(t / 0.6, 0, 1) * (0.75 + 0.25 * np.sin(2 * np.pi * 0.4 * t)) * _env(n, 0.02, 1.0)
    voices = np.zeros(n, np.float32)
    for _ in range(30):
        f = rng.uniform(350, 1100)
        band = _filt(_noise(n, rng), f * 0.7, f * 1.5, 2)
        rate = rng.uniform(2.5, 6)
        am = np.clip(np.sin(2 * np.pi * rate * t + rng.uniform(0, 6.28)), 0, None) ** 2
        voices += band * am * rng.uniform(0.4, 1.0)
    feet = _filt(_noise(n, rng), 60, 400) * (0.6 + 0.4 * np.abs(np.sin(2 * np.pi * 3.3 * t))) * 1.5
    return ((voices + feet) * surge).astype(np.float32)


def _brass(f0, seconds, rng):
    """One brassy note: rich harmonics, a bright attack (the 'blat'), a little wobble, the tone opening up as it swells."""
    n = int(seconds * SR)
    t = np.arange(n) / SR
    f = f0 * (1 + 0.004 * np.sin(2 * np.pi * 5.5 * t) - 0.03 * np.exp(-t * 25))     # lip slides up into the pitch
    ph = 2 * np.pi * np.cumsum(f) / SR
    bright = 0.35 + 0.65 * np.clip(t / 0.25, 0, 1)
    x = np.zeros(n, np.float32)
    for h in range(1, 13):
        x += (np.sin(h * ph) * (bright ** (h / 4)) / h ** 0.9).astype(np.float32)
    x += _filt(_noise(n, rng), 1500, 5000) * 0.08 * np.exp(-t * 18)                  # breath at the attack
    return (np.tanh(x * 0.8) * _env(n, 0.03, 0.12)).astype(np.float32)


def _trumpets(rng, seconds):
    """A royal fanfare on long straight trumpets: two short calls then a held note, a few players a little out of step."""
    n = int(seconds * SR)
    out = np.zeros(n, np.float32)
    calls = [(0.0, 0.28, 1.0), (0.38, 0.28, 1.0), (0.78, 0.5, 1.335), (1.4, 2.4, 1.5)]   # da-da-daa-daaaa
    for p in range(4):
        base = 233 * (1 + rng.uniform(-0.006, 0.006)) * (0.5 if p == 3 else 1)          # one player an octave down
        lag = rng.uniform(0, 0.04)
        for st, ln, ratio in calls:
            _place(out, st + lag, _brass(base * ratio, min(ln, seconds - st - lag), rng), rng.uniform(0.5, 0.8))
    hall = _filt(out, None, 3000, 1)                                                    # a stone court: a short echo
    d = int(0.11 * SR)
    out[d:] += hall[:-d] * 0.35
    return out


def _cheer(rng, seconds):
    """A crowd rejoicing: bright voices that rise and fall, and many hands clapping in a loose shared beat."""
    n = int(seconds * SR)
    t = np.arange(n) / SR
    swell = np.clip(t / 0.5, 0, 1) * (0.8 + 0.2 * np.sin(2 * np.pi * 0.5 * t)) * _env(n, 0.02, 1.2)
    voices = np.zeros(n, np.float32)
    for _ in range(36):
        f = rng.uniform(500, 1600)
        band = _filt(_noise(n, rng), f * 0.75, f * 1.4, 2)
        rate = rng.uniform(1.2, 3.5)
        am = 0.4 + 0.6 * np.clip(np.sin(2 * np.pi * rate * t + rng.uniform(0, 6.28)), 0, None)
        voices += band * am * rng.uniform(0.3, 0.9)
    claps = np.zeros(n, np.float32)
    L = int(0.03 * SR)
    beat = 0.42
    for _ in range(40):                                                                 # forty people clapping together
        k = rng.uniform(0, 0.05)
        while k < seconds:
            c = _filt(rng.standard_normal(L).astype(np.float32), 900, 4500) * np.exp(-np.arange(L) / SR * 160)
            _place(claps, k + rng.uniform(-0.025, 0.025), c.astype(np.float32), rng.uniform(0.2, 0.5))
            k += beat
    return ((voices * 0.8 + claps * 2.0) * swell).astype(np.float32)


def _sword(rng):
    """Steel sliding out of a sheath (a rising scrape) then ringing: inharmonic partials decaying slowly."""
    n = int(1.6 * SR)
    t = np.arange(n) / SR
    pull = 0.45
    scrape = np.zeros(n, np.float32)
    m = int(pull * SR)
    for k in range(8):                                                                   # the scrape climbs in pitch
        a, b = k * m // 8, (k + 1) * m // 8
        fc = 2000 + 3500 * k / 8
        scrape[a:b] = _filt(_noise(b - a, rng), fc * 0.6, fc * 1.5)
    scrape[:m] *= np.linspace(0.3, 1, m)
    scrape[m:] = 0
    tr = np.clip(t - pull, 0, None)
    ring = sum(np.sin(2 * np.pi * f * tr) * np.exp(-tr * d) * g
               for f, d, g in ((2350, 3.0, 1.0), (3810, 4.5, 0.6), (5240, 6.0, 0.4), (1460, 2.5, 0.3)))
    ring = ring * (t >= pull)
    return (scrape * 0.5 + ring * 0.6).astype(np.float32)


def _tear(rng, seconds):
    """Woven cloth ripping: a dense run of tiny snaps (the threads) in a mid band, fast then slowing."""
    n = int(seconds * SR)
    out = np.zeros(n, np.float32)
    L = int(0.004 * SR)
    k = 0.02
    while k < seconds * 0.85:
        s = _filt(rng.standard_normal(L * 3).astype(np.float32), 700, 5000) * np.exp(-np.arange(L * 3) / SR * 900)
        _place(out, k, s.astype(np.float32), rng.uniform(0.4, 1.0))
        k += rng.uniform(0.002, 0.006) * (1 + 2.5 * (k / seconds) ** 2)
    body = _filt(_noise(n, rng), 300, 2000) * 0.25 * _env(n, 0.02, seconds * 0.4)
    return (out + body * (np.arange(n) / SR < seconds * 0.85)).astype(np.float32)


def _door(rng):
    """A heavy cedar door: a short hinge groan, a deep thud as it shuts, then a wooden bolt sliding home."""
    n = int(1.8 * SR)
    out = np.zeros(n, np.float32)
    g = int(0.5 * SR)
    tg = np.arange(g) / SR
    groan = np.sin(2 * np.pi * np.cumsum(180 + 60 * np.sin(tg * 9) + 40 * tg) / SR)
    groan = _filt(np.tanh(groan * 3).astype(np.float32), 200, 2500) * _env(g, 0.05, 0.15) * 0.35
    _place(out, 0.0, groan.astype(np.float32))
    L = int(0.9 * SR)
    tt = np.arange(L) / SR
    thud = (np.sin(2 * np.pi * (75 * np.exp(-tt * 6) + 45) * tt) * np.exp(-tt * 7)
            + _filt(_noise(L, rng), 150, 1200) * 0.6 * np.exp(-tt * 40))
    _place(out, 0.5, thud.astype(np.float32), 1.0)
    B = int(0.18 * SR)
    tb = np.arange(B) / SR
    bolt = _filt(_noise(B, rng), 600, 3000) * _env(B, 0.01, 0.03) * 0.4
    bolt[-int(0.04 * SR):] += (np.sin(2 * np.pi * 320 * tb[:int(0.04 * SR)]) * np.exp(-tb[:int(0.04 * SR)] * 80)).astype(np.float32)
    _place(out, 1.15, bolt.astype(np.float32))
    return out


def _place(track, start, sig, gain=1.0):
    i = int(start * SR)
    if i >= len(track) or i + len(sig) <= 0:
        return
    a, b = max(i, 0), min(len(track), i + len(sig))
    track[a:b] += sig[a - i:b - i] * gain


THUNDER_GAP = 9.0


def sfx_track(scenes, timeline, total, settings, word_time=None):
    """The whole video's sound-effects track (mono float32 at SR), at a standard level (beds ~ rms 0.1).
    scenes: the story's scenes; timeline: {scene id: (start, length, shake hit times [clip s])};
    word_time(scene, word) -> seconds into the clip, or None."""
    rng = np.random.default_rng(11)
    files = file_sounds()
    trk = np.zeros(int(total * SR) + SR, np.float32)
    # 1. beds: consecutive scenes with the same atmos share one unbroken bed
    runs = []
    for s in scenes:
        if s["id"] not in timeline:
            continue
        st, ln, _ = timeline[s["id"]]
        for k in kinds_of(s):
            if runs and runs[-1][0] == k and abs(runs[-1][2] - st) < 0.05:
                runs[-1][2] = st + ln
            else:
                runs.append([k, st, st + ln])
            # (a scene with two kinds extends both runs)
    for k, a, b in runs:
        x = bed(k, b - a, rng, files)
        fade = min(0.8, (b - a) / 3)
        _place(trk, a, x * _env(len(x), fade, min(1.2, (b - a) / 3)))
    # 2. thunder after a flash (at most one per scene, none within THUNDER_GAP s of another thunder - a long
    #    storm with thunder on every flash was a roll every ~3 s over the voice), booms on shake hits, the scenes' own sounds
    asked = [timeline[s["id"]][0] + float(e.get("at", 0.0)) for s in scenes if s["id"] in timeline
             for e in s.get("sfx") or [] if str(e.get("sound", "")).lower() == "thunder"]
    last = -1e9
    for s in scenes:
        if s["id"] not in timeline:
            continue
        st, ln, shakes = timeline[s["id"]]
        for ft, k in flashes(s["id"], ln, kinds_of(s))[:1]:
            t = st + ft + rng.uniform(0.05, 0.25)
            if t - last >= THUNDER_GAP and all(abs(t - a) >= THUNDER_GAP for a in asked):
                _place(trk, t, one_shot("thunder", rng, files, k * 0.7))
                last = t
        if settings.get("hit_booms", True):
            for ht, k in shakes:
                _place(trk, st + ht, one_shot("boom", rng, files, min(1.0, k)))
        for e in s.get("sfx") or []:
            at = None
            if e.get("word") and word_time:
                at = word_time(s, e["word"])
            if at is None:
                at = float(e.get("at", 0.0))
            x = one_shot(str(e.get("sound", "")).lower(), rng, files)
            if x is not None:
                _place(trk, st + at, x * 10 ** (float(e.get("volume_db", 0)) / 20))
    return trk[: int(total * SR)]


def _duck_gain(v, vsr, n, duck_db):
    """Per-sample gain (length n at SR) that dips duck_db while the narration speaks and recovers in the pauses."""
    hop = max(1, int(vsr * 0.01))                                        # 10 ms frames
    m = len(v) // hop
    if m == 0 or duck_db <= 0:
        return np.ones(n, np.float32)
    fr = np.sqrt((v[: m * hop].reshape(m, hop) ** 2).mean(axis=1))
    talk = fr > max(1e-4, 0.2 * float(np.percentile(fr, 90)))
    low = 10 ** (-float(duck_db) / 20)
    g, cur = np.empty(m, np.float32), 1.0
    a_att, a_rel = 1 - np.exp(-1 / 4), 1 - np.exp(-1 / 45)                # ~40 ms down, ~450 ms back up
    for i in range(m):
        tgt = low if talk[i] else 1.0
        cur += (tgt - cur) * (a_att if tgt < cur else a_rel)
        g[i] = cur
    t = np.arange(n) / SR
    return np.interp(t, np.arange(m) * hop / vsr, g, right=1.0).astype(np.float32)


def write_mix_ready(track, voice_wav, out_wav, volume_db, duck_db=DEFAULTS["duck_db"]):
    """Scale the effects track so its background beds sit volume_db under the narration's speech level,
    and dip it duck_db more while the narration speaks."""
    import soundfile as sf
    v, vsr = sf.read(voice_wav, dtype="float32", always_2d=True)
    v = v.mean(axis=1)
    speech = v[np.abs(v) > 0.01]
    vr = _rms(speech) if len(speech) else 0.1
    x = track * (vr / 0.1) * 10 ** (float(volume_db) / 20) * _duck_gain(v, vsr, len(track), duck_db)
    peak = float(np.abs(x).max()) if len(x) else 0
    if peak > 0.98:                       # a soft ceiling; ffmpeg's limiter catches the rest
        x = np.tanh(x / 0.98) * 0.98
    sf.write(out_wav, x.astype(np.float32), SR)
    return out_wav


def problems(scene):
    """Schema of a scene's "atmos" and "sfx"."""
    errs, where = [], f"scene {scene.get('id')}"
    a = scene.get("atmos")
    if a is not None:
        names = [a] if isinstance(a, str) else a if isinstance(a, list) else None
        if names is None or not all(isinstance(x, str) and x in ATMOS for x in names):
            errs.append(f"{where}: 'atmos' must be one of {', '.join(ATMOS)} (or a list of them)")
        elif len(names) > 2:
            errs.append(f"{where}: at most 2 atmos")
    fx = scene.get("sfx")
    if fx is not None:
        known = set(sound_names())
        if not isinstance(fx, list):
            errs.append(f"{where}: 'sfx' must be a list of {{\"sound\", \"word\" or \"at\"}}")
        else:
            from common import _norm
            for e in fx:
                if not isinstance(e, dict) or str(e.get("sound", "")).lower() not in known:
                    errs.append(f"{where}: each sfx needs a 'sound' from {', '.join(sorted(known))} (or a file in sfx/)")
                elif e.get("word") and _norm(e["word"]) not in _norm(scene.get("narration", "")).split():
                    errs.append(f"{where}: sfx word '{e['word']}' isn't spoken in the scene")
    return errs


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        print("Atmospheres (scene \"atmos\"):")
        for k, v in ATMOS.items():
            print(f"  {k:<11} {v}")
        files = file_sounds()
        print("\nSounds (scene \"sfx\"):")
        for k in sound_names():
            src = "your file" if k in files else "built-in"
            print(f"  {k:<11} {BUILTIN_SOUNDS.get(k, '')}  [{src}]")
        beds = [k[4:] for k in files if k.startswith("bed_")]
        print(f"\nYour background loops: {', '.join(beds) if beds else 'none (all generated)'} - sfx/bed_<atmos>.mp3")
    else:
        print(__doc__)
