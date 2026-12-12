"""
Runs ON YOUR LAPTOP. Draws the channel's end card: a short clip that assemble.py adds after the last scene
of every video in that format (the profile's "end_card": {"short": "endcards/<channel>_short.mp4"}).

    python endcard.py --channel mychannel                # -> endcards/mychannel_short.mp4 (+ a preview frame .png)
    python endcard.py --channel mychannel --format short --seconds 3.2 --tagline "New stories every week"

Wording: the big line is the profile's "display_name"; the small line is "end_card": {"tagline": "..."} in the
profile (or --title / --tagline here). Generated files in endcards/ are not committed: run this after cloning.

What it shows: the channel name over drifting embers, a Subscribe button that pops in, is pressed and turns
into "Subscribed" with a check, and a bell that rings. Sound: a soft click on the press and a bell chime, no
voice. Colours and font come from the profile's "captions" block ("font": a family name, e.g. "URW Bookman" or
"Georgia"), so it matches the subtitles. A font that isn't installed falls back to a system serif, then to
Pillow's built-in font: nothing has to be installed for the card to draw.
A story can skip the card with "end_card": false. The clip is encoded exactly like assemble.py's parts, so
it is joined without re-encoding the video.
"""
import argparse, functools, math, os, shutil, subprocess, wave

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from common import HERE, load_channel
from assemble import FINAL_VIDEO, FPS, SIZES

DEFAULT_FONT = "URW Bookman"
# where to look for font files when fontconfig (fc-match) isn't there: Linux, macOS, Windows
FONT_DIRS = ["/usr/share/fonts", "/usr/local/share/fonts", "~/.local/share/fonts", "~/.fonts", "/Library/Fonts",
             "~/Library/Fonts", "/System/Library/Fonts", "/System/Library/Fonts/Supplemental",
             os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")]
# per role: styles to try in order (fontconfig style names, also matched against file names)
STYLES = {"bold": ["Demi", "Bold", "Semibold"], "italic": ["Light Italic", "Italic", "Oblique"]}
# system serifs to fall back on, by file name
FALLBACKS = {"bold": ["DejaVuSerif-Bold", "NotoSerif-Bold", "Georgia Bold", "georgiab", "Times New Roman Bold",
                      "timesbd", "LiberationSerif-Bold"],
             "italic": ["DejaVuSerif-Italic", "NotoSerif-Italic", "Georgia Italic", "georgiai",
                        "Times New Roman Italic", "timesi", "LiberationSerif-Italic"]}
SR = 48000


def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def ease_out(x):
    x = clamp(x)
    return 1 - (1 - x) ** 3


def pop(x):
    """0 -> 1 with a small overshoot (a springy pop)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    c = 1.70158 * 1.3
    x -= 1
    return 1 + (c + 1) * x ** 3 + c * x ** 2


def _squash(x):
    return x.lower().replace(" ", "").replace("-", "").replace("_", "")


@functools.lru_cache(maxsize=None)
def _font_files():
    out = []
    for d in FONT_DIRS:
        for root, _, files in os.walk(os.path.expanduser(d)):
            out += [os.path.join(root, f) for f in files if f.lower().endswith((".ttf", ".otf", ".ttc"))]
    return out


def _fc(query):
    """(file, family, style) fontconfig picks for a query, or None (no fontconfig)."""
    if not shutil.which("fc-match"):
        return None
    r = subprocess.run(["fc-match", "-f", "%{file}\t%{family}\t%{style}", query], capture_output=True, text=True)
    parts = r.stdout.split("\t")
    return parts if r.returncode == 0 and len(parts) == 3 and os.path.exists(parts[0]) else None


@functools.lru_cache(maxsize=None)
def find_font(family, role):
    """A font file for the family in a role ('bold': title + button, 'italic': tagline); falls back to a system
    serif. None = nothing found (Pillow's built-in font is used)."""
    styles, fam = STYLES[role], _squash(family)
    for st in styles:                                   # 1. fontconfig, the family itself in a matching style
        hit = _fc(f"{family}:style={st}")
        if hit and _squash(hit[1].split(",")[0]) == fam and any(_squash(x) in _squash(hit[2]) for x in styles):
            return hit[0]
    files = [f for f in _font_files() if _squash(os.path.basename(f)).startswith(fam)]
    for st in styles:                                   # 2. font folders, by file name
        m = sorted((f for f in files if _squash(st) in _squash(os.path.basename(f))), key=len)
        if m:
            return m[0]
    for name in FALLBACKS[role]:                        # 3. a system serif
        m = sorted((f for f in _font_files() if _squash(os.path.basename(f)).startswith(_squash(name))), key=len)
        if m:
            return m[0]
    hit = _fc(f"serif:{role}")                          # 4. whatever fontconfig substitutes
    return hit[0] if hit else None


@functools.lru_cache(maxsize=None)
def font(path, size):
    if path:
        return ImageFont.truetype(path, size)
    try:
        return ImageFont.load_default(size)             # Pillow >= 10.1 scales its built-in font
    except TypeError:
        return ImageFont.load_default()


class Card:
    def __init__(self, w, h, seconds, colors, title, tagline, family=DEFAULT_FONT):
        self.w, self.h, self.seconds = w, h, seconds
        self.text = hex_rgb(colors.get("text", "#F5EBD3"))
        self.accent = hex_rgb(colors.get("accent", "#E8663A"))
        self.outline = hex_rgb(colors.get("outline", "#24120A"))
        self.box = hex_rgb(colors.get("box", "#4A1712"))
        self.title, self.tagline = title, tagline
        s = w / 1080
        self.s = s
        self.bold, self.italic = find_font(family, "bold"), find_font(family, "italic")
        self.f_title = font(self.bold, int(112 * s))
        self.f_tag = font(self.italic, int(46 * s))
        self.f_btn = font(self.bold, int(54 * s))
        self.bg = self._background()
        rng = np.random.default_rng(7)
        n = 70
        self.embers = [(rng.uniform(0, w), rng.uniform(0, h), rng.uniform(1.5, 4.5) * s, rng.uniform(40, 120) * s,
                        rng.uniform(0, 6.28), rng.uniform(0.4, 1.0)) for _ in range(n)]
        # times (s)
        self.t_title, self.t_btn, self.t_press, self.t_bell = 0.15, 0.55, 1.45, 1.85

    def _background(self):
        w, h = self.w, self.h
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        d = np.sqrt(((x - w / 2) / (w * 0.75)) ** 2 + ((y - h * 0.46) / (h * 0.55)) ** 2)
        k = np.clip(d, 0, 1)[..., None]
        centre = np.array(mix(self.box, self.outline, 0.35), np.float32)
        edge = np.array((8, 4, 3), np.float32)
        img = centre * (1 - k) + edge * k
        img += np.random.default_rng(1).uniform(-1.5, 1.5, img.shape)   # dither: no banding in the gradient
        return Image.fromarray(img.clip(0, 255).astype(np.uint8))

    def _embers(self, t):
        layer = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        for x0, y0, r, speed, ph, a in self.embers:
            y = (y0 - speed * t) % self.h
            x = x0 + math.sin(t * 1.3 + ph) * 14 * self.s
            fl = 0.55 + 0.45 * math.sin(t * 5 + ph * 3)
            al = int(170 * a * fl)
            d.ellipse((x - r, y - r, x + r, y + r), fill=self.accent + (al,))
        return layer.filter(ImageFilter.GaussianBlur(1.2 * self.s))

    def _centered(self, d, text, f, cy, fill):
        b = d.textbbox((0, 0), text, font=f)
        d.text(((self.w - (b[2] - b[0])) / 2 - b[0], cy - (b[3] - b[1]) / 2 - b[1]), text, font=f, fill=fill)

    def _bell(self, size, angle, col):
        """A bell icon drawn on its own small layer, rotated about its top."""
        S = int(size * 2)
        im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        cx, top = S / 2, S * 0.22
        bw, bh = size * 0.62, size * 0.62
        d.ellipse((cx - size * 0.07, top - size * 0.1, cx + size * 0.07, top + size * 0.04), fill=col)
        body = [(cx - bw * 0.32, top + bh * 0.05), (cx + bw * 0.32, top + bh * 0.05),
                (cx + bw * 0.42, top + bh * 0.75), (cx + bw * 0.62, top + bh * 0.92),
                (cx - bw * 0.62, top + bh * 0.92), (cx - bw * 0.42, top + bh * 0.75)]
        d.polygon(body, fill=col)
        d.ellipse((cx - bw * 0.33, top - bh * 0.12, cx + bw * 0.33, top + bh * 0.3), fill=col)
        d.rectangle((cx - bw * 0.66, top + bh * 0.9, cx + bw * 0.66, top + bh * 1.0), fill=col)
        d.ellipse((cx - size * 0.1, top + bh * 0.98, cx + size * 0.1, top + bh * 1.2), fill=col)
        return im.rotate(angle, resample=Image.BICUBIC, center=(cx, top))

    def frame(self, t):
        s = self.s
        img = self.bg.copy().convert("RGBA")
        img.alpha_composite(self._embers(t))
        ui = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        d = ImageDraw.Draw(ui)
        cy = self.h * 0.40

        # title + ornament + tagline, rising in
        a = ease_out((t - self.t_title) / 0.6)
        lift = (1 - a) * 40 * s
        col = self.text + (int(255 * a),)
        self._centered(d, self.title, self.f_title, cy - 70 * s + lift, col)
        lw = 260 * s * a
        ly = cy + 40 * s + lift
        acc = self.accent + (int(255 * a),)
        d.line((self.w / 2 - 30 * s - lw, ly, self.w / 2 - 30 * s, ly), fill=acc, width=max(2, int(3 * s)))
        d.line((self.w / 2 + 30 * s, ly, self.w / 2 + 30 * s + lw, ly), fill=acc, width=max(2, int(3 * s)))
        r = 13 * s
        d.polygon([(self.w / 2, ly - r), (self.w / 2 + r, ly), (self.w / 2, ly + r), (self.w / 2 - r, ly)], fill=acc)
        self._centered(d, self.tagline, self.f_tag, cy + 110 * s + lift, self.text + (int(215 * a),))

        # subscribe button: pops in, pressed, turns into "Subscribed"
        bx, by = self.w / 2 - 92 * s, cy + 330 * s     # button + gap + bell, centred as one group
        sc = pop((t - self.t_btn) / 0.45)
        tp = t - self.t_press
        if 0 <= tp < 0.18:
            sc *= 1 - 0.08 * math.sin(math.pi * tp / 0.18)
        done = ease_out(tp / 0.25) if tp > 0 else 0.0
        if sc > 0.01:
            bw, bh = 560 * s * sc, 128 * s * sc
            fill = mix(self.accent, self.box, done)
            d.rounded_rectangle((bx - bw / 2, by - bh / 2, bx + bw / 2, by + bh / 2), radius=bh / 2,
                                fill=fill + (255,), outline=mix(self.accent, self.text, done) + (255,),
                                width=max(2, int(4 * s * sc)))
            label = "SUBSCRIBED" if done > 0.5 else "SUBSCRIBE"
            f = font(self.bold, max(8, int(54 * s * sc * (0.86 if done > 0.5 else 1))))
            b = d.textbbox((0, 0), label, font=f)
            tw = b[2] - b[0]
            chk = 46 * s * sc if done > 0.5 else 0
            x0 = bx - (tw + chk) / 2
            d.text((x0 - b[0], by - (b[3] - b[1]) / 2 - b[1]), label, font=f, fill=self.text + (255,))
            if chk:
                k = ease_out((tp - 0.12) / 0.25)
                p0 = (x0 + tw + 14 * s, by + 2 * s)
                p1 = (p0[0] + 11 * s * sc, by + 13 * s * sc)
                p2 = (p1[0] + 22 * s * sc, by - 16 * s * sc)
                wdt = max(2, int(6 * s))
                if k > 0:
                    m = min(1, k * 2)
                    d.line((p0, (p0[0] + (p1[0] - p0[0]) * m, p0[1] + (p1[1] - p0[1]) * m)), fill=self.text, width=wdt)
                if k > 0.5:
                    m = (k - 0.5) * 2
                    d.line((p1, (p1[0] + (p2[0] - p1[0]) * m, p1[1] + (p2[1] - p1[1]) * m)), fill=self.text, width=wdt)
            # ripple from the press
            if 0 <= tp < 0.6:
                rr = (280 + 90 * ease_out(tp / 0.6)) * s
                al = int(150 * (1 - tp / 0.6))
                d.ellipse((bx - rr, by - rr * 0.23, bx + rr, by + rr * 0.23), outline=self.text + (al,),
                          width=max(2, int(4 * s)))

        # bell: pops in with the button, rings after the press
        bs = pop((t - self.t_btn - 0.12) / 0.45)
        if bs > 0.01:
            cx, cyb, R = bx + 280 * s + 120 * s, by, 64 * s * bs
            d.ellipse((cx - R, cyb - R, cx + R, cyb + R), fill=self.box + (255,), outline=self.text + (255,),
                      width=max(2, int(4 * s * bs)))
            tb = t - self.t_bell
            ang = 26 * math.exp(-tb * 3.2) * math.sin(tb * 26) if tb > 0 else 0
            bell = self._bell(int(R * 1.15), ang, self.text + (255,))
            ui.alpha_composite(bell, (int(cx - bell.width / 2), int(cyb - bell.height * 0.43)))
            if 0 < tb < 0.7:
                al = int(220 * (1 - tb / 0.7))
                for side in (-1, 1):
                    for i, rad in enumerate((R * 1.25, R * 1.5)):
                        box = (cx - rad, cyb - rad, cx + rad, cyb + rad)
                        start = (-40 if side > 0 else 180 - 20) + 0
                        d.arc(box, start, start + 60 - 0, fill=self.text + (max(0, al - 70 * i),),
                              width=max(2, int(4 * s)))

        img.alpha_composite(ui)
        # fade in from black (the story fades out to black) and out at the end
        fin, fout = 0.3, 0.4
        k = min(clamp(t / fin), clamp((self.seconds - t) / fout))
        out = Image.blend(Image.new("RGB", (self.w, self.h)), img.convert("RGB"), k)
        return out


def sound(seconds, t_press, t_bell):
    n = int(seconds * SR)
    out = np.zeros(n, np.float32)
    rng = np.random.default_rng(3)
    # click: a short bright tick + a soft low thump
    i = int(t_press * SR)
    m = int(0.012 * SR)
    tick = rng.standard_normal(m) * np.exp(-np.linspace(0, 8, m))
    tick = np.diff(tick, prepend=0)                       # high-passed
    out[i:i + m] += 0.35 * tick
    m2 = int(0.09 * SR)
    tt = np.arange(m2) / SR
    out[i:i + m2] += 0.45 * np.sin(2 * np.pi * 140 * tt) * np.exp(-tt * 45)
    # bell: inharmonic partials with long decay, struck twice like a ring
    for k, (dt, g) in enumerate(((0.0, 1.0), (0.17, 0.6), (0.34, 0.35))):
        j = int((t_bell + dt) * SR)
        L = min(n - j, int(1.6 * SR))
        if L <= 0:
            continue
        tt = np.arange(L) / SR
        f0 = 1568.0
        tone = sum(a * np.sin(2 * np.pi * f0 * r * tt + k) * np.exp(-tt * dcy)
                   for r, a, dcy in ((1.0, 1.0, 3.0), (2.76, 0.45, 6.0), (5.4, 0.25, 11.0), (0.5, 0.3, 2.5)))
        att = np.minimum(1, tt / 0.003)
        out[j:j + L] += 0.16 * g * tone * att
    # gentle low swell under the whole card
    tt = np.arange(n) / SR
    env = np.sin(np.pi * np.clip(tt / seconds, 0, 1)) ** 2
    out += 0.05 * env * (np.sin(2 * np.pi * 110 * tt) + 0.6 * np.sin(2 * np.pi * 165 * tt))
    fo = int(0.4 * SR)
    out[-fo:] *= np.linspace(1, 0, fo)
    out /= max(1e-6, np.abs(out).max()) / 0.6               # peak about -4.5 dBFS
    st = np.stack([out, out], 1)
    return (st * 32767).astype(np.int16)


def build(channel_name, fmt="short", seconds=3.2, title=None, tagline=None):
    ch = load_channel(channel_name)
    ec = ch.get("end_card") if isinstance(ch.get("end_card"), dict) else {}
    w, h = SIZES[fmt]
    colors = (ch.get("captions") or {}).get("colors") or {}
    card = Card(w, h, seconds, colors, title or ec.get("title") or ch.get("display_name") or channel_name,
                tagline or ec.get("tagline") or "More stories like this",
                (ch.get("captions") or {}).get("font") or DEFAULT_FONT)
    print(f"  fonts: {card.bold or 'built-in'}, {card.italic or 'built-in'}")
    os.makedirs(os.path.join(HERE, "endcards"), exist_ok=True)
    out = os.path.join(HERE, "endcards", f"{channel_name}_{fmt}.mp4")
    wav = out[:-4] + ".wav"
    with wave.open(wav, "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes(sound(seconds, card.t_press, card.t_bell).tobytes())
    nf = int(round(seconds * FPS))
    p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{w}x{h}", "-r", str(FPS), "-i", "-", "-i", wav,
                          "-map", "0:v", "-map", "1:a", *FINAL_VIDEO, "-r", str(FPS), "-pix_fmt", "yuv420p",
                          "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2", "-shortest",
                          "-movflags", "+faststart", "-f", "mp4", out + ".part"], stdin=subprocess.PIPE)
    for i in range(nf):
        fr = card.frame(i / FPS)
        if i == int((card.t_press + 0.6) * FPS):
            fr.save(out[:-4] + ".png")
        p.stdin.write(fr.tobytes())
    p.stdin.close()
    if p.wait():
        raise SystemExit("ffmpeg failed")
    os.replace(out + ".part", out)
    os.remove(wav)
    print(f"-> {out}  ({seconds:.1f}s, {w}x{h}); preview frame {out[:-4]}.png")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True, help="channel profile name (channels/<name>.json)")
    ap.add_argument("--format", default="short", choices=list(SIZES))
    ap.add_argument("--seconds", type=float, default=3.2)
    ap.add_argument("--title", help="big line (default: the profile's display_name)")
    ap.add_argument("--tagline", help="small line under it (default: the profile's end_card.tagline)")
    a = ap.parse_args()
    build(a.channel, a.format, a.seconds, a.title, a.tagline)
