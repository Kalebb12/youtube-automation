"""
Runs ON KAGGLE (GPU). Reads every story JSON from the attached scenes dataset, generates one
image per scene, and saves them to /kaggle/working/<story>/scene_XX.png for the laptop.

Image model per channel ("image_model" in the profile; a story may override):
  sdxl         Stable Diffusion XL, fp16, 30 steps. Prompt window 77 CLIP tokens. Uses negatives.
  flux2-klein  FLUX.2 klein 4B (Apache 2.0), 4 distilled steps, bf16, CPU offload. Prompt window
               512 tokens (Qwen3 text encoder). No negative prompt (distilled, no CFG).
Stories are grouped by model; each model is loaded once.

The look (style / negative / format) comes from the story's channel profile, uploaded alongside
as channel__<name>.json. A story's own "style" / "negative" / "format" win.

Takes: a scene with "takes": N (or a render_job.json asking for takes) is rendered N times with
seeds seed, seed+1000, ...; take 1 becomes scene_XX.png, every take goes to takes/scene_XX_s<seed>.png
for the human to choose from (python pick.py on the laptop). render_job.json can also limit the
run to some scenes: {"only": {"<story>": [4, 5]}, "takes": 3}.

Character references (FLUX.2 klein only): the laptop uploads approved portraits as
ref__<channel>__<NAME>.png plus refs_map.json {"<story>": {"<scene id>": [file, ...]}}; those scenes
are rendered with the portraits as reference images (image=[...]) so faces and clothes match.
A portrait job (render_job.json "refs": [{channel, name, prompt, seed, takes}], model in "model")
renders takes to /kaggle/working/refs/<channel>/<NAME>_s<seed>.png - it needs no stories.

Models come from the attached outputs of the one-time cache jobs (kaggle_cache/cache_model.py),
with Hugging Face in offline mode. If a cache is missing it falls back to downloading (slow).
"""
import importlib.util, subprocess, sys
# Kaggle's image already has these; only pip-install what's missing (needs internet)
_missing = [m for m in ("diffusers", "transformers", "accelerate", "safetensors")
            if importlib.util.find_spec(m) is None]
if _missing:
    print("Installing missing packages:", _missing)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--retries", "1",
                    "--timeout", "15", *_missing], check=True)

import gc, glob, json, os, time

OUT_ROOT = "/kaggle/working"
BASE_SEED = 1234
HUB = {"sdxl": ("stabilityai/stable-diffusion-xl-base-1.0", "madebyollin/sdxl-vae-fp16-fix"),
       "flux2-klein": ("black-forest-labs/FLUX.2-klein-4B", None)}
SIZES = {  # (width, height) per format, per model
    "sdxl": {"short": (768, 1344), "long": (1344, 768)},
    "flux2-klein": {"short": (768, 1344), "long": (1344, 768)},
}

# ---------- Stories and channel profiles ----------
def is_story(path):
    """Only JSONs with a 'scenes' list - skips model configs from the caches, metadata, etc."""
    if path.endswith("dataset-metadata.json") or "/models/" in path:
        return False
    try:
        return isinstance(json.load(open(path)).get("scenes"), list)
    except Exception:
        return False


story_files = [f for f in sorted(glob.glob("/kaggle/input/**/*.json", recursive=True)) if is_story(f)]
print(f"Found {len(story_files)} story file(s):", *story_files, sep="\n  ")

channels = {}
for f in glob.glob("/kaggle/input/**/channel__*.json", recursive=True):
    c = json.load(open(f))
    channels[c["name"]] = c
print("Channel profiles:", ", ".join(sorted(channels)) or "none")

job = {}
for f in glob.glob("/kaggle/input/**/render_job.json", recursive=True):
    job = json.load(open(f))
print("Render job:", {k: v for k, v in job.items() if k != "refs"} or "all scenes, default takes")
TAKE_STEP = 1000
ref_jobs = job.get("refs") or []
if not story_files and not ref_jobs:
    sys.exit("No story JSON files found under /kaggle/input")
ref_map, REF_DIR = {}, None
for f in glob.glob("/kaggle/input/**/refs_map.json", recursive=True):
    ref_map, REF_DIR = json.load(open(f)), os.path.dirname(f)
if ref_map:
    print("Character references:", {sid: sum(len(v) for v in m.values()) for sid, m in ref_map.items()})

stories_by_model = {}
for f in story_files:   # check everything BEFORE loading a model, so a typo doesn't waste GPU time
    story = json.load(open(f))
    if story.get("channel") not in channels:
        sys.exit(f"{f}: channel '{story.get('channel')}' has no profile (expected channel__<name>.json)")
    model = story.get("image_model") or channels[story["channel"]].get("image_model", "sdxl")
    if model not in HUB:
        sys.exit(f"{f}: unknown image_model '{model}' (known: {', '.join(HUB)})")
    stories_by_model.setdefault(model, []).append(story)
if ref_jobs:
    stories_by_model.setdefault(job.get("model", "flux2-klein"), [])
    print(f"Portrait job: {len(ref_jobs)} character(s) on {job.get('model', 'flux2-klein')}")
print("Models needed:", {m: [s["story"] for s in v] for m, v in stories_by_model.items()})

# ---------- Find cached models (before importing diffusers: offline mode is read at import) ----------
caches = {}
for marker in glob.glob("/kaggle/input/**/CACHE_OK.json", recursive=True):
    caches[json.load(open(marker)).get("model", "sdxl")] = os.path.dirname(marker)
missing = [m for m in stories_by_model if m not in caches]
if missing:
    print("=" * 70)
    print(f"WARNING: no cached copy of {missing} under /kaggle/input - downloading from Hugging Face")
    print("(slow, uses GPU time). Fix: python make_images.py --setup-model <model> on your laptop.")
    print("=" * 70)
else:
    os.environ["HF_HUB_OFFLINE"] = "1"          # never touch the network for models
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
for m, root in caches.items():
    print(f"Cached model {m}: {root}")

# FLUX.2 klein needs a recent diffusers; upgrade before importing it if the class is missing
if "flux2-klein" in stories_by_model:
    probe = subprocess.run([sys.executable, "-c", "from diffusers import Flux2KleinPipeline"],
                           capture_output=True)
    if probe.returncode != 0:
        print("Upgrading diffusers/transformers for Flux2KleinPipeline...", flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "diffusers", "transformers",
                        "accelerate"], check=True)

import torch
assert torch.cuda.is_available(), "No GPU - check enable_gpu in kernel-metadata.json"


def _sliced_attention():
    """The T4 (compute 7.5) has no bf16 flash/memory-efficient attention, so PyTorch uses the plain
    'math' kernel, which builds the whole attention matrix at once. With reference images the
    sequence roughly doubles and that matrix needs ~5 GB more than the T4 has (OOM). Computing it in
    slices of queries gives the same result with a few hundred MB per slice. Only on such GPUs and
    only for long sequences."""
    import torch.nn.functional as F
    if torch.cuda.get_device_capability(0)[0] >= 8:
        return
    sdpa, SLICE = F.scaled_dot_product_attention, 1024

    def sliced(query, key, value, attn_mask=None, dropout_p=0.0, is_causal=False, scale=None, **kw):
        L = query.shape[-2]
        if L <= 2 * SLICE or attn_mask is not None or is_causal or query.dtype != torch.bfloat16:
            return sdpa(query, key, value, attn_mask=attn_mask, dropout_p=dropout_p, is_causal=is_causal,
                        scale=scale, **kw)
        return torch.cat([sdpa(query[..., i:i + SLICE, :], key, value, dropout_p=dropout_p, scale=scale, **kw)
                          for i in range(0, L, SLICE)], dim=-2)
    F.scaled_dot_product_attention = sliced
    print("Attention: sliced (no bf16 memory-efficient kernel on this GPU)", flush=True)


_sliced_attention()


def pre_read(root):
    """/kaggle/input is fetched lazily and mmap loading reads it in small random chunks (~8 min
    for SDXL). Reading each weight file once, front to back, pulls it into RAM (~30 s)."""
    t, n = time.time(), 0
    for f in glob.glob(os.path.join(root, "**/*.safetensors"), recursive=True):
        with open(f, "rb") as fh:
            while chunk := fh.read(64 << 20):
                n += len(chunk)
    print(f"Pre-read {n / 1e9:.1f} GB of weights in {time.time() - t:.0f}s", flush=True)


# ---------- Model loaders: each returns render(prompt, negative, width, height, seed) -> PIL image ----------
def load_sdxl(root):
    from diffusers import StableDiffusionXLPipeline, AutoencoderKL, DPMSolverMultistepScheduler
    base, vae_src = (os.path.join(root, "sdxl-base"), os.path.join(root, "sdxl-vae")) if root else HUB["sdxl"]
    vae = AutoencoderKL.from_pretrained(vae_src, torch_dtype=torch.float16)
    pipe = StableDiffusionXLPipeline.from_pretrained(
        base, vae=vae, torch_dtype=torch.float16, variant="fp16", use_safetensors=True).to("cuda")
    pipe.scheduler = DPMSolverMultistepScheduler.from_config(pipe.scheduler.config, use_karras_sigmas=True)
    if hasattr(pipe.vae, "enable_slicing"):      # pipe.enable_vae_slicing() was removed from diffusers
        pipe.vae.enable_slicing()
    pipe.set_progress_bar_config(disable=True)

    def render(prompt, negative, width, height, seed, refs=None):    # SDXL takes no reference images
        return pipe(prompt=prompt, negative_prompt=negative, width=width, height=height,
                    num_inference_steps=30, guidance_scale=6.5,
                    generator=torch.Generator("cuda").manual_seed(seed)).images[0]
    return pipe, render


def load_flux2_klein(root):
    from diffusers import Flux2KleinPipeline
    # The T4 has no native bf16 (emulated, slower) but the model is trained in bf16 and fp16 risks
    # overflow; with only 4 steps bf16 is affordable. Falls back to fp16 if bf16 isn't available.
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    print(f"FLUX.2 klein dtype: {dtype}", flush=True)
    pipe = Flux2KleinPipeline.from_pretrained(root or HUB["flux2-klein"][0], torch_dtype=dtype)
    pipe.enable_model_cpu_offload()      # transformer (7.8 GB) + Qwen3 text encoder (8 GB) > one T4
    pipe.set_progress_bar_config(disable=True)

    def render(prompt, negative, width, height, seed, refs=None):
        # distilled 4-step model: no CFG, so no negative prompt. refs: PIL portraits -> image=[...]
        extra = {"image": refs} if refs else {}
        return pipe(prompt=prompt, width=width, height=height, guidance_scale=1.0, **extra,
                    num_inference_steps=4, generator=torch.Generator("cuda").manual_seed(seed)).images[0]
    return pipe, render


LOADERS = {"sdxl": load_sdxl, "flux2-klein": load_flux2_klein}


REF_AREA = 512 * 768      # each reference adds its own tokens: keep them small (T4 time and memory)


def load_ref(name):
    from PIL import Image
    img = Image.open(os.path.join(REF_DIR, name)).convert("RGB")
    k = (REF_AREA / (img.width * img.height)) ** 0.5
    if k < 1:
        img = img.resize((max(16, round(img.width * k / 16) * 16), max(16, round(img.height * k / 16) * 16)),
                         Image.LANCZOS)
    return img


def ref_prompt(prompt, names):
    """Tell the model what the reference images are for; the prompt still sets pose and scene."""
    if not names:
        return prompt
    which = "; ".join(f"image {k + 1} is the look of the {'first' if k == 0 else 'second'} named person"
                      for k in range(len(names)))
    return (f"{prompt} Character reference images ({which}): use them only for each person's face, hair "
            f"and build; pose, expression and clothing come from the description above.")


def fill(text, characters):
    """Replace {JOSEPH}/{FURNACE}-style placeholders with the fixed character/place description."""
    for name, desc in characters.items():
        if isinstance(desc, dict):             # story engine form: {"desc": ..., "refs": [...]}
            desc = desc.get("desc", "")
        text = text.replace("{" + name + "}", desc)
    return text


# ---------- Render ----------
t0 = time.time()
manifest = {}
for model, stories in stories_by_model.items():
    t1 = time.time()
    root = caches.get(model)
    if root:
        pre_read(root)
    pipe, render = LOADERS[model](root)
    print(f"Model {model} loaded in {time.time() - t1:.0f}s", flush=True)

    for r in (ref_jobs if model == job.get("model", "flux2-klein") else []):
        out_dir = os.path.join(OUT_ROOT, "refs", r["channel"])
        os.makedirs(out_dir, exist_ok=True)
        w, h = 896, 1152                       # portrait: less tall than a Short, so the face is drawn large
        for k in range(int(r.get("takes", 3))):
            seed = r["seed"] + k * TAKE_STEP
            t2 = time.time()
            img = render(r["prompt"], "", w, h, seed)
            img.save(os.path.join(out_dir, f"{r['name']}_s{seed}.png"))
            print(f"  portrait {r['channel']}/{r['name']} take {k + 1} (seed {seed}, {time.time() - t2:.0f}s)",
                  flush=True)

    for story in stories:
        story_id = story["story"]
        chars = {**story.get("characters", {}), **story.get("places", {})}
        channel = channels[story["channel"]]
        style = story.get("style", channel["style"])          # story overrides win
        negative = story.get("negative", channel.get("negative", ""))
        width, height = SIZES[model][story.get("format", channel.get("format", "short"))]
        out_dir = os.path.join(OUT_ROOT, story_id)
        os.makedirs(out_dir, exist_ok=True)

        print(f"\n=== {story_id} [{story['channel']}, {model}]: {len(story['scenes'])} scenes "
              f"({width}x{height}) ===", flush=True)
        done = []
        only = (job.get("only") or {}).get(story_id)
        for s in story["scenes"]:
            if only and s["id"] not in only:
                continue
            seed = s.get("seed", BASE_SEED + s["id"])
            scene = fill(s["image_prompt"], chars)
            prompt = f"{scene}, {style}" if model == "sdxl" else f"{scene}. {style}."
            ref_files = (ref_map.get(story_id) or {}).get(str(s["id"])) or []
            refs = [load_ref(f) for f in ref_files] if ref_files and model == "flux2-klein" else None
            if refs:
                prompt = ref_prompt(prompt, ref_files)
            scene_negative = f"{negative}, {s['negative']}" if s.get("negative") else negative
            name = f"scene_{s['id']:02d}.png"
            takes = max(int(s.get("takes", 1)), int(job.get("takes", 1)))
            t_scene = time.time()
            for k in range(takes):
                take_seed = seed + k * TAKE_STEP
                t2 = time.time()
                img = render(prompt, scene_negative, width, height, take_seed, refs)
                if max(hi for _, hi in img.getextrema()) < 8:
                    print(f"  WARNING {name} is black - numeric overflow? (dtype issue)", flush=True)
                if k == 0:
                    img.save(os.path.join(out_dir, name))
                if takes > 1:
                    os.makedirs(os.path.join(out_dir, "takes"), exist_ok=True)
                    img.save(os.path.join(out_dir, "takes", f"scene_{s['id']:02d}_s{take_seed}.png"))
                print(f"  saved {name}{f' take {k + 1}/{takes}' if takes > 1 else ''} "
                      f"(seed {take_seed}, {time.time() - t2:.0f}s"
                      f"{', refs ' + '+'.join(f.split('__')[-1][:-4] for f in ref_files) if refs else ''})", flush=True)
            done.append({"id": s["id"], "file": name, "seed": seed, "model": model, "backend": "kaggle",
                         "seconds": round(time.time() - t_scene, 1), "prompt": prompt,
                         "refs": ref_files if refs else [],
                         "takes": [seed + k * TAKE_STEP for k in range(takes)]})

        # Copy the story next to its images so the laptop has narration + images together
        json.dump(story, open(os.path.join(out_dir, "story.json"), "w"), indent=2)
        manifest[story_id] = done

    del pipe, render
    gc.collect()
    torch.cuda.empty_cache()

json.dump(manifest, open(os.path.join(OUT_ROOT, "manifest.json"), "w"), indent=2)
print(f"\nAll done in {(time.time() - t0) / 60:.1f} min")
