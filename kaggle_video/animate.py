"""
Runs ON KAGGLE (GPU). Turns scene images into short video clips with Wan2.2 TI2V-5B (Apache 2.0,
image-to-video). The laptop (run_kaggle.py --animate) decides everything and uploads:

    animate_job.json        {"model": "wan22-5b", "clips": [{story, scene, image, prompt, negative,
                             seed, width, height, frames, fps, steps, guidance, image_sha}, ...]}
    <story>__scene_XX.png   the images (flattened: dataset uploads don't keep folders)

Writes /kaggle/working/<story>/clips/scene_XX.mp4 + /kaggle/working/clips_manifest.json.

Memory plan for 16 GB T4s (no native bf16):
  1. UMT5-XXL text encoder (bf16, 11 GB) on GPU 0: encode every prompt, then free it.
  2. One worker per GPU (T4 x2 -> two clips at once), each with its own transformer (fp16, 9.3 GiB,
     converted by the cache job) + VAE (fp32, 2.6 GiB) resident: denoising peaked at 13.6 GiB this way.
     If decoding the frames runs out of memory, that worker parks its transformer in CPU RAM for the
     decode (one worker at a time) and takes it back after.
Speed: classifier-free guidance (two model passes per step) only for the first `guidance_until`
fraction of the steps; the rest use one pass.
Weights come from the two cache jobs (wan22-5b, wan22-5b-text), Hugging Face offline.
"""
import subprocess, sys

# Wan2.2 5B image-to-video needs a diffusers whose WanImageToVideoPipeline has expand_timesteps
_probe = ("import inspect; from diffusers import WanImageToVideoPipeline as P; "
          "assert 'expand_timesteps' in inspect.signature(P.__init__).parameters")
if subprocess.run([sys.executable, "-c", _probe], capture_output=True).returncode != 0:
    print("Upgrading diffusers/transformers for Wan2.2 image-to-video...", flush=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "diffusers", "transformers",
                    "accelerate", "safetensors"], check=True)

import gc, glob, json, os, queue, re, shutil, threading, time, traceback

OUT_ROOT = "/kaggle/working"

jobs = glob.glob("/kaggle/input/**/animate_job.json", recursive=True)
if not jobs:
    sys.exit("No animate_job.json under /kaggle/input - run python run_kaggle.py --animate on the laptop")
JOB_DIR = os.path.dirname(jobs[0])
job = json.load(open(jobs[0]))
clips = job["clips"]
print(f"{len(clips)} clip(s) to make with {job['model']}:", flush=True)
for c in clips:
    print(f"  {c['story']} scene {c['scene']:02d}  {c['width']}x{c['height']}, {c['frames']} frames, "
          f"{c['steps']} steps")
    if not os.path.exists(os.path.join(JOB_DIR, c["image"])):
        sys.exit(f"Missing image {c['image']} in the uploaded dataset")

caches = {}
for marker in glob.glob("/kaggle/input/**/CACHE_OK.json", recursive=True):
    caches[json.load(open(marker)).get("model")] = os.path.dirname(marker)
need = ["wan22-5b", "wan22-5b-text"]
if any(m not in caches for m in need):
    sys.exit(f"Model cache missing: {[m for m in need if m not in caches]} (found {sorted(caches)}). "
             f"On the laptop: python run_kaggle.py --setup-model wan22-5b")
ROOT, TEXT_ROOT = caches["wan22-5b"], caches["wan22-5b-text"]
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import numpy as np
import torch
from PIL import Image
assert torch.cuda.is_available(), "No GPU - check enable_gpu in kernel-metadata.json"
N_GPU = torch.cuda.device_count()
print(f"GPUs: {N_GPU} x {torch.cuda.get_device_name(0)}", flush=True)


def pre_read(root):
    """/kaggle/input is fetched lazily; reading each weight file front to back first is much faster
    than letting mmap pull it in small random chunks."""
    t, n = time.time(), 0
    for f in glob.glob(os.path.join(root, "**/*.safetensors"), recursive=True):
        with open(f, "rb") as fh:
            while chunk := fh.read(64 << 20):
                n += len(chunk)
    print(f"Pre-read {n / 1e9:.1f} GB of weights in {time.time() - t:.0f}s", flush=True)


def gb(x):
    return f"{x / 2**30:.1f} GB"


# ---------- 1. Text: encode every prompt, then free the encoder ----------
MAX_SEQ = 512    # WanImageToVideoPipeline's default


def clean(text):
    return re.sub(r"\s+", " ", text).strip()


t0 = time.time()
pre_read(TEXT_ROOT)
from transformers import AutoTokenizer, UMT5EncoderModel
tok = AutoTokenizer.from_pretrained(TEXT_ROOT, subfolder="tokenizer")
te = UMT5EncoderModel.from_pretrained(TEXT_ROOT, subfolder="text_encoder",
                                      torch_dtype=torch.bfloat16).to("cuda").eval()


@torch.no_grad()
def encode(text):
    """Same as WanImageToVideoPipeline._get_t5_prompt_embeds: real tokens kept, rest zeroed."""
    t = tok([clean(text)], padding="max_length", max_length=MAX_SEQ, truncation=True,
            add_special_tokens=True, return_attention_mask=True, return_tensors="pt")
    n = int(t.attention_mask.sum())
    e = te(t.input_ids.to("cuda"), t.attention_mask.to("cuda")).last_hidden_state[0, :n]
    out = torch.zeros(1, MAX_SEQ, e.shape[-1], dtype=torch.float16)
    out[0, :n] = e.float().clamp(-65000, 65000).half().cpu()
    return out


embeds = {}
for c in clips:
    for text in (c["prompt"], c["negative"]):
        if text not in embeds:
            embeds[text] = encode(text)
print(f"Encoded {len(embeds)} prompt(s) in {time.time() - t0:.0f}s "
      f"(peak {gb(torch.cuda.max_memory_allocated())})", flush=True)
del te, tok
gc.collect()
torch.cuda.empty_cache()

# ---------- 2. Video model: one copy per GPU ----------
t1 = time.time()
pre_read(ROOT)
from diffusers import AutoencoderKLWan, UniPCMultistepScheduler, WanImageToVideoPipeline, WanTransformer3DModel


def load_worker(dev):
    """Loaded one GPU at a time, each moved off the CPU straight away, so RAM holds one copy at most."""
    transformer = WanTransformer3DModel.from_pretrained(ROOT, subfolder="transformer",
                                                        torch_dtype=torch.float16).to(dev)
    vae = AutoencoderKLWan.from_pretrained(ROOT, subfolder="vae", torch_dtype=torch.float32).to(dev)
    if hasattr(vae, "enable_tiling"):
        vae.enable_tiling()
    pipe = WanImageToVideoPipeline(tokenizer=None, text_encoder=None, vae=vae,
                                   scheduler=UniPCMultistepScheduler.from_pretrained(ROOT, subfolder="scheduler"),
                                   transformer=transformer, expand_timesteps=True)
    pipe.set_progress_bar_config(disable=True)
    return pipe


pipes = []
for k in range(N_GPU):
    pipes.append(load_worker(f"cuda:{k}"))
    gc.collect()
print(f"Video model loaded on {N_GPU} GPU(s) in {time.time() - t1:.0f}s", flush=True)
PARK = threading.Lock()      # only one worker's transformer in CPU RAM at a time


def decode(pipe, latents, dev):
    """Latents -> (F, H, W, 3) floats, as the pipeline does it; parks the transformer on OOM."""
    vae = pipe.vae
    mean = torch.tensor(vae.config.latents_mean).view(1, vae.config.z_dim, 1, 1, 1).to(dev, torch.float32)
    std = torch.tensor(vae.config.latents_std).view(1, vae.config.z_dim, 1, 1, 1).to(dev, torch.float32)
    z = latents.to(dev, torch.float32) * std + mean
    with torch.no_grad():
        try:
            video = vae.decode(z, return_dict=False)[0]
        except torch.cuda.OutOfMemoryError:
            torch.cuda.empty_cache()
            with PARK:
                print(f"  [{dev}] decode needs the room - parking the transformer in RAM", flush=True)
                pipe.transformer.to("cpu")
                torch.cuda.empty_cache()
                try:
                    video = vae.decode(z, return_dict=False)[0]
                finally:
                    pipe.transformer.to(dev)
    return pipe.video_processor.postprocess_video(video, output_type="np")[0]


def cover(img, w, h):
    """Scale to cover w x h, centre-crop (the pipeline would stretch otherwise)."""
    s = max(w / img.width, h / img.height)
    img = img.resize((max(w, round(img.width * s)), max(h, round(img.height * s))), Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


FFMPEG = shutil.which("ffmpeg")
if not FFMPEG:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "imageio-ffmpeg"], check=True)
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def write_mp4(frames, path, fps):
    """frames: (F, H, W, 3) floats in [0, 1]. Near-lossless: the laptop re-encodes it anyway."""
    f, h, w, _ = frames.shape
    proc = subprocess.Popen([FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                             "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libx264",
                             "-preset", "slow", "-crf", "12", "-pix_fmt", "yuv420p", path],
                            stdin=subprocess.PIPE)
    proc.stdin.write((np.clip(frames, 0, 1) * 255).round().astype(np.uint8).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg failed writing {path}")


# ---------- 3. Clips: a shared queue, one thread per GPU ----------
manifest, times, failed = {}, [], []
done_lock = threading.Lock()
todo = queue.Queue()
for c in clips:
    todo.put(c)
t3 = time.time()


def make_clip(pipe, dev, c):
    image = cover(Image.open(os.path.join(JOB_DIR, c["image"])).convert("RGB"), c["width"], c["height"])
    steps, cutoff = c["steps"], max(1, round(c["steps"] * c.get("guidance_until", 1.0)))

    def drop_guidance(p, i, t, kw):          # after `cutoff` steps: one model pass per step
        if i + 1 >= cutoff:
            p._guidance_scale = 1.0
        return {}
    latents = pipe(image=image, prompt_embeds=embeds[c["prompt"]].to(dev),
                   negative_prompt_embeds=embeds[c["negative"]].to(dev),
                   height=c["height"], width=c["width"], num_frames=c["frames"],
                   num_inference_steps=steps, guidance_scale=c["guidance"], output_type="latent",
                   callback_on_step_end=drop_guidance if cutoff < steps else None,
                   generator=torch.Generator(dev).manual_seed(c["seed"])).frames
    frames = decode(pipe, latents, dev)
    if not np.isfinite(frames).all() or frames.max() < 0.03:
        raise RuntimeError("frames are black/NaN - fp16 overflow in the transformer?")
    return frames


def worker(k):
    dev, pipe = f"cuda:{k}", pipes[k]
    torch.cuda.set_device(k)
    while True:
        try:
            c = todo.get_nowait()
        except queue.Empty:
            return
        name = f"scene_{c['scene']:02d}.mp4"
        out_dir = os.path.join(OUT_ROOT, c["story"], "clips")
        os.makedirs(out_dir, exist_ok=True)
        t2 = time.time()
        torch.cuda.reset_peak_memory_stats(k)
        try:
            frames = make_clip(pipe, dev, c)
            write_mp4(frames, os.path.join(out_dir, name), c["fps"])
        except Exception as e:  # keep going: one bad clip shouldn't waste the rest of the GPU session
            with done_lock:
                failed.append(f"{c['story']} scene {c['scene']}: {e}")
            print(f"  [{dev}] FAILED {c['story']} {name}: {e}", flush=True)
            traceback.print_exc()
            gc.collect()
            torch.cuda.empty_cache()
            continue
        took = time.time() - t2
        with done_lock:
            times.append(took)
            n_done = len(times) + len(failed)
            rate = (time.time() - t3) / n_done
            entry = {kk: c[kk] for kk in c if kk != "image"}
            entry.update({"file": name, "seconds_gpu": round(took)})
            manifest.setdefault(c["story"], []).append(entry)
            # written after every clip, so a session that dies part-way still returns what it made
            json.dump(manifest, open(os.path.join(OUT_ROOT, "clips_manifest.json"), "w"), indent=2)
        print(f"  [{dev}] saved {c['story']}/clips/{name}  ({took / 60:.1f} min, peak "
              f"{gb(torch.cuda.max_memory_allocated(k))}; ~{(len(clips) - n_done) * rate / 60:.0f} min left)",
              flush=True)


threads = [threading.Thread(target=worker, args=(k,)) for k in range(N_GPU)]
for th in threads:
    th.start()
for th in threads:
    th.join()

print(f"\n{sum(len(v) for v in manifest.values())}/{len(clips)} clips in "
      f"{(time.time() - t0) / 60:.1f} min on {N_GPU} GPU(s)"
      + (f", {sum(times) / len(times) / 60:.1f} min per clip per GPU" if times else ""))
if failed:
    print("Failed:", *failed, sep="\n  ")
    if not times:
        sys.exit("No clip was made - see the errors above")
