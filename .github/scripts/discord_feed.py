"""Posts Planet Tomorrow patch notes, dev blog posts and YouTube videos to Discord.

Runs from .github/workflows/discord-feed.yml. Patch notes and blog posts are read
from this repo's own pages and posted in full as ordinary messages (full chat
width, normal text size): every section's heading, text and lists, with each
picture attached under the text before it and its caption just above it.
Videos come from the channel's public YouTube feed and post as playable links.

Each item is posted once; .github/discord-feed-state.json records what was posted
and the Discord message ids. When a page changes later, its messages are deleted
and posted again. If the state file is missing, everything that exists is marked
as seen without posting. REPOST_ALL=1 deletes every recorded post first and posts
the whole back catalogue again.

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
MSG_CHARS = 1900      # Discord allows 2000 characters per message
SUPPRESS_EMBEDS = 4   # message flag: no link previews under the text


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


def render(blocks, head):
    """Turns blocks into ordinary Discord messages, in reading order.

    Each message is {"content": markdown, "file": picture path or URL}. Text
    gathers into messages of up to MSG_CHARS characters; a picture is attached
    to the message holding the text just before it, with its caption as small
    print right above the picture."""
    messages, text = [], [head]
    pending = {}  # the picture waiting for its caption

    def body():
        return "".join(text).strip()

    def flush_text():
        if body():
            messages.append({"content": body()})
        text.clear()

    def flush_image():
        if not pending:
            return
        cap = f"\n-# {pending['caption']}" if pending.get("caption") else ""
        if len(body()) + len(cap) > MSG_CHARS:
            flush_text()
        messages.append({"content": (body() + cap).strip(), "file": pending["src"]})
        text.clear()
        pending.clear()

    def add(piece, sep):
        if len(body()) + len(sep) + len(piece) > MSG_CHARS:
            flush_text()
        while len(piece) > MSG_CHARS:  # one huge paragraph: cut it at a space
            cut = piece.rfind(" ", 0, MSG_CHARS)
            messages.append({"content": piece[:cut]})
            piece = piece[cut + 1:]
        text.append((sep if body() else "") + piece)

    last = None
    for b in blocks:
        kind = b[0]
        if kind == "figcaption":
            if pending and "caption" not in pending:
                pending["caption"] = b[2]
            continue
        flush_image()
        if kind in ("h2", "h3"):
            add(f"## {nice_heading(b[2])}", "\n\n")
        elif kind == "h4":
            add(f"### {nice_heading(b[2])}", "\n\n")
        elif kind == "p":
            add(b[2], "\n" if last in ("h2", "h3", "h4") else "\n\n")
        elif kind == "li":
            add("- " + b[2], "\n" if last in ("li", "h2", "h3", "h4") else "\n\n")
        elif kind == "img":
            pending["src"] = absolute(b[1])
        last = kind
    flush_image()
    flush_text()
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
        url = f"{SITE}/planettomorrow/patchnotes/#{aid}"
        title = " · ".join(x for x in (f"Build {version}" if version else "", name) if x)
        meta = " · ".join(x for x in ("Patch notes", date, f"[Read on the website](<{url}>)") if x)
        head = f"# {title}\n-# {meta}" + (f"\n\n{lead}" if lead else "")
        items.append((aid, render(rest, head)))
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
        meta = " · ".join(x for x in ("Dev blog", date, f"[Read on the website](<{SITE + href}>)") if x)
        items.append((href, render(rest, f"# {title}\n-# {meta}")))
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
        items.append((vid, [{"content": f"**New video: {title}**\n{url}", "embed": True}]))
    return items


FEEDS = {
    "patchnotes": ("DISCORD_WEBHOOK_PATCHNOTES", patch_notes),
    "blog": ("DISCORD_WEBHOOK_BLOG", blog_posts),
    "videos": ("DISCORD_WEBHOOK_VIDEOS", videos),
}


# ---------------------------------------------------------------- Discord

MIME = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".gif": "image/gif"}


def fingerprint(messages):
    return hashlib.sha1(json.dumps(messages, sort_keys=True).encode()).hexdigest()[:12]


def image_bytes(src):
    """A picture from this repo when the page links its own, else downloaded."""
    if src.startswith(SITE + "/"):
        local = ROOT / src[len(SITE) + 1:].split("?")[0]
        if local.exists():
            return local.read_bytes()
    req = urllib.request.Request(src, headers={"User-Agent": "planet-tomorrow-discord-feed"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def multipart(payload, name, data):
    boundary = "pt" + hashlib.sha1(data[:4096] + name.encode()).hexdigest()
    ext = os.path.splitext(name)[1].lower()
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
        f"Content-Type: application/json\r\n\r\n".encode() + json.dumps(payload).encode() + b"\r\n",
        f'--{boundary}\r\nContent-Disposition: form-data; name="files[0]"; filename="{name}"\r\n'
        f"Content-Type: {MIME.get(ext, 'application/octet-stream')}\r\n\r\n".encode() + data + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def call(url, method, body=None, ctype="application/json"):
    for _ in range(8):
        req = urllib.request.Request(url, data=body, method=method, headers={
            "Content-Type": ctype, "User-Agent": "planet-tomorrow-discord-feed"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
            time.sleep(1)
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            data = err.read()
            if err.code == 429:
                time.sleep(float(json.loads(data or b"{}").get("retry_after", 2)) + 0.5)
                continue
            if method == "DELETE" and err.code == 404:
                return {}
            raise RuntimeError(f"Discord {method} failed: {err.code} {data[:500]!r}") from err
    raise RuntimeError("Discord kept rate limiting")


def post(webhook, message):
    sep = "&" if "?" in webhook else "?"
    payload = {"content": message.get("content", ""), "username": "Planet Tomorrow",
               "allowed_mentions": {"parse": []}}
    if not message.get("embed"):  # videos keep their playable preview
        payload["flags"] = SUPPRESS_EMBEDS
    url = f"{webhook}{sep}wait=true"
    src = message.get("file")
    if src:
        name = os.path.basename(src.split("?")[0]) or "picture.png"
        payload["attachments"] = [{"id": 0, "filename": name}]
        body, ctype = multipart(payload, name, image_bytes(src))
        return call(url, "POST", body, ctype)["id"]
    return call(url, "POST", json.dumps(payload).encode())["id"]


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
            sizes = [len(m.get("content", "")) for m in messages]
            pics = sum(1 for m in messages if m.get("file"))
            print(f"{key} {item_id}: {len(messages)} messages, {pics} pictures, chars {sizes}")
            for m in messages:
                if len(m.get("content", "")) > 2000:
                    problems += 1
                    print("  over 2000 characters")
                if m.get("file"):
                    try:
                        size = len(image_bytes(m["file"]))
                    except Exception as err:
                        problems += 1
                        print(f"  missing picture {m['file']}: {err}")
                        continue
                    if size > 10 * 1024 * 1024:
                        problems += 1
                        print(f"  picture over 10 MB: {m['file']}")
    for key in ("patchnotes", "blog"):
        item = FEEDS[key][1]()[0]
        print(f"\nFirst {key} item in full:\n" + json.dumps(item, indent=1, ensure_ascii=False)[:5000])
    print(f"\n{problems} problems")
    sys.exit(1 if problems else 0)


def main():
    if os.environ.get("DRY_RUN"):
        dry_run()
    first_run = not STATE.exists()
    state = {} if first_run else json.loads(STATE.read_text(encoding="utf-8"))
    repost_all = bool(os.environ.get("REPOST_ALL"))
    for key, (secret, read) in FEEDS.items():
        seen = state.setdefault(key, [])
        posted = state.setdefault("messages", {}).setdefault(key, {})  # item -> {"ids": [...], "fp": ...}
        webhook = os.environ.get(secret, "").strip()
        if repost_all and webhook and not first_run:
            # Wipe this channel's posts; everything below then posts afresh.
            for item_id in list(posted):
                for mid in posted[item_id]["ids"]:
                    delete(webhook, mid)
                del posted[item_id]
                seen[:] = [i for i in seen if i != item_id]
                save(state)
            seen.clear()
            save(state)
            print(f"{key}: deleted every earlier post")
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
        if not webhook:
            print(f"{key}: {secret} is not set; skipped")
            continue
        # Pages edited since they were posted: replace their messages.
        for item_id, messages in reversed(items):  # oldest first
            rec = posted.get(item_id)
            if not rec or rec["fp"] == fingerprint(messages):
                continue
            for mid in rec["ids"]:
                delete(webhook, mid)
            rec["ids"] = []
            save(state)
            for msg in messages:
                rec["ids"].append(post(webhook, msg))
                save(state)
            rec["fp"] = fingerprint(messages)
            save(state)
            print(f"{key}: reposted {item_id} after a page edit")
        for item_id, messages in reversed(new):  # oldest first
            rec = posted[item_id] = {"ids": [], "fp": fingerprint(messages)}
            seen.append(item_id)
            for msg in messages:
                rec["ids"].append(post(webhook, msg))
                save(state)  # saved after every message, so a failure midway never double-posts
            print(f"{key}: posted {item_id} ({len(rec['ids'])} messages)")
        if not new:
            print(f"{key}: nothing new")


if __name__ == "__main__":
    main()
