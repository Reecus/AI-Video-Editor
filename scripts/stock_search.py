"""Stock b-roll from Pixabay for the plan's b-roll opportunities (talking-vlog skill).

    python scripts/stock_search.py search "<query>" [--images] [--orientation portrait|landscape] [--n 8]
    python scripts/stock_search.py get <id> --job <name> --as W1 [--images] [--for 3840x2160]

`search` prints the results (id, size, length, tags, author, page) and writes a contact sheet of their
thumbnails to cache/stock/_search/<query>.png to look at. `get` downloads one result into
cache/stock/<job>/<W id>_pixabay_<id>.<ext> (the rendition closest above the timeline size: the best the
source has without downloading more than needed) and adds its credit line to cache/stock/<job>/credits.txt,
which `vedit deliver` puts in the post text with the music credits.

Pixabay content is free for commercial use without attribution (Pixabay Content License); a credit is
given anyway. The API key is read from PIXABAY_API_KEY (environment or the project's .env, git-ignored).
Only the query words are sent. Downloads only after the user approved the opportunity and the pick.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from vedit import project  # noqa: E402

API = "https://pixabay.com/api/"
UA = "vedit-stock/1.0"
CREDITS = "credits.txt"


def api_key() -> str:
    key = os.environ.get("PIXABAY_API_KEY")
    env = ROOT / ".env"
    if not key and env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() == "PIXABAY_API_KEY":
                key = v.strip().strip('"')
    if not key:
        raise SystemExit("no PIXABAY_API_KEY (environment or .env)")
    return key


def _get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def search(query: str, images: bool = False, orientation: str | None = None, n: int = 8) -> list[dict]:
    params = {"key": api_key(), "q": query[:100], "per_page": max(3, min(n, 50)), "safesearch": "true"}
    if images:
        params["image_type"] = "photo"
        if orientation:
            params["orientation"] = "vertical" if orientation == "portrait" else "horizontal"
    url = (API + ("" if images else "videos/")) + "?" + urllib.parse.urlencode(params)
    hits = json.loads(_get(url)).get("hits", [])
    out = []
    for h in hits:
        if images:
            w, hgt = h.get("imageWidth"), h.get("imageHeight")
            thumb = h.get("previewURL") or h.get("webformatURL")
            files = {}
            dur = 0
        else:
            files = {k: v for k, v in (h.get("videos") or {}).items() if v.get("url")}
            big = max(files.values(), key=lambda v: v.get("width", 0) * v.get("height", 0), default={})
            w, hgt = big.get("width"), big.get("height")
            thumb = (files.get("tiny") or {}).get("thumbnail") or (files.get("small") or {}).get("thumbnail")
            dur = h.get("duration", 0)
        if orientation and not images and w and hgt and (hgt > w) != (orientation == "portrait"):
            note = "other orientation"
        else:
            note = ""
        out.append({"id": h["id"], "width": w, "height": hgt, "duration": dur, "tags": h.get("tags", ""),
                    "user": h.get("user", ""), "page": h.get("pageURL", ""), "thumb": thumb, "files": files,
                    "note": note})
    return out


def contact_sheet(results: list[dict], out: Path) -> Path | None:
    from PIL import Image, ImageDraw

    thumbs = []
    for r in results:
        if not r.get("thumb"):
            continue
        try:
            im = Image.open(io.BytesIO(_get(r["thumb"], 30))).convert("RGB")
        except Exception:  # noqa: BLE001 - a missing thumbnail is left out
            continue
        im.thumbnail((320, 320))
        thumbs.append((r["id"], im))
    if not thumbs:
        return None
    cols = min(4, len(thumbs))
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * 330, rows * 350), (20, 20, 20))
    d = ImageDraw.Draw(sheet)
    for i, (rid, im) in enumerate(thumbs):
        x, y = (i % cols) * 330 + 5, (i // cols) * 350 + 5
        sheet.paste(im, (x, y))
        d.text((x, y + 325), str(rid), fill=(255, 212, 0))
    out = project.check_writable(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out


def pick_file(files: dict, want: tuple[int, int] | None) -> dict:
    """The smallest rendition that still covers `want` (w, h) when filling the frame; else the largest."""
    cands = sorted(files.values(), key=lambda v: (v.get("width") or 0) * (v.get("height") or 0))
    if want:
        tw, th = want
        for v in cands:
            w, h = v.get("width") or 0, v.get("height") or 0
            if w and h and max(tw / w, th / h) <= 1.0:
                return v
    return cands[-1]


def _slug(text: str) -> str:
    return re.sub(r"[^\w-]+", "_", text.lower()).strip("_")[:60] or "query"


def cmd_search(a) -> int:
    res = search(a.query, a.images, a.orientation, a.n)
    if not res:
        print(f"no results for {a.query!r}")
        return 1
    for r in res:
        size = f"{r['width']}x{r['height']}" if r["width"] else "?"
        dur = f" {r['duration']}s" if r["duration"] else ""
        print(f"  {r['id']:>10}  {size:>10}{dur:>5}  {r['tags'][:50]:<50}  by {r['user']}"
              + (f"  ({r['note']})" if r["note"] else ""))
    sheet = contact_sheet(res, project.project_dir("cache") / "stock" / "_search" / f"{_slug(a.query)}.png")
    if sheet:
        print(f"contact sheet: {sheet}")
    print("Pixabay Content License: free to use, no attribution required (credited anyway).")
    return 0


def cmd_get(a) -> int:
    if not re.fullmatch(r"W\d+", a.as_):
        raise SystemExit("--as takes the opportunity id, e.g. W1")
    key = api_key()
    url = (API + ("" if a.images else "videos/")) + "?" + urllib.parse.urlencode({"key": key, "id": a.id})
    hits = json.loads(_get(url)).get("hits", [])
    if not hits:
        raise SystemExit(f"no Pixabay {'image' if a.images else 'video'} {a.id}")
    h = hits[0]
    want = tuple(int(x) for x in a.for_.lower().split("x")) if a.for_ else None
    if a.images:
        src = h.get("fullHDURL") or h.get("largeImageURL")
        ext = Path(urllib.parse.urlparse(src).path).suffix or ".jpg"
        size = f"{h.get('imageWidth')}x{h.get('imageHeight')}"
    else:
        f = pick_file({k: v for k, v in h["videos"].items() if v.get("url")}, want)
        src, ext, size = f["url"], ".mp4", f"{f.get('width')}x{f.get('height')}"
    folder = project.check_writable(project.project_dir("cache") / "stock" / a.job)
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{a.as_}_pixabay_{a.id}{ext}"
    if out.exists():
        print(f"already here: {out}")
    else:
        tmp = out.with_name(out.stem + ".partial" + ext)
        tmp.write_bytes(_get(src, 600))
        tmp.replace(out)
        print(f"downloaded {out} ({size}, {out.stat().st_size / 1e6:.1f} MB)")
    credit = f"{out.name}: {'Imagen' if a.images else 'Video'} de {h.get('user', '?')} en Pixabay - {h.get('pageURL', '')}"
    cfile = folder / CREDITS
    lines = cfile.read_text(encoding="utf-8").splitlines() if cfile.exists() else []
    if credit not in lines:
        cfile.write_text("\n".join(lines + [credit]) + "\n", encoding="utf-8")
    print(f"credit: {credit}\nnext: add it to the job's assets.broll, digest, plan --rebase, then broll_add + wanted_remove")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("query", help="stock search words (English works best)")
    s.add_argument("--images", action="store_true", help="photos instead of videos")
    s.add_argument("--orientation", choices=["portrait", "landscape"])
    s.add_argument("--n", type=int, default=8)
    s.set_defaults(func=cmd_search)
    g = sub.add_parser("get")
    g.add_argument("id", type=int)
    g.add_argument("--job", required=True, help="the job name (cache/stock/<job>/)")
    g.add_argument("--as", dest="as_", required=True, help="the opportunity id, e.g. W1")
    g.add_argument("--images", action="store_true")
    g.add_argument("--for", dest="for_", help="timeline size, e.g. 1080x1920 (picks the rendition)")
    g.set_defaults(func=cmd_get)
    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
