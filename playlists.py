"""
Runs ON YOUR LAPTOP. The channel's playlists (profile "playlists": series viewers watch one after another):
which stories are in each, and which ideas are lined up for it.

    python playlists.py                         # every channel's playlists, stories and queued ideas
    python playlists.py --channel bible
    python playlists.py add hidden_jabez dark   # put an existing story in a playlist (sets its "playlist")
    python playlists.py remove hidden_jabez

A story joins a playlist when it is drafted (script.py init --playlist, or an idea's playlist column; an angle
type a playlist owns - myth_bust -> myths - joins by itself). Its closing line is then the playlist's own "cta"
("Subscribe for more myths you were taught."). `add` only sets the field: an already-written story keeps the
ending it has, so the note it prints says what to change by hand. Upload (not built yet) will read the field.
"""
import argparse, json, os, sys
from common import SCENES_DIR, _norm, channel_names, load_channel, playlist_of, story_cta


def stories(channel_name):
    out = []
    for f in sorted(os.listdir(SCENES_DIR)) if os.path.isdir(SCENES_DIR) else []:
        if f.endswith(".json"):
            try:
                s = json.load(open(os.path.join(SCENES_DIR, f)))
            except (OSError, json.JSONDecodeError):
                continue
            if s.get("channel") == channel_name:
                out.append(s)
    return out


def show(channel):
    import ideas
    lists = channel.get("playlists") or []
    if not lists:
        print(f"{channel['name']}: no playlists in channels/{channel['name']}.json")
        return
    all_stories, rows = stories(channel["name"]), ideas.load_ideas(channel["name"])
    for p in lists:
        mine = [s for s in all_stories if s.get("playlist") == p["id"]]
        owns = f"  (every {', '.join(p['angle_types'])} story)" if p.get("angle_types") else ""
        print(f"\n{channel['name']} / {p['id']}: \"{p['title']}\"{owns}\n  closing line: {story_cta(channel, p['id'])}")
        for s in mine:
            print(f"  {s.get('status', '?'):8} {s['story']:28} {s.get('title', '')}")
        if not mine:
            print("  (no stories yet)")
        queued = [r for r in rows if r.get("playlist") == p["id"]]
        if queued:
            print("  ideas: " + "; ".join(f"#{r['num']} {r['title']}" for r in queued))


def set_playlist(sid, pid):
    path = os.path.join(SCENES_DIR, f"{sid}.json")
    if not os.path.exists(path):
        sys.exit(f"No such story: scenes/{sid}.json")
    story = json.load(open(path))
    channel = load_channel(story["channel"])
    if pid and not playlist_of(channel, pid):
        sys.exit(f"'{pid}' isn't a playlist of {channel['name']} "
                 f"({', '.join(p['id'] for p in channel.get('playlists') or []) or 'none'})")
    if pid:
        story["playlist"] = pid
    else:
        story.pop("playlist", None)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(story, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"scenes/{sid}.json: playlist = {pid or '(none)'}")
    want = story_cta(channel, pid)
    last = (story.get("scenes") or [{}])[-1].get("narration", "")
    if want and not _norm(last).endswith(_norm(want)):
        print(f"NOTE: its last line doesn't end with \"{want}\" - change the last scene's narration (and its last "
              f"segment) by hand if you want it to; then re-run voice.py and assemble.py.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", nargs="?", choices=["list", "add", "remove"], default="list")
    ap.add_argument("story", nargs="?")
    ap.add_argument("playlist", nargs="?")
    ap.add_argument("--channel")
    a = ap.parse_args()
    if a.cmd == "add":
        if not (a.story and a.playlist):
            sys.exit("usage: python playlists.py add <story> <playlist>")
        return set_playlist(a.story, a.playlist)
    if a.cmd == "remove":
        if not a.story:
            sys.exit("usage: python playlists.py remove <story>")
        return set_playlist(a.story, None)
    for name in [a.channel] if a.channel else channel_names():
        show(load_channel(name))


if __name__ == "__main__":
    main()
