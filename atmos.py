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

A scene's "sfx" adds one-off sounds: [{"sound": "whale", "word": "swallowed" | "at": 0.5, "volume_db": 0}].
Built-in (generated, no files needed): thunder, boom, whale, splash, bubbles. Every "shake" hit also gets a
boom automatically ("sfx": {"hit_booms": false} turns that off).

Real recordings sound better than generated ones: put royalty-free files in sfx/ and they are used instead -
  sfx/<sound>.wav|mp3|ogg|flac        a one-off (e.g. sfx/thunder.mp3; several: sfx/thunder/*.mp3, one picked per use)
  sfx/bed_<atmos>.wav|mp3|ogg|flac    a background loop for that atmos (e.g. sfx/bed_storm.mp3)
Any other name in sfx/ (sfx/crowd.mp3) becomes a sound you can use in a scene's "sfx" too.

Settings (channel profile "sfx" < story "sfx"):
    on          true/false   sound effects on (the picture effects stay)
    volume_db   level of the background sounds against the narration, e.g. -9 = 9 dB quieter than the voice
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
}
BUILTIN_SOUNDS = {
    "thunder": "a thunder crack and long rumble",
    "boom": "a deep impact boom (every shake hit gets one)",
    "whale": "a low eerie call of a huge sea creature",
    "splash": "something heavy hitting water",
    "bubbles": "a burst of bubbles",
}
DEFAULTS = {"on": True, "volume_db": -9.0, "hit_booms": True}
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
        if any(k in ("underwater", "heartbeat") for k in self.kinds):
            v = self._vignette(1.6 if "heartbeat" in self.kinds else 0.9)
            self.vig = cv2.merge([np.clip(v * 255, 0, 255).astype(np.uint8)] * 3)
        if any(k in ("underwater", "heat") for k in self.kinds):
            self.X = np.tile(np.arange(w, dtype=np.float32), (h, 1))
            self.Y = np.tile(np.arange(h, dtype=np.float32)[:, None], (1, w))
            self.yv = np.arange(h, dtype=np.float32)
            self.xv = np.arange(w, dtype=np.float32)
            self.heatM = np.diag(np.array([0.92, 1.0, 1.08], np.float32))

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
            dx = (3.5 * u * np.sin(self.yv * 0.045 / u + t * 9.0) * (self.yv / h))[:, None]
            dy = (2.0 * u * np.sin(self.xv * 0.03 / u + t * 7.0))[None, :]
            img = cv2.remap(img, self.X + dx, self.Y + dy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            img = self._bloom(img, 4, 4.5, 140, 3 * (0.22 + 0.08 * np.sin(t * 2.2)))
            img = cv2.transform(img, self.heatM)
        if "heartbeat" in ks:
            beat = (t * 1.15) % 1.0                                                          # ~69 bpm lub-dub
            p = np.exp(-(beat / 0.06) ** 2) + 0.6 * np.exp(-((beat - 0.22) / 0.06) ** 2)
            img = cv2.multiply(img, self.vig, scale=(0.78 + 0.32 * p) / 255)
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


BED_LEVEL = {"storm": 1.0, "rain": 0.7, "lightning": 0.6, "underwater": 0.8, "heartbeat": 0.9, "heat": 0.55, "godrays": 0.3}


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
                wind = _filt(_noise(n, rng), 180, 900) * (0.55 + 0.45 * np.sin(2 * np.pi * 0.13 * t)
                                                          * np.sin(2 * np.pi * 0.05 * t + 1)) * 0.35
                waves = _filt(_noise(n, rng), None, 300, 1) * 2.2 * (0.5 + 0.5 * np.sin(2 * np.pi * 0.21 * t) ** 8)
                x = rain + wind + waves
                if kind == "lightning":                                   # heard through the planks
                    x = _filt(x, None, 700, 2)
        elif kind == "underwater":
            x = _filt(_filt(_noise(n, rng), None, 90, 1), None, 120, 1) * 9 + _bubbles(rng, seconds) * 0.6
        elif kind == "heartbeat":
            x = _heartbeat(seconds) * 0.8 + _filt(_noise(n, rng), None, 70, 1) * 5
        elif kind == "heat":
            x = _filt(_noise(n, rng), 400, 2500) * (0.4 + 0.6 * np.sin(2 * np.pi * 0.09 * t) ** 2)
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


def _heartbeat(seconds):
    out = np.zeros(max(1, int(seconds * SR)), np.float32)
    per = 1 / 1.15                                        # in step with the picture's pulse
    L = int(0.25 * SR)
    tt = np.arange(L) / SR
    for k in range(int(seconds / per) + 1):
        for off, g in ((0.0, 1.0), (0.22 * per, 0.6)):
            _place(out, k * per + off, (np.sin(2 * np.pi * 48 * tt) * np.exp(-tt * 22) * g).astype(np.float32), 0.9)
    return out


ONE_SHOT_PEAK = {"thunder": 0.6, "boom": 0.5, "whale": 0.35, "splash": 0.5, "bubbles": 0.3}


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
    else:
        return None
    return _norm_peak(x.astype(np.float32), ONE_SHOT_PEAK.get(name, 0.45) * strength)


def _place(track, start, sig, gain=1.0):
    i = int(start * SR)
    if i >= len(track) or i + len(sig) <= 0:
        return
    a, b = max(i, 0), min(len(track), i + len(sig))
    track[a:b] += sig[a - i:b - i] * gain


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
    # 2. thunder after every flash, booms on shake hits, the scenes' own sounds
    for s in scenes:
        if s["id"] not in timeline:
            continue
        st, ln, shakes = timeline[s["id"]]
        for ft, k in flashes(s["id"], ln, kinds_of(s)):
            _place(trk, st + ft + rng.uniform(0.05, 0.25), one_shot("thunder", rng, files, k))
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


def write_mix_ready(track, voice_wav, out_wav, volume_db):
    """Scale the effects track so its background beds sit volume_db under the narration's speech level."""
    import soundfile as sf
    v, vsr = sf.read(voice_wav, dtype="float32", always_2d=True)
    v = v.mean(axis=1)
    speech = v[np.abs(v) > 0.01]
    vr = _rms(speech) if len(speech) else 0.1
    x = track * (vr / 0.1) * 10 ** (float(volume_db) / 20)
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
