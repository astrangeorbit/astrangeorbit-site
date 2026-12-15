"""Posts Planet Tomorrow patch notes, dev blog posts and YouTube videos to Discord.

Runs from .github/workflows/discord-feed.yml. Patch notes and blog posts are read
from this repo's own pages and posted in full: every section's heading, text,
lists and pictures, as Discord embeds (split over several messages when long).
Videos come from the channel's public YouTube feed and post as playable links.

Each item is posted once; .github/discord-feed-state.json records what was posted
and the Discord message ids. When a page's text changes later, its messages are
edited in place (or reposted if the number of messages changed).
If the state file is missing, everything that exists is marked as seen without
posting.

Webhook URLs come from the environment (repo secrets), one per channel:
  DISCORD_WEBHOOK_PATCHNOTES, DISCORD_WEBHOOK_BLOG, DISCORD_WEBHOOK_VIDEOS
A feed whose secret is missing is skipped and its items stay unposted.
"""
import hashlib
import json
import os
import re
import string
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

SITE = "https://astrangeorbit.com"
ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".github" / "discord-feed-state.json"
YOUTUBE_FEED = "https://www.youtube.com/feeds/videos.xml?channel_id=UC-1zHajFEuebpCgBQf8civA"
ORANGE = 0xD95D24  # the Breacher's burnt orange
TEAL = 0x1F6E7A

DESC_MAX = 3900       # Discord allows 4096 per embed description
MSG_CHARS = 5800      # and 6000 across all embeds of one message
MSG_EMBEDS = 10       # and 10 embeds per message


# ---------------------------------------------------------------- page reading

class Blocks(HTMLParser):
    """Flattens an HTML fragment into blocks in reading order:
    (tag, class, text) for headings, paragraphs, list items and captions,
    ("img", src, alt) for pictures. Inline bold, italics and links become
    Discord markdown."""

    TEXT = {"h1", "h2", "h3", "h4", "p", "li", "figcaption"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.cur, self.links = [], None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.TEXT and self.cur is None:
            self.cur = [tag, a.get("class") or "", ""]
        elif tag == "img":
            self.blocks.append(("img", a.get("src", ""), a.get("alt", "")))
        elif self.cur is not None:
            if tag in ("strong", "b"):
                self.cur[2] += "**"
            elif tag in ("em", "i"):
                self.cur[2] += "*"
            elif tag == "br":
                self.cur[2] += "\n"
            elif tag == "a":
                self.links.append(a.get("href", ""))
                self.cur[2] += "["

    def handle_endtag(self, tag):
        if self.cur is None:
            return
        if tag in ("strong", "b"):
            self.cur[2] += "**"
        elif tag in ("em", "i"):
            self.cur[2] += "*"
        elif tag == "a" and self.links:
            href = self.links.pop()
            if href.startswith("/"):
                href = SITE + href
            self.cur[2] += f"]({href})" if href else "]"
        elif tag == self.cur[0]:
            text = re.sub(r"[ \t\r\n]+", " ", self.cur[2]).strip()
            if text:
                self.blocks.append((self.cur[0], self.cur[1], text))
            self.cur = None

    def handle_data(self, data):
        if self.cur is not None:
            self.cur[2] += data


def read_blocks(fragment):
    p = Blocks()
    p.feed(fragment)
    return p.blocks


def absolute(src):
    return SITE + src if src.startswith("/") else src


def nice_heading(text):
    return string.capwords(text) if text.isupper() else text


def embed_size(e):
    return (len(e.get("title", "")) + len(e.get("description", ""))
            + len(e.get("footer", {}).get("text", "")))


def render(blocks, first, color):
    """Turns blocks into a list of embeds; `first` is the opening embed."""
    embeds = [first]
    state = {"h4": False}

    def new(**kw):
        e = dict(color=color, **kw)
        embeds.append(e)
        state["h4"] = False
        return e

    def add_text(text, sep):
        e = embeds[-1]
        # Text after a picture would show above it, so it starts a new card.
        if "image" in e or len(e.get("description", "")) + len(text) + 2 > DESC_MAX:
            e = new()
        e["description"] = (e["description"] + sep + text) if e.get("description") else text

    for b in blocks:
        kind = b[0]
        if kind in ("h2", "h3"):
            new(title=nice_heading(b[2])[:250])
        elif kind == "h4":
            line = f"**{nice_heading(b[2])}**"
            if state["h4"] and "image" not in embeds[-1]:
                add_text(line, "\n\n")
            else:
                new(description=line)
                state["h4"] = True
        elif kind == "p":
            add_text(b[2], "\n\n")
        elif kind == "li":
            add_text("• " + b[2], "\n")
        elif kind == "img":
            e = embeds[-1]
            if "image" in e:
                e = new()
            e["image"] = {"url": absolute(b[1])}
        elif kind == "figcaption":
            e = embeds[-1]
            if "image" in e and "footer" not in e:
                e["footer"] = {"text": b[2][:2000]}
    return [e for e in embeds if e.get("title") or e.get("description") or e.get("image")]


def pack(content, embeds):
    """Splits embeds over as many messages as Discord's limits need."""
    messages, cur, size = [], [], 0
    for e in embeds:
        s = embed_size(e)
        if cur and (len(cur) >= MSG_EMBEDS or size + s > MSG_CHARS):
            messages.append({"embeds": cur})
            cur, size = [], 0
        cur.append(e)
        size += s
    if cur:
        messages.append({"embeds": cur})
    messages[0]["content"] = content
    return messages


def patch_notes():
    page = (ROOT / "planettomorrow/patchnotes/index.html").read_text(encoding="utf-8")
    items = []
    for m in re.finditer(r'<article class="notes" id="([^"]+)">(.*?)</article>', page, re.S):
        aid, body = m.group(1), m.group(2)
        blocks = read_blocks(body)
        build = next((b[2] for b in blocks if b[0] == "p" and "build" in b[1]), "")
        name = next((nice_heading(b[2]) for b in blocks if b[0] == "h2"), "")
        lead = next((b[2] for b in blocks if b[0] == "p" and "lead" in b[1]), "")
        version = re.search(r"Build\s+([\d.]+)", build)
        version = version.group(1) if version else ""
        date = build.split("·", 1)[1].strip() if "·" in build else ""
        rest = [b for b in blocks
                if not (b[0] == "h2" or (b[0] == "p" and ("build" in b[1] or "lead" in b[1])))]
        first = {
            "title": " · ".join(x for x in (f"Build {version}" if version else "", name) if x),
            "url": f"{SITE}/planettomorrow/patchnotes/#{aid}",
            "description": lead,
            "color": ORANGE,
        }
        head = f"## Patch notes · Build {version}" if version else "## New patch notes"
        if date:
            head += f"\n{date}"
        items.append((aid, pack(head, render(rest, first, ORANGE))))
    return items


def blog_posts():
    index = (ROOT / "planettomorrow/blog/index.html").read_text(encoding="utf-8")
    items = []
    for m in re.finditer(r'<li>\s*<a href="(/planettomorrow/blog/[^"]+/)">(.*?)</a>\s*</li>', index, re.S):
        href = m.group(1)
        page_file = ROOT / href.strip("/") / "index.html"
        if not page_file.exists():
            continue
        page = page_file.read_text(encoding="utf-8")
        art = re.search(r'<article class="post">(.*?)</article>', page, re.S)
        if not art:
            continue
        blocks = read_blocks(art.group(1))
        title = next((b[2] for b in blocks if b[0] == "h1"), "")
        meta = next((b[2] for b in blocks if b[0] == "p" and "post-meta" in b[1]), "")
        date = meta.split("·", 1)[1].strip() if "·" in meta else ""
        rest = [b for b in blocks if not (b[0] == "h1" or (b[0] == "p" and "post-meta" in b[1]))]
        first = {"title": title, "url": SITE + href, "color": TEAL}
        head = f"## Dev blog · {title}" + (f"\n{date}" if date else "")
        items.append((href, pack(head, render(rest, first, TEAL))))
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
        items.append((vid, [{"content": f"**New video: {title}**\n{url}"}]))
    return items


FEEDS = {
    "patchnotes": ("DISCORD_WEBHOOK_PATCHNOTES", patch_notes),
    "blog": ("DISCORD_WEBHOOK_BLOG", blog_posts),
    "videos": ("DISCORD_WEBHOOK_VIDEOS", videos),
}


# ---------------------------------------------------------------- Discord

def fingerprint(messages):
    return hashlib.sha1(json.dumps(messages, sort_keys=True).encode()).hexdigest()[:12]


def call(url, method, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    for _ in range(5):
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Content-Type": "application/json", "User-Agent": "planet-tomorrow-discord-feed"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            time.sleep(1)
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            body = err.read()
            if err.code == 429:
                time.sleep(float(json.loads(body or b"{}").get("retry_after", 2)) + 0.5)
                continue
            if method == "DELETE" and err.code == 404:
                return {}
            raise RuntimeError(f"Discord {method} failed: {err.code} {body[:500]!r}") from err
    raise RuntimeError("Discord kept rate limiting")


def post(webhook, message):
    sep = "&" if "?" in webhook else "?"
    payload = dict(message, username="Planet Tomorrow", allowed_mentions={"parse": []})
    return call(f"{webhook}{sep}wait=true", "POST", payload)["id"]


def edit(webhook, message_id, message):
    payload = {"content": "", "embeds": []}
    payload.update(message)
    payload["allowed_mentions"] = {"parse": []}
    call(f"{webhook}/messages/{message_id}", "PATCH", payload)


def delete(webhook, message_id):
    call(f"{webhook}/messages/{message_id}", "DELETE")


# ---------------------------------------------------------------- main

def save(state):
    STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def dry_run():
    """Prints every item's messages and checks them against Discord's limits."""
    problems = 0
    for key, (_, read) in FEEDS.items():
        for item_id, messages in read():
            sizes = [sum(embed_size(e) for e in m.get("embeds", [])) for m in messages]
            embeds = sum(len(m.get("embeds", [])) for m in messages)
            print(f"{key} {item_id}: {len(messages)} messages, {embeds} embeds, chars per message {sizes}")
            for m in messages:
                bad = (len(m.get("embeds", [])) > 10 or sum(embed_size(e) for e in m.get("embeds", [])) > 6000
                       or any(len(e.get("description", "")) > 4096 or len(e.get("title", "")) > 256
                              for e in m.get("embeds", [])) or len(m.get("content", "")) > 2000)
                problems += bad
    first = FEEDS["patchnotes"][1]()[0]
    print("\nFirst patch notes item in full:\n" + json.dumps(first, indent=1, ensure_ascii=False)[:6000])
    blog = FEEDS["blog"][1]()[0]
    print("\nFirst blog item in full:\n" + json.dumps(blog, indent=1, ensure_ascii=False)[:4000])
    print(f"\n{problems} messages over Discord's limits")
    sys.exit(1 if problems else 0)


def main():
    if os.environ.get("DRY_RUN"):
        dry_run()
    first_run = not STATE.exists()
    state = {} if first_run else json.loads(STATE.read_text(encoding="utf-8"))
    for key, (secret, read) in FEEDS.items():
        seen = state.setdefault(key, [])
        posted = state.setdefault("messages", {}).setdefault(key, {})  # item -> {"ids": [...], "fp": ...}
        try:
            items = read()
        except Exception as err:  # one broken feed must not stop the others
            print(f"{key}: could not read ({err})", file=sys.stderr)
            continue
        new = [(i, m) for i, m in items if i not in seen]
        if first_run:
            seen.extend(i for i, _ in new)
            save(state)
            print(f"{key}: seeded {len(new)} existing items")
            continue
        webhook = os.environ.get(secret, "").strip()
        if not webhook:
            print(f"{key}: {secret} is not set; skipped")
            continue
        # Pages edited since they were posted: update their messages.
        for item_id, messages in items:
            rec = posted.get(item_id)
            if not rec or rec["fp"] == fingerprint(messages):
                continue
            if len(rec["ids"]) == len(messages):
                for mid, msg in zip(rec["ids"], messages):
                    edit(webhook, mid, msg)
            else:
                for mid in rec["ids"]:
                    delete(webhook, mid)
                rec["ids"] = [post(webhook, msg) for msg in messages]
            rec["fp"] = fingerprint(messages)
            save(state)
            print(f"{key}: updated {item_id}")
        for item_id, messages in reversed(new):  # oldest first
            ids = [post(webhook, msg) for msg in messages]
            posted[item_id] = {"ids": ids, "fp": fingerprint(messages)}
            seen.append(item_id)
            save(state)  # saved after every item, so a failure midway never double-posts
            print(f"{key}: posted {item_id} ({len(ids)} messages)")
        if not new:
            print(f"{key}: nothing new")


if __name__ == "__main__":
    main()
