"""The AI's file maker: real files of nearly any kind, from what it writes. Each lands in the person's files with a
download link in the chat, like save_file. Nothing made here is ever run.

  .pdf                     from Markdown-style text or HTML, laid out and printed by Edge (headings, lists, tables, code)
  .docx                    Word, from Markdown-style text
  .xlsx                    Excel, from sheets of rows (or CSV text)
  .pptx                    PowerPoint, from slides (a title and bullet points each)
  .mcpack / .mcaddon       Minecraft Bedrock (Pocket Edition) add-ons: behaviour and resource packs, with the
                           manifest.json files made for you if missing (fresh UUIDs), and simple textures drawn on request
  .zip                     any folder of files, including Minecraft Java datapacks and resource packs (pack.mcmeta made
                           if missing), and Java mod source projects (built on your computer with the Gradle wrapper)
  anything else            text as it is (.html .svg .py .json .lua .md .csv ...), or exact bytes given as base64 (any binary)
"""
from __future__ import annotations

import base64
import csv
import html
import io
import json
import re
import uuid
import zipfile
from pathlib import Path, PurePosixPath

MAX_BYTES = 200 * 1024 * 1024
MAX_FILES = 2000

TOOL = {
    "name": "make_file",
    "description": (
        "Make a real file of any kind for the person to download (a link appears in the chat). The file's name sets its type:\n"
        "- .pdf / .docx: give `content` as Markdown (# headings, - lists, **bold**, *italic*, `code`, ``` blocks, | tables |), or HTML for a .pdf.\n"
        "- .xlsx: give `sheets` {\"Sheet1\": [[\"Name\",\"Score\"],[\"Ana\",9]]} (or CSV text in `content`).\n"
        "- .pptx: give `slides` [{\"title\": ..., \"bullets\": [...], \"notes\": ...}].\n"
        "- .mcpack or .mcaddon (Minecraft Bedrock / Pocket Edition add-on): give `files` mapping paths to contents, "
        "behaviour pack files under behavior_pack/ and resource pack files under resource_pack/ (e.g. behavior_pack/entities/cow.json, "
        "resource_pack/textures/items/ruby.png). manifest.json files are made if you leave them out. A texture can be "
        "{\"png\": {\"size\": 16, \"color\": \"#d22\", \"pixels\": [\"................\", ...]}} (pixels: one string per row, a letter per pixel, "
        "with `palette` {\"r\": \"#d22\"}; '.' is see-through).\n"
        "- .zip: give `files` (any folder of files: a Minecraft Java datapack or resource pack gets pack.mcmeta if missing; a Java mod source project).\n"
        "- anything else: give `content` as text, or `base64` for exact bytes of any binary file.\n"
        "Write complete, working contents. In `files`, a value can be text, JSON (an object, saved as .json text), {\"base64\": ...} or {\"png\": ...}."),
    "parameters": {"type": "object", "properties": {
        "name": {"type": "string", "description": "File name with its extension, e.g. report.pdf, ruby_mod.mcaddon"},
        "content": {"type": "string", "description": "Text, Markdown or HTML"},
        "base64": {"type": "string", "description": "Exact bytes, base64-encoded"},
        "sheets": {"type": "object", "description": ".xlsx: sheet name → rows"},
        "slides": {"type": "array", "items": {"type": "object"}, "description": ".pptx: slides"},
        "files": {"type": "object", "description": ".zip/.mcpack/.mcaddon: path → contents"},
        "title": {"type": "string", "description": "Optional title (PDF, Word, packs)"}},
        "required": ["name"]},
}


class MakeError(ValueError):
    pass


def make(name: str, args: dict) -> tuple[str, bytes]:
    """(file name, bytes) for what was asked. Raises MakeError with words meant for the AI to fix and try again."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", str(name or "").strip()).strip(". ") or "file.txt"
    suffix = Path(name).suffix.lower()
    if args.get("base64"):
        data = _b64(args["base64"])
    elif suffix == ".pdf":
        data = pdf(args.get("content") or "", args.get("title") or Path(name).stem)
    elif suffix == ".docx":
        data = docx(args.get("content") or "", args.get("title"))
    elif suffix == ".xlsx":
        data = xlsx(args.get("sheets"), args.get("content"))
    elif suffix == ".pptx":
        data = pptx(args.get("slides"), args.get("title"))
    elif suffix in (".mcpack", ".mcaddon"):
        data = bedrock(args.get("files"), suffix, args.get("title") or Path(name).stem)
    elif suffix in (".zip", ".jar") and args.get("files"):
        if suffix == ".jar":
            raise MakeError("A Java mod .jar has to be compiled against Minecraft, which can't be done here. Make a .zip of the mod's "
                            "source project instead (with build.gradle and the Gradle wrapper files), which the person builds with gradlew build.")
        data = folder_zip(args["files"])
    elif "content" in args:
        data = str(args["content"]).encode("utf-8")
    else:
        raise MakeError(f"Nothing to put in {name}: give content, files, sheets, slides or base64.")
    if len(data) > MAX_BYTES:
        raise MakeError("That file would be too big.")
    return name, data


# -- documents --------------------------------------------------------------------------------------------
def _inline(text: str) -> str:
    t = html.escape(text)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"<i>\1</i>", t)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', t)
    return t


def markdown_html(text: str) -> str:
    """Enough Markdown for documents: headings, paragraphs, lists, quotes, code blocks, tables, rules."""
    out, lines, i = [], str(text).replace("\r\n", "\n").split("\n"), 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            block = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block.append(lines[i])
                i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(block))}</code></pre>")
        elif m := re.match(r"^(#{1,6})\s+(.*)", line):
            out.append(f"<h{len(m.group(1))}>{_inline(m.group(2))}</h{len(m.group(1))}>")
        elif re.match(r"^\s*([-*_])\1{2,}\s*$", line):
            out.append("<hr>")
        elif line.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            cells = lambda row: [c.strip() for c in row.strip().strip("|").split("|")]  # noqa: E731
            head, i = cells(line), i + 2
            body = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                body.append(cells(lines[i]))
                i += 1
            out.append("<table><thead><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in body) + "</tbody></table>")
            continue
        elif re.match(r"^\s*([-*+]|\d+[.)])\s+", line):
            ordered = bool(re.match(r"^\s*\d", line))
            items = []
            while i < len(lines) and re.match(r"^\s*([-*+]|\d+[.)])\s+", lines[i]):
                items.append(re.sub(r"^\s*([-*+]|\d+[.)])\s+", "", lines[i]))
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{_inline(x)}</li>" for x in items) + f"</{tag}>")
            continue
        elif line.startswith(">"):
            out.append(f"<blockquote>{_inline(line.lstrip('> '))}</blockquote>")
        elif line.strip():
            para = [line]
            while i + 1 < len(lines) and lines[i + 1].strip() and not re.match(r"^(#|```|\s*([-*+]|\d+[.)])\s|>|\|)", lines[i + 1]):
                i += 1
                para.append(lines[i])
            out.append(f"<p>{_inline(' '.join(p.strip() for p in para))}</p>")
        i += 1
    return "\n".join(out)


PDF_STYLE = """body{font:11pt/1.5 "Segoe UI",Arial,sans-serif;color:#1f2937;margin:0}h1{font-size:22pt;margin:0 0 10pt}h2{font-size:16pt;margin:16pt 0 6pt}
h3{font-size:13pt;margin:12pt 0 4pt}p{margin:0 0 8pt}code{font:9.5pt Consolas,monospace;background:#f3f4f6;padding:1px 3px;border-radius:3px}
pre{background:#f3f4f6;padding:8pt;border-radius:6px;white-space:pre-wrap}pre code{background:none;padding:0}table{border-collapse:collapse;width:100%;margin:6pt 0 10pt}
th,td{border:1px solid #d1d5db;padding:4pt 6pt;text-align:left}th{background:#f3f4f6}blockquote{border-left:3px solid #9ca3af;margin:0 0 8pt;padding-left:10pt;color:#4b5563}
a{color:#2563eb}hr{border:0;border-top:1px solid #d1d5db;margin:12pt 0}"""


def pdf(content: str, title: str) -> bytes:
    """Edge prints it to PDF, so the layout is what a browser shows: real fonts, any language, tables, colours."""
    body = content if re.match(r"^\s*(<!doctype|<html|<body|<div|<h\d|<p\b|<section|<table)", content, re.I) else markdown_html(content)
    page = body if re.match(r"^\s*(<!doctype|<html)", body, re.I) else (
        f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>{PDF_STYLE}</style></head><body>{body}</body></html>")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge", headless=True)
        except Exception:
            browser = pw.chromium.launch(headless=True)
        try:
            tab = browser.new_page()
            tab.route("**/*", lambda route: route.continue_() if route.request.url.startswith(("data:", "about:")) else route.abort())  # nothing fetched from the internet
            tab.set_content(page, wait_until="load")
            return tab.pdf(format="A4", print_background=True, margin={"top": "18mm", "bottom": "18mm", "left": "16mm", "right": "16mm"})
        finally:
            browser.close()


def docx(content: str, title: str | None) -> bytes:
    import docx as word
    d = word.Document()
    if title:
        d.add_heading(title, level=0)
    lines, i = str(content).replace("\r\n", "\n").split("\n"), 0

    def runs(paragraph, text):
        for part in re.split(r"(\*\*.+?\*\*|`[^`]+`|\*[^*\s][^*]*\*)", text):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**"):
                paragraph.add_run(part[2:-2]).bold = True
            elif part.startswith("`") and part.endswith("`"):
                r = paragraph.add_run(part[1:-1])
                r.font.name = "Consolas"
            elif part.startswith("*") and part.endswith("*") and len(part) > 2:
                paragraph.add_run(part[1:-1]).italic = True
            else:
                paragraph.add_run(part)
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            block = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block.append(lines[i])
                i += 1
            r = d.add_paragraph().add_run("\n".join(block))
            r.font.name = "Consolas"
        elif m := re.match(r"^(#{1,6})\s+(.*)", line):
            d.add_heading(m.group(2), level=min(len(m.group(1)), 4))
        elif m := re.match(r"^\s*([-*+])\s+(.*)", line):
            runs(d.add_paragraph(style="List Bullet"), m.group(2))
        elif m := re.match(r"^\s*\d+[.)]\s+(.*)", line):
            runs(d.add_paragraph(style="List Number"), m.group(1))
        elif line.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            cells = lambda row: [c.strip() for c in row.strip().strip("|").split("|")]  # noqa: E731
            rows = [cells(line)]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            table = d.add_table(rows=len(rows), cols=max(len(r) for r in rows))
            table.style = "Table Grid"
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    table.cell(r, c).text = value
            continue
        elif line.strip():
            runs(d.add_paragraph(), line.strip())
        i += 1
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def xlsx(sheets, content) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    if not sheets and content:
        sheets = {"Sheet1": list(csv.reader(io.StringIO(str(content))))}
    if not isinstance(sheets, dict) or not sheets:
        raise MakeError("For .xlsx give sheets: {\"Sheet1\": [[\"Header\", ...], [row values...]]}.")
    book = Workbook()
    book.remove(book.active)
    for title, rows in list(sheets.items())[:50]:
        sheet = book.create_sheet(re.sub(r"[\[\]:*?/\\]", "_", str(title))[:31] or "Sheet")
        for r in rows if isinstance(rows, list) else []:
            sheet.append([_cell(v) for v in (r if isinstance(r, list) else [r])])
        for cell in sheet[1] if sheet.max_row else []:
            cell.font = Font(bold=True)
        for column in sheet.columns:
            width = max((len(str(c.value)) for c in column if c.value is not None), default=8)
            sheet.column_dimensions[column[0].column_letter].width = min(60, max(8, width + 2))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _cell(value):
    if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value.strip()):
        return float(value) if "." in value else int(value)
    return value if isinstance(value, (int, float, bool)) or value is None else str(value)


def pptx(slides, title) -> bytes:
    from pptx import Presentation
    if not isinstance(slides, list) or not slides:
        raise MakeError("For .pptx give slides: [{\"title\": \"...\", \"bullets\": [\"...\"]}].")
    deck = Presentation()
    if title:
        first = deck.slides.add_slide(deck.slide_layouts[0])
        first.shapes.title.text = str(title)
    for s in slides[:200]:
        s = s if isinstance(s, dict) else {"title": str(s)}
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = str(s.get("title", ""))
        body = slide.placeholders[1].text_frame
        bullets = [str(b) for b in s.get("bullets") or ([s["text"]] if s.get("text") else [])]
        body.text = bullets[0] if bullets else ""
        for b in bullets[1:]:
            body.add_paragraph().text = b
        if s.get("notes"):
            slide.notes_slide.notes_text_frame.text = str(s["notes"])
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


# -- folders of files, and Minecraft ----------------------------------------------------------------------
def _clean_path(inner: str) -> str:
    inner = str(inner).replace("\\", "/").lstrip("/")
    if not inner or ".." in inner.split("/") or ":" in inner:
        raise MakeError(f"Bad file path {inner!r}.")
    return inner


def _b64(value: str) -> bytes:
    try:
        return base64.b64decode(re.sub(r"^data:[^,]*,", "", str(value)), validate=False)
    except ValueError as e:
        raise MakeError("That base64 isn't valid.") from e


def _png(spec: dict) -> bytes:
    """A small texture: one colour, or pixel rows with a palette. '.' is see-through."""
    from PIL import Image, ImageColor
    rows = spec.get("pixels")
    palette = {k: ImageColor.getcolor(v, "RGBA") for k, v in (spec.get("palette") or {}).items()}
    if rows:
        width, height = max(len(r) for r in rows), len(rows)
        img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        fill = ImageColor.getcolor(spec.get("color", "#888888"), "RGBA")
        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch != ".":
                    img.putpixel((x, y), palette.get(ch, fill))
    else:
        size = int(spec.get("size", 16))
        img = Image.new("RGBA", (max(1, min(size, 512)), max(1, min(int(spec.get("height", size)), 512))), ImageColor.getcolor(spec.get("color", "#888888"), "RGBA"))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _bytes_of(inner: str, value) -> bytes:
    if isinstance(value, dict) and "base64" in value:
        return _b64(value["base64"])
    if isinstance(value, dict) and "png" in value:
        return _png(value["png"] if isinstance(value["png"], dict) else {})
    if isinstance(value, (dict, list)):
        return json.dumps(value, indent=2, ensure_ascii=False).encode("utf-8")
    text = str(value)
    if inner.endswith(".json"):
        try:
            json.loads(_strip_json_comments(text))
        except ValueError as e:
            raise MakeError(f"{inner} isn't valid JSON ({e}). Fix it and try again.") from e
    return text.encode("utf-8")


def _strip_json_comments(text: str) -> str:
    return re.sub(r"^\s*//.*$", "", text, flags=re.M)  # Bedrock allows // comments in its JSON


def _zip(entries: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for inner, data in entries.items():
            z.writestr(inner, data)
    return out.getvalue()


def folder_zip(files: dict) -> bytes:
    if not isinstance(files, dict) or not files:
        raise MakeError("files must map file paths to their contents.")
    if len(files) > MAX_FILES:
        raise MakeError("Too many files.")
    entries = {_clean_path(k): _bytes_of(_clean_path(k), v) for k, v in files.items()}
    roots = {p.split("/")[0] for p in entries}
    looks_like_pack = any(p.startswith(("data/", "assets/")) or "/data/" in p or "/assets/" in p for p in entries)
    if looks_like_pack and not any(p.endswith("pack.mcmeta") for p in entries):  # a Java datapack or resource pack
        prefix = "" if any(p.startswith(("data/", "assets/")) for p in entries) else f"{sorted(roots)[0]}/"
        kind = "datapack" if any("data/" in p for p in entries) else "resource pack"
        entries[f"{prefix}pack.mcmeta"] = json.dumps({"pack": {"pack_format": 48 if kind == "datapack" else 34, "description": f"Made in Shared Canvas ({kind})"}}, indent=2).encode()
    return _zip(entries)


def _manifest(kind: str, title: str, header_uuid: str, depends: str | None) -> bytes:
    module = {"type": "data" if kind == "behavior" else "resources", "uuid": str(uuid.uuid4()), "version": [1, 0, 0]}
    manifest = {"format_version": 2, "header": {"name": f"{title} {'Behaviour' if kind == 'behavior' else 'Resources'}", "description": "Made in Shared Canvas",
                                                "uuid": header_uuid, "version": [1, 0, 0], "min_engine_version": [1, 21, 0]},
                "modules": [module]}
    if depends:
        manifest["dependencies"] = [{"uuid": depends, "version": [1, 0, 0]}]
    return json.dumps(manifest, indent=2).encode()


def bedrock(files, suffix: str, title: str) -> bytes:
    """Minecraft Bedrock: an .mcaddon holds a behaviour pack and a resource pack (each an .mcpack); an .mcpack is one pack.
    The two packs depend on each other by UUID, so they load together."""
    if not isinstance(files, dict) or not files:
        raise MakeError("Give files: paths under behavior_pack/ and resource_pack/ mapped to their contents.")
    if len(files) > MAX_FILES:
        raise MakeError("Too many files.")
    packs: dict[str, dict[str, bytes]] = {"behavior": {}, "resource": {}}
    for raw, value in files.items():
        inner = _clean_path(raw)
        top, _, rest = inner.partition("/")
        kind = "behavior" if re.match(r"^(behaviou?r|bp)(_pack)?s?$", top, re.I) else "resource" if re.match(r"^(resources?|rp)(_pack)?s?$", top, re.I) else None
        if kind is None:  # no pack folder given: guess from what the file is
            kind, rest = ("resource" if re.match(r"^(textures|models|sounds|texts|ui|animations|animation_controllers|render_controllers|attachables|particles|entity)/", inner)
                          and not inner.startswith(("entities/", "items/", "blocks/", "loot_tables/", "recipes/", "functions/", "scripts/")) else "behavior"), inner
        if kind == "resource" and inner.startswith("entity/"):
            kind = "resource"
        packs[kind][_clean_path(rest)] = _bytes_of(rest, value)
    packs = {k: v for k, v in packs.items() if v}
    ids = {k: str(uuid.uuid4()) for k in packs}
    for kind, entries in packs.items():
        if "manifest.json" not in entries:
            other = next((ids[o] for o in packs if o != kind), None)
            entries["manifest.json"] = _manifest(kind, title, ids[kind], other)
        if "pack_icon.png" not in entries:
            entries["pack_icon.png"] = _png({"size": 64, "color": "#3b82f6" if kind == "behavior" else "#22c55e"})
    if suffix == ".mcpack":
        if len(packs) != 1:
            raise MakeError("An .mcpack is one pack. For a behaviour pack and a resource pack together, name it .mcaddon.")
        return _zip(next(iter(packs.values())))
    return _zip({f"{re.sub(r'[^A-Za-z0-9_-]+', '_', title)}_{'BP' if k == 'behavior' else 'RP'}.mcpack": _zip(v) for k, v in packs.items()})
