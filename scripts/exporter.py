"""Zero-dependency Novel Exporter (.md, .txt, .html e-book reader, and valid .epub3).

Uses Python stdlib only (no pandoc / ebooklib / external packages required).
"""

import argparse
import html
import json
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path


def paragraphs_from_text(text: str) -> list[str]:
    return [p.strip() for p in text.replace("\r\n", "\n").split("\n") if p.strip()]


def export_markdown(novel: dict, out_path: Path) -> Path:
    title = novel.get("title", "Untitled Novel")
    subtitle = novel.get("subtitle", "")
    lines = [f"# {title}", ""]
    if subtitle:
        lines.extend([f"*{subtitle}*", ""])
    meta_bits = [b for b in [novel.get("genre"), novel.get("pov"), novel.get("tone")] if b]
    if meta_bits:
        lines.extend([f"> {' · '.join(meta_bits)}", ""])
    if novel.get("synopsis"):
        lines.extend(["## คำโปรย / เรื่องย่อ", "", novel["synopsis"].strip(), ""])

    lines.extend(["---", ""])
    for idx, ch in enumerate(novel.get("chapters") or [], start=1):
        cnum = ch.get("_export_number") or ch.get("number") or idx
        ch_title = ch.get("title") or f"ตอนที่ {cnum}"
        lines.extend([f"## ตอนที่ {cnum}: {ch_title}", ""])
        body = (ch.get("content") or "").strip()
        if body:
            for p in paragraphs_from_text(body):
                lines.extend([p, ""])
        elif ch.get("beat"):
            lines.extend([f"*[โครงเรื่องย่อ: {ch['beat']}]*", ""])
        lines.extend(["---", ""])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return out_path


def export_txt(novel: dict, out_path: Path) -> Path:
    title = novel.get("title", "Untitled Novel")
    subtitle = novel.get("subtitle", "")
    lines = [title]
    if subtitle:
        lines.append(subtitle)
    lines.extend(["=" * 48, ""])
    if novel.get("synopsis"):
        lines.extend([novel["synopsis"].strip(), "", "=" * 48, ""])

    for idx, ch in enumerate(novel.get("chapters") or [], start=1):
        cnum = ch.get("_export_number") or ch.get("number") or idx
        ch_title = ch.get("title") or f"ตอนที่ {cnum}"
        lines.extend([f"ตอนที่ {cnum}: {ch_title}", "-" * 36, ""])
        body = (ch.get("content") or "").strip()
        if body:
            for p in paragraphs_from_text(body):
                lines.extend(["    " + p, ""])
        elif ch.get("beat"):
            lines.extend([f"[โครงเรื่องย่อ: {ch['beat']}]", ""])
        lines.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return out_path


def export_html(novel: dict, out_path: Path) -> Path:
    title = html.escape(novel.get("title", "Untitled Novel"))
    subtitle = html.escape(novel.get("subtitle", ""))
    synopsis = html.escape(novel.get("synopsis", ""))
    genre = html.escape(novel.get("genre", ""))
    chapters = novel.get("chapters") or []

    toc_items = []
    ch_sections = []
    total_chars = 0
    for idx, ch in enumerate(chapters, start=1):
        cnum = ch.get("_export_number") or ch.get("number") or idx
        ch_title = html.escape(ch.get("title") or f"ตอนที่ {cnum}")
        toc_items.append(f'<li><a href="#ch-{cnum}">ตอนที่ {cnum}: {ch_title}</a></li>')
        body = (ch.get("content") or "").strip()
        total_chars += len(body)
        if body:
            paras = "\n".join(f"<p>{html.escape(p)}</p>" for p in paragraphs_from_text(body))
        else:
            beat = html.escape(ch.get("beat") or "(ยังไม่มีเนื้อหา)")
            paras = f'<p class="draft-note"><em>[โครงเรื่องย่อ: {beat}]</em></p>'
        ch_sections.append(
            f'<section id="ch-{cnum}" class="chapter">'
            f'<div class="ch-num">ตอนที่ {cnum}</div>'
            f"<h2>{ch_title}</h2>"
            f"{paras}"
            f"</section>"
        )

    read_mins = max(1, round(total_chars / 900))
    doc = f"""<!doctype html>
<html lang="th">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title}</title>
  <style>
    :root {{ --bg: #fbf8f1; --ink: #1f2937; --muted: #6b7280; --card: #f3ede0; --accent: #9a3412; --border: #e5dccb; }}
    body.dark {{ --bg: #0f172a; --ink: #e2e8f0; --muted: #94a3b8; --card: #1e293b; --accent: #facc15; --border: #334155; }}
    body.light {{ --bg: #ffffff; --ink: #111827; --muted: #6b7280; --card: #f9fafb; --accent: #1d4ed8; --border: #e5e7eb; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; background: var(--bg); color: var(--ink);
      font-family: "Sarabun", "TH Sarabun New", "Segoe UI", Tahoma, sans-serif;
      font-size: 19px; line-height: 1.9; transition: background .2s, color .2s;
    }}
    .toolbar {{
      position: sticky; top: 0; z-index: 10; background: var(--card); border-bottom: 1px solid var(--border);
      padding: 10px 20px; display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap;
      font-size: 14px;
    }}
    .toolbar button {{
      padding: 5px 12px; border-radius: 6px; border: 1px solid var(--border); background: var(--bg);
      color: var(--ink); cursor: pointer; font-family: inherit; font-size: 13px;
    }}
    .book {{ max-width: 760px; margin: 0 auto; padding: 40px 24px 96px; }}
    .cover {{ text-align: center; padding: 36px 20px 44px; border-bottom: 1px solid var(--border); margin-bottom: 36px; }}
    .genre {{ font-size: 13px; color: var(--accent); font-weight: 700; letter-spacing: .06em; text-transform: uppercase; }}
    h1 {{ font-size: 2.1em; line-height: 1.3; margin: 12px 0 8px; }}
    .subtitle {{ color: var(--muted); font-size: 1.05em; margin-bottom: 16px; }}
    .stats {{ font-size: 13px; color: var(--muted); }}
    .synopsis {{ background: var(--card); padding: 18px 22px; border-radius: 10px; margin: 24px 0; text-align: left; font-size: 0.95em; }}
    .toc {{ background: var(--card); padding: 20px 24px; border-radius: 10px; margin-bottom: 48px; }}
    .toc h3 {{ margin: 0 0 10px; font-size: 1em; color: var(--accent); }}
    .toc ol {{ margin: 0; padding-left: 22px; }}
    .toc a {{ color: var(--ink); text-decoration: none; }}
    .toc a:hover {{ color: var(--accent); text-decoration: underline; }}
    .chapter {{ margin-bottom: 64px; page-break-before: always; }}
    .ch-num {{ font-size: 13px; color: var(--accent); font-weight: 700; letter-spacing: .08em; }}
    .chapter h2 {{ margin: 4px 0 22px; font-size: 1.45em; border-bottom: 1px solid var(--border); padding-bottom: 10px; }}
    .chapter p {{ text-indent: 2em; margin: 0 0 1em; text-align: justify; }}
    .draft-note {{ color: var(--muted); text-indent: 0 !important; }}
    @media print {{ .toolbar {{ display: none; }} body {{ background: #fff; color: #000; font-size: 14pt; }} }}
  </style>
</head>
<body>
  <div class="toolbar">
    <strong>📖 {title}</strong>
    <div style="display:flex;gap:6px;flex-wrap:wrap;">
      <button onclick="document.body.className=''">📜 Sepia</button>
      <button onclick="document.body.className='light'">☀️ Light</button>
      <button onclick="document.body.className='dark'">🌙 Dark</button>
      <button onclick="changeFont(-1)">A-</button>
      <button onclick="changeFont(1)">A+</button>
      <button onclick="window.print()">🖨️ พิมพ์ / บันทึก PDF</button>
    </div>
  </div>
  <main class="book">
    <header class="cover">
      <div class="genre">{genre}</div>
      <h1>{title}</h1>
      <div class="subtitle">{subtitle}</div>
      <div class="stats">{len(chapters)} ตอน · {total_chars:,} ตัวอักษร · เวลาอ่านประมาณ {read_mins} นาที</div>
      {f'<div class="synopsis">{synopsis}</div>' if synopsis else ''}
    </header>
    <nav class="toc">
      <h3>สารบัญ</h3>
      <ol>{''.join(toc_items)}</ol>
    </nav>
    {''.join(ch_sections)}
  </main>
  <script>
    let fs = 19;
    function changeFont(d) {{ fs = Math.max(14, Math.min(28, fs + d * 2)); document.body.style.fontSize = fs + 'px'; }}
  </script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path


def export_epub(novel: dict, out_path: Path) -> Path:
    """Builds a valid EPUB 3.0 file using Python stdlib zipfile only."""
    title = novel.get("title", "Untitled Novel")
    subtitle = novel.get("subtitle", "")
    synopsis = novel.get("synopsis", "")
    book_id = f"urn:uuid:{uuid.uuid4()}"
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    chapters = novel.get("chapters") or []

    css = (
        "body { font-family: serif; line-height: 1.8; margin: 1.2em; }\n"
        "h1, h2 { line-height: 1.3; }\n"
        "p { text-indent: 1.8em; margin: 0 0 0.9em 0; }\n"
        ".cover { text-align: center; margin-top: 2em; }\n"
        ".muted { color: #555; font-style: italic; text-indent: 0; }\n"
    )

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles>\n'
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        '  </rootfiles>\n'
        '</container>\n'
    )

    manifest_items = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="css" href="style.css" media-type="text/css"/>',
        '<item id="titlepage" href="title.xhtml" media-type="application/xhtml+xml"/>',
    ]
    spine_items = ['<itemref idref="titlepage"/>']
    nav_links = ['<li><a href="title.xhtml">หน้าปกและเรื่องย่อ</a></li>']
    chapter_files: list[tuple[str, str]] = []

    for idx, ch in enumerate(chapters, start=1):
        cnum = ch.get("_export_number") or ch.get("number") or idx
        cid = f"ch{idx:03d}"
        fname = f"{cid}.xhtml"
        ch_title = ch.get("title") or f"ตอนที่ {cnum}"
        esc_title = html.escape(f"ตอนที่ {cnum}: {ch_title}")
        body = (ch.get("content") or "").strip()
        if body:
            paras = "\n".join(f"  <p>{html.escape(p)}</p>" for p in paragraphs_from_text(body))
        else:
            paras = f'  <p class="muted">[โครงเรื่องย่อ: {html.escape(ch.get("beat") or "")}]</p>'
        xhtml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="th" lang="th">\n'
            f'<head><meta charset="UTF-8"/><title>{esc_title}</title>'
            '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
            f'<body>\n  <h2>{esc_title}</h2>\n{paras}\n</body>\n</html>\n'
        )
        chapter_files.append((fname, xhtml))
        manifest_items.append(f'<item id="{cid}" href="{fname}" media-type="application/xhtml+xml"/>')
        spine_items.append(f'<itemref idref="{cid}"/>')
        nav_links.append(f'<li><a href="{fname}">{esc_title}</a></li>')

    title_xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="th" lang="th">\n'
        f'<head><meta charset="UTF-8"/><title>{html.escape(title)}</title>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        '<body class="cover">\n'
        f'  <h1>{html.escape(title)}</h1>\n'
        + (f'  <p class="muted">{html.escape(subtitle)}</p>\n' if subtitle else "")
        + (f'  <p>{html.escape(synopsis)}</p>\n' if synopsis else "")
        + '</body>\n</html>\n'
    )

    nav_xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="th" lang="th">\n'
        f'<head><meta charset="UTF-8"/><title>สารบัญ</title></head>\n'
        '<body>\n  <nav epub:type="toc" id="toc">\n    <h1>สารบัญ</h1>\n    <ol>\n      '
        + "\n      ".join(nav_links)
        + "\n    </ol>\n  </nav>\n</body>\n</html>\n"
    )

    content_opf = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="pub-id">{book_id}</dc:identifier>\n'
        f'    <dc:title>{html.escape(title)}</dc:title>\n'
        '    <dc:language>th</dc:language>\n'
        f'    <meta property="dcterms:modified">{modified}</meta>\n'
        '  </metadata>\n'
        '  <manifest>\n    ' + "\n    ".join(manifest_items) + "\n  </manifest>\n"
        '  <spine>\n    ' + "\n    ".join(spine_items) + "\n  </spine>\n"
        '</package>\n'
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as zf:
        # EPUB spec: mimetype must be first and uncompressed
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", css, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/title.xhtml", title_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        for fname, content in chapter_files:
            zf.writestr(f"OEBPS/{fname}", content, compress_type=zipfile.ZIP_DEFLATED)
    return out_path


def slice_novel_for_export(
    novel: dict,
    from_chapter: int | None = None,
    to_chapter: int | None = None,
    volume_label: str = "",
) -> dict:
    chapters = novel.get("chapters") or []
    start_idx = max(0, (from_chapter or 1) - 1)
    end_idx = min(len(chapters), to_chapter or len(chapters))
    sliced = []
    for i in range(start_idx, end_idx):
        ch = dict(chapters[i])
        ch["_export_number"] = ch.get("number") or (i + 1)
        sliced.append(ch)
    out = dict(novel)
    out["chapters"] = sliced
    if volume_label.strip():
        out["title"] = f"{novel.get('title', 'Untitled Novel')} — {volume_label.strip()}"
    elif from_chapter or to_chapter:
        out["title"] = f"{novel.get('title', 'Untitled Novel')} (ตอนที่ {start_idx + 1}–{end_idx})"
    return out


def export_novel(
    novel: dict,
    fmt: str,
    out_dir: Path,
    base_stem: str,
    *,
    from_chapter: int | None = None,
    to_chapter: int | None = None,
    volume_label: str = "",
) -> list[Path]:
    data = slice_novel_for_export(novel, from_chapter, to_chapter, volume_label) if (from_chapter or to_chapter or volume_label) else novel
    formats = ["md", "txt", "html", "epub"] if fmt == "all" else [fmt]
    created: list[Path] = []
    for f in formats:
        target = out_dir / f"{base_stem}.{f}"
        if f == "md":
            created.append(export_markdown(data, target))
        elif f == "txt":
            created.append(export_txt(data, target))
        elif f == "html":
            created.append(export_html(data, target))
        elif f == "epub":
            created.append(export_epub(data, target))
    return created


def main() -> int:
    parser = argparse.ArgumentParser(description="Export Novel JSON to md / txt / html / epub")
    parser.add_argument("--novel", required=True)
    parser.add_argument("--format", choices=["md", "txt", "html", "epub", "all"], default="all")
    parser.add_argument("--out-dir", default=r"D:\Novel\output")
    parser.add_argument("--name", default="")
    parser.add_argument("--from-chapter", type=int, default=None)
    parser.add_argument("--to-chapter", type=int, default=None)
    parser.add_argument("--volume-label", default="")
    args = parser.parse_args()

    novel_path = Path(args.novel)
    novel = json.loads(novel_path.read_text(encoding="utf-8"))
    stem = args.name.strip() or novel_path.stem
    files = export_novel(
        novel,
        args.format,
        Path(args.out_dir),
        stem,
        from_chapter=args.from_chapter,
        to_chapter=args.to_chapter,
        volume_label=args.volume_label,
    )
    for f in files:
        print(f"[Exporter] Created -> {f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
