"""Posts new Planet Tomorrow patch notes, dev blog posts and YouTube videos to Discord.

Runs from .github/workflows/discord-feed.yml. Patch notes and blog posts are read
from this repo's own pages; videos from the channel's public YouTube feed. Each
item is posted once: ids already posted live in .github/discord-feed-state.json.
On the very first run (no state file) everything that exists is marked as seen
without posting, so the channels don't get flooded with the back catalogue.

Webhook URLs come from the environment (repo secrets), one per channel:
  DISCORD_WEBHOOK_PATCHNOTES, DISCORD_WEBHOOK_BLOG, DISCORD_WEBHOOK_VIDEOS
A feed whose secret is missing is skipped and its items stay unposted.
"""
import html
import json
import os
import re
import string
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SITE = "https://astrangeorbit.com"
ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".github" / "discord-feed-state.json"
YOUTUBE_FEED = "https://www.youtube.com/feeds/videos.xml?channel_id=UC-1zHajFEuebpCgBQf8civA"
ORANGE = 0xD95D24  # the Breacher's burnt orange
TEAL = 0x1F6E7A


def clean(text):
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def patch_notes():
    page = (ROOT / "planettomorrow/patchnotes/index.html").read_text(encoding="utf-8")
    items = []
    for m in re.finditer(r'<article class="notes" id="([^"]+)">(.*?)</article>', page, re.S):
        aid, body = m.group(1), m.group(2)
        build = re.search(r'<p class="build">(.*?)</p>', body, re.S)
        title = re.search(r"<h2>(.*?)</h2>", body, re.S)
        lead = re.search(r'<p class="lead">(.*?)</p>', body, re.S)
        img = re.search(r'<img src="([^"]+)"', body)
        build_text = clean(build.group(1)) if build else ""
        embed = {
            "title": string.capwords(clean(title.group(1))) if title else build_text,
            "url": f"{SITE}/planettomorrow/patchnotes/#{aid}",
            "description": clean(lead.group(1)) if lead else "",
            "color": ORANGE,
            "footer": {"text": build_text},
        }
        if img:
            embed["image"] = {"url": SITE + img.group(1) if img.group(1).startswith("/") else img.group(1)}
        items.append((aid, {"content": "**New patch notes**", "embeds": [embed]}))
    return items


def blog_posts():
    page = (ROOT / "planettomorrow/blog/index.html").read_text(encoding="utf-8")
    items = []
    for m in re.finditer(r'<li>\s*<a href="([^"]+)">(.*?)</a>\s*</li>', page, re.S):
        href, body = m.group(1), m.group(2)
        name = re.search(r'<span class="post-name">(.*?)</span>', body, re.S)
        summary = re.search(r'<span class="post-summary">(.*?)</span>', body, re.S)
        date = re.search(r'<span class="post-date">(.*?)</span>', body, re.S)
        if not name:
            continue
        embed = {
            "title": clean(name.group(1)),
            "url": SITE + href,
            "description": clean(summary.group(1)) if summary else "",
            "color": TEAL,
            "footer": {"text": "Developer Blog" + (f" · {clean(date.group(1))}" if date else "")},
        }
        items.append((href, {"content": "**New dev blog post**", "embeds": [embed]}))
    return items


def videos():
    req = urllib.request.Request(YOUTUBE_FEED, headers={"User-Agent": "planet-tomorrow-discord-feed"})
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read())
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    items = []
    for e in root.findall("a:entry", ns):
        vid = e.findtext("yt:videoId", namespaces=ns)
        title = e.findtext("a:title", namespaces=ns)
        link = e.find("a:link", ns)
        url = link.get("href") if link is not None else f"https://www.youtube.com/watch?v={vid}"
        # A bare link makes Discord show its own playable video embed.
        items.append((vid, {"content": f"**New video: {title}**\n{url}"}))
    return items


FEEDS = {
    "patchnotes": ("DISCORD_WEBHOOK_PATCHNOTES", patch_notes),
    "blog": ("DISCORD_WEBHOOK_BLOG", blog_posts),
    "videos": ("DISCORD_WEBHOOK_VIDEOS", videos),
}


def post(webhook, payload):
    payload = dict(payload, username="Planet Tomorrow", allowed_mentions={"parse": []})
    data = json.dumps(payload).encode()
    for _ in range(3):
        req = urllib.request.Request(webhook, data=data, headers={
            "Content-Type": "application/json", "User-Agent": "planet-tomorrow-discord-feed"})
        try:
            urllib.request.urlopen(req, timeout=30).close()
            time.sleep(1)
            return
        except urllib.error.HTTPError as err:
            if err.code == 429:
                time.sleep(float(json.loads(err.read() or b"{}").get("retry_after", 2)))
                continue
            raise


def main():
    first_run = not STATE.exists()
    state = {} if first_run else json.loads(STATE.read_text(encoding="utf-8"))
    changed = False
    for key, (secret, read) in FEEDS.items():
        seen = state.setdefault(key, [])
        try:
            items = read()
        except Exception as err:  # one broken feed must not stop the others
            print(f"{key}: could not read ({err})", file=sys.stderr)
            continue
        new = [(i, p) for i, p in items if i not in seen]
        if not new:
            print(f"{key}: nothing new")
            continue
        webhook = os.environ.get(secret, "").strip()
        if first_run or not seen:
            # First sight of this feed: mark the back catalogue as seen, post nothing.
            seen.extend(i for i, _ in new)
            changed = True
            print(f"{key}: seeded {len(new)} existing items")
            continue
        if not webhook:
            print(f"{key}: {len(new)} new, but {secret} is not set; skipped")
            continue
        for item_id, payload in reversed(new):  # oldest first
            post(webhook, payload)
            seen.append(item_id)
            changed = True
            print(f"{key}: posted {item_id}")
    if changed:
        STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
