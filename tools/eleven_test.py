"""ElevenLabs narrator test: the opening of Korah Part 1 in a few voices/models, next to the Kokoro take.
Needs ELEVENLABS_API_KEY in .env. Writes ~/Desktop/voice_compare/eleven/*.mp3 (+ kokoro_part1.mp3 to compare).
Uses about 330 credits per clip. Run: .venv/bin/python tools/eleven_test.py"""
import json, os, subprocess, sys, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.expanduser("~/Desktop/voice_compare/eleven")
for line in open(os.path.join(ROOT, ".env")):
    if line.startswith("ELEVENLABS_API_KEY="):
        os.environ.setdefault("ELEVENLABS_API_KEY", line.split("=", 1)[1].strip())
KEY = os.environ.get("ELEVENLABS_API_KEY") or sys.exit("Put ELEVENLABS_API_KEY=... in .env first")

scenes = json.load(open(os.path.join(ROOT, "scenes/dark_korah_part1.json")))["scenes"][:6]
TEXT = " ".join(s["narration"] for s in scenes)

# premade voices (usable on the free plan through the API)
VOICES = {"george": "JBFqnCBsd6RMkjVDRZzb",   # warm British storyteller
          "brian": "nPczCjzI2devNBz1zQrb",    # deep, resonant narrator
          "daniel": "onwK4e9ZLuTAKqWW03F9"}   # British, steady
TAKES = [("george", "eleven_multilingual_v2"), ("brian", "eleven_multilingual_v2"),
         ("daniel", "eleven_multilingual_v2"), ("george", "eleven_v3")]

os.makedirs(OUT, exist_ok=True)
for name, model in TAKES:
    path = os.path.join(OUT, f"{name}_{model}.mp3")
    if os.path.exists(path):
        continue
    body = {"text": TEXT, "model_id": model,
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75, "style": 0.3, "speed": 0.92}}
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{VOICES[name]}?output_format=mp3_44100_128",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"xi-api-key": KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            open(path, "wb").write(r.read())
        print("wrote", path)
    except urllib.error.HTTPError as e:
        print(f"{name}/{model} failed: {e.code} {e.read()[:300]!r}")

# the same lines in the built Kokoro video, for side-by-side listening
mp4 = os.path.join(ROOT, "images/dark_korah_part1/dark_korah_part1.mp4")
kok = os.path.join(OUT, "kokoro_part1.mp3")
if os.path.exists(mp4) and not os.path.exists(kok):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", mp4, "-t", "26", "-vn", kok], check=True)
    print("wrote", kok)
