"""
Runs ON YOUR LAPTOP (CPU). Step 2: speaks each scene's narration with Kokoro TTS, or Gemini TTS (engine "gemini",
see the Gemini section below; falls back to Kokoro when Gemini is out of quota).

Reads   scenes/<story>.json (falls back to images/<story>/story.json)
Writes  images/<story>/audio/scene_XX.wav

Usage:
    python voice.py                     # every story in images/
    python voice.py joseph_part1        # just one
    python voice.py --voice am_michael  # override the voice
    python voice.py --voices            # list voices

Voice engine, voice id and speed come from the story's channel profile
(channels/<channel>.json -> "voice"); a story's own "voice" / "speed" override it.
Cached: a scene is only re-spoken when its text, voice or speed changes.

Quotes: with the profile's voice.quote {"id", "speed"?, "female"?}, words inside quotation marks are spoken in
that second voice (a scene's or story's "quote_voice" overrides it: a voice id, or "female" for voice.quote.female),
joined into the same scene clip with a short gap.

Pronunciation: the profile's "pronounce" map (story "pronounce" adds to it) sets how names are said,
for the voice only (captions keep the real spelling). A value is IPA in slashes for an exact sound
({"Abimelech": "/əbˈɪməlɛk/"}, spliced in as phonemes), a respelling ({"Shiphrah": "Shifrah"}), or
the name itself ("checked, espeak says it right"). Name gate: a capitalised word that is in neither
the system word list nor a "pronounce" map stops the run (exit 2) with espeak's guess for each, so
no unchecked name reaches a video; --names-ok overrides.

Word timings: each scene is transcribed back (faster-whisper, base.en, CPU, ~3 s per scene) and
matched to the script, giving every narration word a start/end time in
images/<story>/audio/scene_XX.words.json; assemble.py times captions from them. The same pass
checks pronunciation: a word that comes back sounding different (compared by consonant sounds,
so "Shiphrah" heard as "Shifra" is fine) is listed with a "pronounce" fix to try.
"""
import argparse, difflib, hashlib, json, os, re, subprocess, sys, urllib.request
from common import HERE, duration, load_dotenv, english_words, load_story, story_dirs, story_voice, unchecked_names

MODELS_DIR = os.path.join(HERE, "models")
MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
MODEL_FILES = ["kokoro-v1.0.onnx", "voices-v1.0.bin"]

_tts = None
def tts():
    global _tts
    if _tts is None:
        os.makedirs(MODELS_DIR, exist_ok=True)
        for f in MODEL_FILES:
            p = os.path.join(MODELS_DIR, f)
            if not os.path.exists(p):
                print(f"Downloading {f} (one time, ~350 MB total)...")
                urllib.request.urlretrieve(MODEL_URL + f, p + ".part")
                os.replace(p + ".part", p)
        from kokoro_onnx import Kokoro
        _tts = Kokoro(*(os.path.join(MODELS_DIR, f) for f in MODEL_FILES))
    return _tts


def _name_re(word):
    """Whole word, with an optional possessive 's captured (group 1)."""
    return re.compile(rf"(?<![\w'’]){re.escape(word)}((?:['’]s)?)(?![\w'’])")


def is_ipa(say):
    return len(say) > 2 and say[0] == say[-1] == "/"


def spoken_text(text, pronounce):
    """The narration as the voice should say it: whole-word respellings from "pronounce"
    (IPA entries, "/.../", are left in place for speak() to splice in as phonemes)."""
    for word, say in sorted(pronounce.items(), key=lambda kv: -len(kv[0])):
        if not is_ipa(say) and say != word:
            text = _name_re(word).sub(lambda m: say + m.group(1), text)
    return text


def phonemes(text, pronounce, lang):
    """Phonemes for the whole text, or None when no IPA entry occurs in it (let Kokoro phonemize).
    Text around the names is phonemized by espeak as usual; each IPA name goes in exactly as written."""
    ipa = {w: say.strip("/") for w, say in pronounce.items() if is_ipa(say)}
    if not ipa:
        return None
    pat = re.compile(r"(?<![\w'’])(" + "|".join(re.escape(w) for w in sorted(ipa, key=len, reverse=True))
                     + r")((?:['’]s)?)(?![\w'’])")
    if not pat.search(text):
        return None
    out, pos = [], 0
    for m in pat.finditer(text):
        chunk = text[pos:m.start()]
        if chunk.strip():
            out.append(tts().tokenizer.phonemize(chunk, lang))
        name = ipa[m.group(1)]
        if m.group(2):                            # possessive: /z/, or /ɪz/ after a hissing sound
            name += "ɪz" if name[-1] in "szʃʒ" or name.endswith(("tʃ", "dʒ")) else ("s" if name[-1] in "ptkfθ" else "z")
        out.append(name)
        pos = m.end()
    if text[pos:].strip():
        out.append(tts().tokenizer.phonemize(text[pos:], lang))
    joined = ""
    for o in (o.strip() for o in out):          # no space before punctuation that follows a name
        joined += o if not joined or o[0] in ",.;:!?…—)\"”’" else " " + o
    return joined


# ---------- Name gate: no unchecked name reaches the voice (common.unchecked_names) ----------


QUOTED = re.compile(r"“([^”]+)”|\"([^\"]+)\"")
QUOTE_GAP = 0.12            # seconds of silence where the voice changes


def lang_of(voice_id):
    return "en-gb" if voice_id.startswith("b") else "en-us"


def split_quotes(text, quote_voice):
    """[(text, voice or None)]: the words inside quotation marks go to quote_voice, the rest to the
    narrator (None). No quote_voice -> the whole text, unchanged."""
    if not quote_voice or not QUOTED.search(text):
        return [(text, None)]
    parts, pos = [], 0
    for m in QUOTED.finditer(text):
        if text[pos:m.start()].strip():
            parts.append((text[pos:m.start()].strip(), None))
        parts.append(((m.group(1) or m.group(2)).strip(), quote_voice))
        pos = m.end()
    if text[pos:].strip(" ") and text[pos:].strip(" .,;:!?"):
        parts.append((text[pos:].strip(), None))
    return parts


def speak(text, voice, speed, lang, out_wav, pronounce=None, quote=None):
    """Returns True if it (re)generated the file, False if the cached one was reused. quote: (voice id,
    speed) for words inside quotation marks (the profile's voice.quote), spoken in that voice."""
    parts = split_quotes(text, quote[0] if quote else None)
    jobs = []
    for t, qv in parts:
        v, sp = (qv, quote[1]) if qv else (voice, speed)
        lg = lang_of(v) if qv else lang
        jobs.append((t, v, sp, lg, phonemes(t, pronounce or {}, lg)))
    key = hashlib.sha1("||".join(f"{v}|{sp}|{lg}|{ph or t}" for t, v, sp, lg, ph in jobs).encode()).hexdigest()[:12]
    stamp = out_wav + ".key"
    if os.path.exists(out_wav) and os.path.exists(stamp) and open(stamp).read() == key:
        return False
    import numpy as np
    import soundfile as sf
    chunks, rate = [], 24000
    for t, v, sp, lg, ph in jobs:
        if ph:
            samples, rate = tts().create(ph, voice=v, speed=sp, lang=lg, is_phonemes=True)
        else:
            samples, rate = tts().create(t, voice=v, speed=sp, lang=lg)
        if chunks:
            chunks.append(np.zeros(int(rate * QUOTE_GAP), dtype=samples.dtype))
        chunks.append(samples)
    sf.write(out_wav, np.concatenate(chunks), rate)
    open(stamp, "w").write(key)
    return True


# ---------- Gemini TTS engine ----------
# Profile: "voice": {"engine": "gemini", "id": "Charon", "models": [...], "style": "...", "chunk_scenes": 11,
#                    "fallback": {"engine": "kokoro", "id": "bm_george", "speed": 0.95, "lang": "en-gb"}}
# The free tier allows only ~10 requests a day per model, so scenes are spoken in a few large chunks (one request each)
# and cut back into scene clips at the word timings Whisper hears. Each chunk is Whisper-checked: if the voice read the
# style direction aloud or dropped words, it is retried / the next model is tried. Chunks are cached in audio/gemini/.
GEMINI_MODELS = ["gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
GEMINI_STYLE = "a warm, deep storyteller's voice, calm and gripping, at a natural unhurried pace"
EDGE_PAD = 0.1                  # seconds kept before the first / after the last word of a scene (like Kokoro)


class GeminiUnavailable(Exception):
    pass


def _gemini_request(model, voice, prompt):
    """24 kHz mono int16 PCM bytes. Raises GeminiUnavailable(reason) on quota / repeated overload."""
    import base64, time
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    for attempt in range(4):
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
            "x-goog-api-key": os.environ.get("GEMINI_API_KEY", ""), "Content-Type": "application/json"})
        try:
            r = json.load(urllib.request.urlopen(req, timeout=300))
            return base64.b64decode(r["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
        except urllib.error.HTTPError as e:
            msg = e.read()[:200].decode(errors="ignore")
            if e.code == 429:
                raise GeminiUnavailable(f"{model}: daily/minute quota used up")
            if e.code in (500, 503) and attempt < 3:
                print(f"    {model} busy ({e.code}), retrying in {15 * (attempt + 1)} s...", flush=True)
                time.sleep(15 * (attempt + 1))
                continue
            raise GeminiUnavailable(f"{model}: HTTP {e.code} {msg}")
        except (KeyError, IndexError, urllib.error.URLError, TimeoutError) as e:
            if attempt < 3:
                time.sleep(10)
                continue
            raise GeminiUnavailable(f"{model}: {e!r}")
    raise GeminiUnavailable(f"{model}: still busy")


def _heard_words(wav):
    segs, _ = whisper().transcribe(_audio_16k(wav), word_timestamps=True, language="en", beam_size=5)
    return [(w.word.strip(), float(w.start), float(w.end)) for seg in segs for w in seg.words if w.word.strip()]


def _chunk_ok(text, heard):
    """(ok, why): the take says the script and nothing else (no spoken direction, no dropped lines)."""
    a, b = [_norm(w) for w in text.split()], [_norm(h[0]) for h in heard]
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    blocks = [x for x in m.get_matching_blocks() if x.size]
    if not blocks:
        return False, "nothing recognised"
    extra_front = blocks[0].b - blocks[0].a          # heard words before the script starts
    ratio = m.ratio()
    if extra_front > 3:
        return False, f"read {extra_front} extra words first (the direction?)"
    if ratio < 0.85:
        return False, f"only {ratio:.0%} like the script"
    return True, f"{ratio:.0%} match"


def _gemini_chunk(text, voice, models, style, wav):
    """Speak one chunk into wav (cached by .key). Returns the model used (or 'cached')."""
    import numpy as np, soundfile as sf
    key = hashlib.sha1(f"{voice}|{style}|{text}".encode()).hexdigest()[:12]
    stamp = wav + ".key"
    if os.path.exists(wav) and os.path.exists(stamp) and open(stamp).read() == key:
        return "cached"
    prompt = f"Say in {style}: {text}"
    reasons = []
    for model in models:
        for take in range(2):
            try:
                pcm = _gemini_request(model, voice, prompt)
            except GeminiUnavailable as e:
                reasons.append(str(e))
                break                                  # quota / outage: go to the next model
            sf.write(wav, np.frombuffer(pcm, np.int16), 24000)
            ok, why = _chunk_ok(text, _heard_words(wav))
            print(f"    {model} take {take + 1}: {len(pcm) / 48000:.1f}s, {why}", flush=True)
            if ok:
                open(stamp, "w").write(key)
                return model
            reasons.append(f"{model}: {why}")
    if os.path.exists(wav):
        os.remove(wav)
    raise GeminiUnavailable("; ".join(reasons))


def _trim_end(samples, rate, t_end, t_limit):
    """Move a cut forward from t_end while the voice is still sounding (Whisper ends words early), up to t_limit."""
    import numpy as np
    hop = int(rate * 0.01)
    floor = 0.02 * float(np.abs(samples).max() or 1)
    t = t_end
    while t < t_limit:
        i = int(t * rate)
        if np.abs(samples[i:i + hop]).max(initial=0) < floor:
            break
        t += 0.01
    return min(t, t_limit)


def gemini_story(story, audio_dir, vconf, scenes_text):
    """Speak every scene with Gemini TTS; writes scene_XX.wav + .key like speak(). Raises GeminiUnavailable."""
    import numpy as np, soundfile as sf
    load_dotenv()
    if not os.environ.get("GEMINI_API_KEY"):
        raise GeminiUnavailable("GEMINI_API_KEY is not set")
    voice, models = vconf.get("id", "Charon"), vconf.get("models") or GEMINI_MODELS
    style, size = vconf.get("style") or GEMINI_STYLE, int(vconf.get("chunk_scenes", 11))
    gdir = os.path.join(audio_dir, "gemini")
    os.makedirs(gdir, exist_ok=True)
    sc = story["scenes"]
    n_chunks = -(-len(sc) // size)
    per = -(-len(sc) // n_chunks)                     # even chunk sizes
    for c in range(n_chunks):
        part = sc[c * per:(c + 1) * per]
        if not part:
            continue
        texts = [scenes_text[s["id"]] for s in part]
        text = " ".join(texts)
        cwav = os.path.join(gdir, f"chunk_{c + 1:02d}.wav")
        print(f"  chunk {c + 1}/{n_chunks} (scenes {part[0]['id']}-{part[-1]['id']}, {len(text)} chars)", flush=True)
        used = _gemini_chunk(text, voice, models, style, cwav)
        ckey = open(cwav + ".key").read()
        # cut into scenes at the word timings
        words, _ = word_timings(text, cwav)
        samples, rate = sf.read(cwav, dtype="float32")
        dur = len(samples) / rate
        bounds, k = [], 0
        for t in texts:
            n = len(t.split())
            bounds.append((words[k]["s"], words[k + n - 1]["e"]))
            k += n
        for i, s in enumerate(part):
            wav = os.path.join(audio_dir, f"scene_{s['id']:02d}.wav")
            key = f"gemini|{ckey}|{i}"
            if used == "cached" and os.path.exists(wav) and os.path.exists(wav + ".key") \
                    and open(wav + ".key").read() == key:
                continue
            prev_end = bounds[i - 1][1] if i else 0.0
            next_start = bounds[i + 1][0] if i + 1 < len(bounds) else dur
            start = max(prev_end, bounds[i][0] - EDGE_PAD) if i else max(0.0, bounds[i][0] - EDGE_PAD)
            end = _trim_end(samples, rate, bounds[i][1], next_start)
            end = min(next_start, end + EDGE_PAD) if i + 1 < len(bounds) else min(dur, end + EDGE_PAD)
            sf.write(wav, samples[int(start * rate):int(end * rate)], rate)
            open(wav + ".key", "w").write(key)


# ---------- Word timings + pronunciation check ----------
_whisper = None
def whisper():
    global _whisper
    if _whisper is None:
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        from faster_whisper import WhisperModel
        print("Loading the speech-recognition model (first time downloads ~140 MB)...", flush=True)
        _whisper = WhisperModel("base.en", device="cpu", compute_type="int8",
                                download_root=os.path.join(MODELS_DIR, "whisper"))
    return _whisper


def _audio_16k(path):
    """Mono 16 kHz float samples via ffmpeg (faster-whisper's own decoder breaks on some PyAV versions)."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def _norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower().replace("’", "'")).strip("'")


def sound_key(w):
    """Consonant skeleton, so spellings of the same sound match: Shiphrah/Shifra -> sfr,
    armoured/armored -> armrd, comest/commest -> cmst."""
    w = _norm(w).replace("'", "").replace("ph", "f").replace("ck", "k").replace("ch", "k").replace("q", "k")
    w = w.replace("x", "ks").replace("c", "k")
    if not w:
        return ""
    w = re.sub(r"(.)\1+", r"\1", w)
    return w[0] + re.sub(r"[aeiouhwy]", "", w[1:])


def word_timings(text, wav):
    """[{"w", "s", "e"}] for every word of `text`, plus [(script word, heard word)] that sound different."""
    segs, _ = whisper().transcribe(_audio_16k(wav), word_timestamps=True, language="en", beam_size=5)
    heard = [(w.word.strip(), float(w.start), float(w.end)) for seg in segs for w in seg.words if w.word.strip()]
    script = text.split()
    a, b = [_norm(w) for w in script], [_norm(h[0]) for h in heard]
    times = [None] * len(script)
    odd = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for k in range(i2 - i1):
                times[i1 + k] = heard[j1 + k][1:]
                if tag == "replace" and sound_key(a[i1 + k]) != sound_key(b[j1 + k]) \
                        and not b[j1 + k].isdigit():      # "seventy" written as "70"
                    odd.append((script[i1 + k], heard[j1 + k][0]))
        elif tag == "replace" and j2 > j1:        # different word counts: spread the heard span evenly
            s0, e0 = heard[j1][1], heard[j2 - 1][2]
            for k in range(i2 - i1):
                times[i1 + k] = (s0 + (e0 - s0) * k / (i2 - i1), s0 + (e0 - s0) * (k + 1) / (i2 - i1))
            if " ".join(sound_key(w) for w in a[i1:i2]).replace(" ", "") != \
                    "".join(sound_key(w) for w in b[j1:j2]):
                odd.append((" ".join(script[i1:i2]), " ".join(h[0] for h in heard[j1:j2])))
    end = heard[-1][2] if heard else duration(wav)
    for i in range(len(times)):                   # words the recogniser missed: between their neighbours
        if times[i] is None:
            prev = next((times[j][1] for j in range(i - 1, -1, -1) if times[j]), 0.0)
            nxt = next((times[j][0] for j in range(i + 1, len(times)) if times[j]), end)
            times[i] = (prev, max(prev, nxt))
    return [{"w": w, "s": round(t[0], 3), "e": round(t[1], 3)} for w, t in zip(script, times)], odd


def timings_for(text, wav, key):
    """Cached next to the wav (scene_XX.words.json), keyed like the audio."""
    path = wav[:-4] + ".words.json"
    if os.path.exists(path):
        data = json.load(open(path))
        if data.get("key") == key:
            return data["words"], [tuple(o) for o in data.get("odd", [])]
    words, odd = word_timings(text, wav)
    json.dump({"key": key, "words": words, "odd": odd}, open(path, "w"), indent=1, ensure_ascii=False)
    return words, odd


def voice_story(story_dir, voice_override=None, check=True, names_ok=False):
    story, channel = load_story(story_dir)
    if voice_override:
        story = {**story, "voice": voice_override}
    engine, voice, speed, lang = story_voice(story, channel)
    audio_dir = os.path.join(story_dir, "audio")
    os.makedirs(audio_dir, exist_ok=True)
    vconf = dict(channel.get("voice", {}))
    if engine == "gemini":
        pron = {**channel.get("pronounce", {}), **story.get("pronounce", {})}
        texts = {s["id"]: spoken_text(s["narration"], pron) for s in story["scenes"]}
        print(f"\n=== {os.path.basename(story_dir)} [{channel['name']}]: Gemini TTS voice {voice} ===")
        try:
            gemini_story(story, audio_dir, vconf, texts)
        except GeminiUnavailable as e:
            fb = vconf.get("fallback")
            if not fb:
                sys.exit(f"  Gemini TTS failed: {e}")
            print(f"  WARNING: Gemini TTS failed ({e}).\n  FALLING BACK TO KOKORO for the whole story "
                  f"(finished Gemini chunks stay cached - run voice.py again after the quota resets).")
            channel = {**channel, "voice": fb}
            story = {k: v for k, v in story.items() if k not in ("voice", "speed")}
            engine, voice, speed, lang = story_voice(story, channel)
        else:
            check_and_report(story, channel, audio_dir, check)
            return
    if engine != "kokoro":
        sys.exit(f"Voice engine '{engine}' isn't supported (kokoro, gemini)")
    quote = dict((channel.get("voice") or {}).get("quote") or {})     # profile voice.quote {id, speed}
    if story.get("quote_voice"):                                      # story / scene "quote_voice" override it
        quote["id"] = story["quote_voice"]
    print(f"\n=== {os.path.basename(story_dir)} [{channel['name']}]: voice {voice} ({lang}), speed {speed}"
          + (f"; quotes: {quote['id']}" if quote.get("id") else "") + " ===")
    pronounce = {**channel.get("pronounce", {}), **story.get("pronounce", {})}
    new = unchecked_names(story, pronounce)
    if new and not names_ok:
        print("  Names nobody has checked yet - espeak would guess at them. For each, add to the channel's")
        print("  \"pronounce\" map (or the story's): IPA in slashes for an exact sound, a respelling, or the name")
        print("  itself if the guess below is right. Then run this again.")
        for w, sid in new.items():
            print(f"    \"{w}\": \"/{tts().tokenizer.phonemize(w, lang)}/\",   (scene {sid:02d}: espeak's guess)")
        sys.exit(2)
    if english_words() is None:
        print("  NOTE: no word list in /usr/share/dict, so unchecked names can't be spotted - listen for them.")
    for s in story["scenes"]:
        wav = os.path.join(audio_dir, f"scene_{s['id']:02d}.wav")
        say = spoken_text(s["narration"], pronounce)
        qv = s.get("quote_voice") or quote.get("id")
        qv = quote.get(qv, qv) if qv in ("female", "male") else qv     # "female" -> voice.quote.female
        speak(say, voice, speed, lang, wav, pronounce, (qv, float(quote.get("speed", speed))) if qv else None)
    check_and_report(story, channel, audio_dir, check)


def check_and_report(story, channel, audio_dir, check):
    """Word timings + pronunciation check for every scene clip, and the length report."""
    total, odd_all = 0.0, []
    for s in story["scenes"]:
        wav = os.path.join(audio_dir, f"scene_{s['id']:02d}.wav")
        d = duration(wav)
        total += d
        note = ""
        if check:
            key = open(wav + ".key").read() + "|" + hashlib.sha1(s["narration"].encode()).hexdigest()[:8]
            _, odd = timings_for(s["narration"], wav, key)
            odd_all += [(s["id"], w, h) for w, h in odd]
            note = f"  {len(odd)} word(s) to check" if odd else ""
        print(f"  scene {s['id']:02d}: {d:4.1f}s{note}", flush=True)
    target = channel.get("target_duration_s")
    print(f"  total narration {total:.1f}s" + (f" (channel target {target}s)" if target else ""))
    if target and total > target * 1.15:
        print(f"  WARNING: {total - target:.0f}s over target - consider trimming the narration")
    if odd_all:
        print("  Pronunciation - these came back sounding different. Listen; if a name is wrong, fix it in the")
        print("  channel's (or story's) \"pronounce\" map: IPA for an exact sound, e.g. {\"Abimelech\": \"/əbˈɪməlɛk/\"},")
        print("  or a respelling, e.g. {\"Shiphrah\": \"Shifrah\"}:")
        for sid, w, h in odd_all:
            print(f"    scene {sid:02d}: \"{w}\" heard as \"{h}\"")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("stories", nargs="*", help="story names (default: all in images/)")
    ap.add_argument("--voice", help="Kokoro voice id (default: from the channel profile)")
    ap.add_argument("--voices", action="store_true", help="list available voices and exit")
    ap.add_argument("--names-ok", action="store_true",
                    help="speak even if some names aren't in any \"pronounce\" map yet (espeak guesses them)")
    ap.add_argument("--no-check", action="store_true",
                    help="skip word timings + pronunciation check (captions fall back to estimated timing)")
    args = ap.parse_args()
    if args.voices:
        print(", ".join(sorted(tts().get_voices())))
        sys.exit(0)
    for d in story_dirs(args.stories):
        voice_story(d, args.voice, check=not args.no_check, names_ok=args.names_ok)
