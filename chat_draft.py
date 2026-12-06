"""
Runs ON YOUR LAPTOP. Draft a story with ANY chat LLM (ChatGPT, Claude.ai, Gemini app, DeepSeek, ...)
by copy and paste - no API key needed. Same prompt, same checks and same scenes/<id>.json as script.py.

Usage:
    # 1. write the prompt (channel rules + passage + the exact JSON shape) -> prompts/<name>.prompt.md
    python chat_draft.py prompt --channel bible --passage "Genesis 37:12-24" --brief "Joseph part 2: the pit" \
        [--id joseph_part2] [--continue-from joseph_part1] [--scenes 12] [--source-file notes.txt]
    # 2. paste prompts/<name>.prompt.md into the chat, save its JSON reply (e.g. answer.json)
    # 3. check the reply and save it as a draft story
    python chat_draft.py import <name> answer.json      # or pipe it:  xclip -o | python chat_draft.py import <name>
       -> valid:   scenes/<id>.json ("status": "draft")
       -> invalid: the problems are listed and written to prompts/<name>.fix.md - paste that into the
                   SAME chat, save the new reply, import again.

<name> is the --id if given, else a slug of the brief. prompts/ is gitignored (it holds channel content).
The picture critic (script.py's second LLM pass) does not run here - check each image_prompt
against its narration yourself before approving. Never approves: read it, then set "status": "approved".
"""
import argparse, json, os, re, sys

from common import SCENES_DIR, add_cta, channel_names, load_channel
from script import (SCHEMA, SECONDS_PER_SCENE, WORDS_PER_SECOND, build_prompt, draft_problems, fetch_passage,
                    slugify, to_story)

PROMPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")


def job_paths(name):
    base = os.path.join(PROMPTS_DIR, name)
    return base + ".job.json", base + ".prompt.md", base + ".fix.md"


def output_rules():
    return ("OUTPUT: reply with ONE JSON object and nothing else - no prose before or after, no code fence, "
            "no comments. It must match this JSON schema exactly (every required field present, camera and "
            "angle taken from their enum lists word for word):\n" + json.dumps(SCHEMA, indent=1))


def cmd_prompt(args):
    channel = load_channel(args.channel)
    previous = None
    if args.continue_from:
        path = os.path.join(SCENES_DIR, f"{args.continue_from}.json")
        if not os.path.exists(path):
            sys.exit(f"--continue-from: no such story scenes/{args.continue_from}.json")
        previous = json.load(open(path, encoding="utf-8"))
        if previous.get("channel") != channel["name"]:
            sys.exit(f"--continue-from: {args.continue_from} is on channel '{previous.get('channel')}'")
    source, label, text, translation = {"brief": args.brief}, None, None, None
    if args.passage:
        translation = channel.get("passage_translation", "kjv")
        label, text = fetch_passage(args.passage, translation)
        source.update(passage=label, translation=translation.upper())
        print(f"Fetched {label} ({translation.upper()}, {len(text.splitlines())} verses)")
    if args.source_file:
        extra = open(args.source_file, encoding="utf-8").read().strip()
        label = f"{label} + {os.path.basename(args.source_file)}" if label else os.path.basename(args.source_file)
        text = f"{text}\n\n{extra}" if text else extra
        source["file"] = os.path.basename(args.source_file)

    target = int(channel.get("target_duration_s", 55))
    n_scenes = args.scenes or max(3, round(target / SECONDS_PER_SCENE))
    word_budget = int(target * WORDS_PER_SECOND * 0.9)
    system, user = build_prompt(channel, args.brief, label, text, n_scenes, word_budget, translation, previous)

    name = args.id or slugify(args.brief) or "story"
    job_path, prompt_path, _ = job_paths(name)
    os.makedirs(PROMPTS_DIR, exist_ok=True)
    with open(prompt_path, "w", encoding="utf-8") as f:
        f.write(f"{system}\n\n{output_rules()}\n\n---\n\n{user}\n")
    job = {"channel": channel["name"], "id": args.id, "source": source, "source_text": text,
           "check_quotes": bool(args.passage), "previous": args.continue_from,
           "n_scenes": n_scenes, "word_budget": word_budget}
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, indent=2, ensure_ascii=False)
    print(f"Wrote {prompt_path}  ({n_scenes} scenes, ~{word_budget} words)")
    print(f"Paste it into any chat LLM, save the JSON reply, then:\n"
          f"  python chat_draft.py import {name} answer.json")


def parse_reply(text):
    """The chat's reply as JSON: tolerates a code fence or a sentence around the object."""
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        i, j = text.find("{"), text.rfind("}")
        if 0 <= i < j:
            try:
                return json.loads(text[i:j + 1])
            except ValueError as e:
                sys.exit(f"The reply isn't valid JSON ({e}). Ask the chat for the JSON object only.")
        sys.exit("No JSON object found in the reply.")


def cmd_import(args):
    job_path, _, fix_path = job_paths(args.name)
    if not os.path.exists(job_path):
        sys.exit(f"No prompt job '{args.name}' - run `python chat_draft.py prompt ...` first "
                 f"(known: {', '.join(sorted(f[:-9] for f in os.listdir(PROMPTS_DIR) if f.endswith('.job.json'))) if os.path.isdir(PROMPTS_DIR) else 'none'})")
    job = json.load(open(job_path, encoding="utf-8"))
    reply = open(args.answer, encoding="utf-8").read() if args.answer else sys.stdin.read()
    raw = parse_reply(reply)
    if not isinstance(raw, dict):
        sys.exit("The reply must be one JSON object.")
    channel = load_channel(job["channel"])
    previous = None
    if job.get("previous"):
        previous = json.load(open(os.path.join(SCENES_DIR, f"{job['previous']}.json"), encoding="utf-8"))

    sid = args.id or job.get("id") or slugify(raw.get("title", "")) or "story"
    story = to_story(raw, sid, channel, job["source"], previous)
    add_cta(story, channel)
    errs = draft_problems(story, raw, channel, previous, job["source_text"] if job["check_quotes"] else None,
                          job["n_scenes"], job["word_budget"])
    if errs:
        with open(fix_path, "w", encoding="utf-8") as f:
            f.write("YOUR PREVIOUS ANSWER HAD THESE PROBLEMS. Revise THAT answer: keep everything that was "
                    "fine, change only what fixes these, and reply with the whole corrected JSON object only.\n"
                    + "\n".join(f"- {e}" for e in errs) + "\n")
        print(f"{len(errs)} problem(s) - not saved:")
        for e in errs:
            print(f"  - {e}")
        sys.exit(f"\nPaste {fix_path} into the same chat, save the new reply, and import again.")

    out = os.path.join(SCENES_DIR, f"{sid}.json")
    if os.path.exists(out) and json.load(open(out, encoding="utf-8")).get("status") == "approved" and not args.force:
        sys.exit(f"scenes/{sid}.json is APPROVED - not overwriting it. Use --force, or --id <new id>.")
    os.makedirs(SCENES_DIR, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(story, f, indent=2, ensure_ascii=False)
        f.write("\n")
    if os.path.exists(fix_path):
        os.remove(fix_path)
    words = sum(len(s["narration"].split()) for s in story["scenes"])
    print(f"Wrote {out}  (DRAFT)")
    print(f"  \"{story['title']}\" - {len(story['scenes'])} scenes, {words} words "
          f"(~{words / WORDS_PER_SECOND:.0f}s spoken); characters: {', '.join(story['characters'])}")
    print("Next: read it against the source (the picture critic didn't run - check each image_prompt "
          "against its narration), edit, then set \"status\": \"approved\".")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prompt", help="write a paste-ready prompt to prompts/<name>.prompt.md")
    p.add_argument("--channel", required=True, choices=channel_names())
    p.add_argument("--brief", required=True, help="what the video is about / angle / part number")
    p.add_argument("--passage", help='Bible passage to retell, e.g. "Genesis 37:1-11"')
    p.add_argument("--source-file", help="text file the story must be based on")
    p.add_argument("--id", help="story id (default: from the title in the reply); also names the prompt")
    p.add_argument("--continue-from", metavar="STORY", help="previous episode's id (reuse its characters)")
    p.add_argument("--scenes", type=int, help="number of scenes (default: from target duration)")
    i = sub.add_parser("import", help="check the chat's JSON reply and save scenes/<id>.json as a draft")
    i.add_argument("name", help="the prompt name printed by `prompt`")
    i.add_argument("answer", nargs="?", help="file with the reply (default: read stdin)")
    i.add_argument("--id", help="story id (overrides the prompt's --id / the title)")
    i.add_argument("--force", action="store_true", help="overwrite even an approved story")
    args = ap.parse_args(argv)
    (cmd_prompt if args.cmd == "prompt" else cmd_import)(args)


if __name__ == "__main__":
    main()
