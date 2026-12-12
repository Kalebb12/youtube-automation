"""Scene stills -> short video clips with Wan2.2 I2V A14B on a Modal GPU (experimental).

Reads   images/<story>/scene_XX.png, scenes/<story>.json,
        images/<story>/clip_prompts.json (optional: {"22": "fire falls ...", "_style": "..."})
Writes  images/<story>/clips/scene_XX.mp4  (81 frames = 5 s at 16 fps)

    pip install modal && modal setup            # once: install + log in (browser)
    python modal_wan.py --setup                 # once: model -> Modal Volume as bf16 (~69 GB, CPU only)
    python modal_wan.py elijah_carmel --only 22 [--frames 81 --steps 4 --force]

Model: Wan-AI/Wan2.2-I2V-A14B-Diffusers (Apache 2.0) + lightx2v 4-step distill LoRAs (Apache 2.0), CFG 1.
Modal bills GPU per second; the Starter plan includes $30/month. Not read by assemble.py yet.
"""
import argparse, json, os, sys, time

import modal

REPO = "Wan-AI/Wan2.2-I2V-A14B-Diffusers"
LORA_REPO = "lightx2v/Wan2.2-Distill-Loras"
LORA_HIGH = "wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors"
LORA_LOW = "wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors"
ROOT = "/models"
BF16 = f"{ROOT}/wan22-i2v-a14b-bf16"
LORAS = f"{ROOT}/loras"
DEFAULT_STYLE = ("smooth natural motion, slow cinematic camera move, the art style, faces and colours stay "
                 "exactly as in the image")
NEGATIVE = "distorted faces, extra limbs, deformed hands, text, watermark, flicker, static frame, blurry"

app = modal.App("story-wan-clips")
vol = modal.Volume.from_name("wan22-models", create_if_missing=True)
image = (modal.Image.debian_slim(python_version="3.12")
         .apt_install("ffmpeg")
         .pip_install("torch", "diffusers", "transformers", "accelerate", "peft", "sentencepiece", "ftfy",
                      "imageio", "imageio-ffmpeg", "huggingface_hub", "pillow", "numpy"))


@app.function(image=image, volumes={ROOT: vol}, cpu=8, memory=48 * 1024, timeout=3 * 3600)
def setup():
    """Download the model once, save it as bf16 (vae stays fp32) to the Volume, plus the LoRAs."""
    import shutil, torch
    from huggingface_hub import hf_hub_download, snapshot_download
    os.makedirs(LORAS, exist_ok=True)
    for f in (LORA_HIGH, LORA_LOW):
        hf_hub_download(LORA_REPO, f, local_dir=LORAS)
    print("LoRAs ready", flush=True)
    if os.path.exists(f"{BF16}/model_index.json"):
        print("model already on the Volume"); vol.commit(); return
    raw = f"{ROOT}/raw"
    t = time.time()
    snapshot_download(REPO, local_dir=raw, allow_patterns=["*.json", "*.safetensors", "tokenizer/*", "scheduler/*"])
    print(f"downloaded fp32 model in {time.time() - t:.0f}s", flush=True)
    from diffusers import WanTransformer3DModel
    from transformers import UMT5EncoderModel
    os.makedirs(BF16, exist_ok=True)
    for sub in ("transformer", "transformer_2"):       # one at a time: ~30 GB RAM peak
        m = WanTransformer3DModel.from_pretrained(raw, subfolder=sub, torch_dtype=torch.bfloat16)
        m.save_pretrained(f"{BF16}/{sub}"); del m
        print(f"{sub} -> bf16", flush=True)
    m = UMT5EncoderModel.from_pretrained(raw, subfolder="text_encoder", torch_dtype=torch.bfloat16)
    m.save_pretrained(f"{BF16}/text_encoder"); del m
    for sub in ("vae", "tokenizer", "scheduler"):
        shutil.copytree(f"{raw}/{sub}", f"{BF16}/{sub}", dirs_exist_ok=True)
    shutil.copy(f"{raw}/model_index.json", BF16)
    shutil.rmtree(raw)
    vol.commit()
    print(f"model saved as bf16 in {time.time() - t:.0f}s")


@app.function(image=image, gpu=["H100", "A100-80GB"], volumes={ROOT: vol}, memory=32 * 1024, timeout=3600)
def render(jobs, width, height, frames, steps):
    """jobs: [{id, png (bytes), prompt, seed}] -> [{id, mp4 (bytes), seconds}]"""
    import io, tempfile, torch
    from PIL import Image, ImageOps
    from diffusers import AutoencoderKLWan, WanImageToVideoPipeline
    from diffusers.utils import export_to_video
    t = time.time()
    vae = AutoencoderKLWan.from_pretrained(BF16, subfolder="vae", torch_dtype=torch.float32)
    pipe = WanImageToVideoPipeline.from_pretrained(BF16, vae=vae, torch_dtype=torch.bfloat16)
    pipe.load_lora_weights(LORAS, weight_name=LORA_HIGH, adapter_name="lightx2v")
    pipe.load_lora_weights(LORAS, weight_name=LORA_LOW, adapter_name="lightx2v_2", load_into_transformer_2=True)
    # prompts first, then drop the 11 GB text encoder so both 28 GB experts + activations fit one 80 GB GPU
    pipe.text_encoder.to("cuda")
    with torch.no_grad():
        embeds = [pipe.encode_prompt(j["prompt"], do_classifier_free_guidance=False, max_sequence_length=512,
                                     device=torch.device("cuda"))[0] for j in jobs]
    pipe.text_encoder.to("cpu")
    pipe.register_modules(text_encoder=None)
    torch.cuda.empty_cache()
    for name in ("transformer", "transformer_2", "vae"):
        getattr(pipe, name).to("cuda")
    print(f"model loaded in {time.time() - t:.0f}s", flush=True)
    out = []
    for j, emb in zip(jobs, embeds):
        t = time.time()
        img = ImageOps.fit(Image.open(io.BytesIO(j["png"])).convert("RGB"), (width, height), Image.LANCZOS)
        video = pipe(image=img, prompt_embeds=emb, height=height, width=width, num_frames=frames,
                     num_inference_steps=steps, guidance_scale=1.0, guidance_scale_2=1.0,
                     generator=torch.Generator("cuda").manual_seed(j["seed"])).frames[0]
        with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
            export_to_video(video, f.name, fps=16)
            data = open(f.name, "rb").read()
        secs = time.time() - t
        print(f"scene {j['id']:02d}: {secs:.0f}s", flush=True)
        out.append({"id": j["id"], "mp4": data, "seconds": secs})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("story", nargs="?")
    ap.add_argument("--setup", action="store_true", help="one time: put the model on the Modal Volume")
    ap.add_argument("--only", help="scene ids, e.g. 13,22 (or 'all')")
    ap.add_argument("--frames", type=int, default=81, help="4n+1; 81 = 5 s at 16 fps")
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--seed", type=int, default=1234, help="clip seed = this + scene id")
    ap.add_argument("--force", action="store_true", help="redo clips that exist")
    a = ap.parse_args(argv)

    if a.setup:
        with modal.enable_output(), app.run():
            setup.remote()
        return
    if not a.story or not a.only:
        ap.error("give a story and --only (scene ids or 'all')")
    if a.frames % 4 != 1:
        ap.error("--frames must be 4n+1 (33, 49, 65, 81)")
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import common
    story_file = os.path.join(common.SCENES_DIR, f"{a.story}.json")
    story = json.load(open(story_file))
    channel = common.load_channel(story["channel"])
    fmt = story.get("format") or channel.get("format", "short")
    width, height = (480, 832) if fmt == "short" else (832, 480)
    d = os.path.join(common.IMAGES_DIR, a.story)
    pf = os.path.join(d, "clip_prompts.json")
    prompts = json.load(open(pf)) if os.path.exists(pf) else {}
    style = prompts.get("_style", DEFAULT_STYLE)
    wanted = None if a.only == "all" else {int(x) for x in a.only.split(",") if x.strip()}
    os.makedirs(os.path.join(d, "clips"), exist_ok=True)

    jobs = []
    for s in story["scenes"]:
        if wanted is not None and s["id"] not in wanted:
            continue
        png = os.path.join(d, f"scene_{s['id']:02d}.png")
        out = os.path.join(d, "clips", f"scene_{s['id']:02d}.mp4")
        if not os.path.exists(png):
            sys.exit(f"Missing image {png} - run python make_images.py {a.story} first")
        if os.path.exists(out) and not a.force:
            print(f"scene {s['id']:02d}: clip exists, skipped (--force to redo)"); continue
        own = prompts.get(str(s["id"]))
        if own:
            text = f"{own} {style}"
        else:
            fx = "; ".join(f"the {e['target']} moves ({e['type']})" for e in s.get("effects", []))
            text = f"{s['narration']} {fx + '. ' if fx else ''}{style}"
        jobs.append({"id": s["id"], "png": open(png, "rb").read(), "prompt": text, "seed": a.seed + s["id"]})
        print(f"scene {s['id']:02d}: {'own prompt' if own else 'narration'}: {text[:110]}")
    if not jobs:
        print("nothing to render"); return

    print(f"{len(jobs)} clip(s), {width}x{height}, {a.frames} frames, {a.steps} steps on a Modal H100 (A100-80GB if none free) ...", flush=True)
    t = time.time()
    with modal.enable_output(), app.run():
        results = render.remote(jobs, width, height, a.frames, a.steps)
    for r in results:
        out = os.path.join(d, "clips", f"scene_{r['id']:02d}.mp4")
        with open(out, "wb") as f:
            f.write(r["mp4"])
        print(f"scene {r['id']:02d}: {r['seconds']:.0f}s on the GPU -> {out}")
    print(f"done in {time.time() - t:.0f}s wall time (includes start-up and model load). "
          f"Cost: modal.com -> Usage.")


if __name__ == "__main__":
    main()
