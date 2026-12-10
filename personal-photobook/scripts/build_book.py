#!/usr/bin/env python3
"""Build a local photobook, linked page-review Markdown and optional press PDFs."""
import argparse
from html import escape
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import pymupdf as pdf

from print_pdf import box, cover_wrap, create, office_copy, pdf_summary, place, pt

ASSETS = Path(__file__).resolve().parents[1] / "assets"
PAPERS = {"a4": (210, 297), "a3": (420, 297)}
LAYOUTS = {"text": (0, 0), "single": (1, 1), "pair": (2, 2),
           "one-big-two-small": (3, 3), "grid": (3, 6),
           "chapter": (0, 1), "full-bleed": (1, 1)}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def prepare(book, root, selection):
    if not book.get("pages"):
        raise ValueError("Specify at least one interior page.")
    assets = book.get("assets", {})
    sections = book.get("cover", {})
    records = [("正封面", None, sections.get("front", {"layout": "text", "title": book["title"]}))]
    for number, page in enumerate(book["pages"], 1):
        if not selection or number in selection:
            records.append((f"P.{number:03d}", number, page))
    if selection and not selection.issubset(range(1, len(book["pages"]) + 1)):
        raise ValueError("At least one requested sample page is outside the book.")
    records.append(("封底", None, sections.get("back", {"layout": "text"})))
    for label, _, page in records:
        layout = page.get("layout", "text")
        items = page.get("images", [])
        if layout not in LAYOUTS or not LAYOUTS[layout][0] <= len(items) <= LAYOUTS[layout][1]:
            raise ValueError(f"{label}: invalid layout or image count for {layout}.")
        for item in items:
            key = item["id"]
            if key not in assets:
                raise ValueError(f"{label}: unknown image ID {key}.")
            if item.get("fit", "contain") not in {"contain", "cover"}:
                raise ValueError(f"{label}: image fit must be contain or cover.")
            position = item.get("position", "50% 50%")
            if len(position.split()) != 2 or any(not val.endswith("%") or
                   not 0 <= float(val[:-1]) <= 100 for val in position.split()):
                raise ValueError(f"{label}: position must be two percentages between 0 and 100.")
            image = (root / assets[key]["path"]).resolve()
            if not image.is_file():
                raise ValueError(f"{label}: image file does not exist: {image}.")
    return records


def page_html(record, assets, root):
    label, number, page = record
    layout = page.get("layout", "text")
    side = "left" if number and number % 2 == 0 else "right"
    role = "cover" if number is None else ""
    tone = "tone-dark" if page.get("tone") == "dark" else ""
    title = escape(page.get("title", ""))
    chapter = escape(page.get("chapter", ""))
    subtitle = escape(page.get("subtitle", ""))
    body = escape(page.get("body", ""))
    figures = []
    for slot in page.get("images", []):
        key = slot["id"]
        caption = slot.get("caption", "")
        if page.get("show_asset_ids", False):
            caption = f"{key}  {caption}".strip()
        art = (root / assets[key]["path"]).resolve().as_uri()
        fit = slot.get("fit", "cover" if layout == "full-bleed" else "contain")
        position = slot.get("position", "50% 50%")
        figures.append(
            f'<figure><div class="photo"><img src="{escape(art)}" alt="{escape(key)}" '
            f'style="object-fit:{fit};object-position:{position}"></div>'
            + (f'<figcaption class="caption">{escape(caption)}</figcaption>' if caption else "")
            + '</figure>'
        )
    header = ""
    if chapter or title or subtitle:
        header = '<header class="header">'
        if chapter:
            header += f'<div class="chapter">{chapter}</div>'
        if title:
            header += f'<h1>{title}</h1>'
        if subtitle:
            header += f'<div class="sub">{subtitle}</div>'
        header += '</header>'
    photos = f'<div class="images {layout}">{"".join(figures)}</div>' if figures else ""
    copy = f'<p class="copy">{body}</p>' if body else ""
    folio = (f'<div class="folio">{label}</div>' if number is not None
             and page.get("show_page_number", True) else "")
    return (f'<section class="page side-{side} {layout}-page {role} {tone}"'
            f' data-label="{escape(label)}">{header}{photos}{copy}{folio}</section>')


def css_for(book, style, width, height, bleed):
    margins = {"inner": 18, "outer": 12, "top": 12, "bottom": 16, **book.get("margins_mm", {})}
    if (min(margins.values()) < 0 or margins['inner'] + margins['outer'] >= width - 2 * bleed
            or margins['top'] + margins['bottom'] >= height - 2 * bleed):
        raise ValueError("Page margins leave no usable space.")
    settings = {key: style[key] for key in ("paper", "ink", "muted", "accent", "rule", "heading", "body")}
    settings.update({"image-edge": style["image_edge"], "width": f"{width}mm",
                     "height": f"{height}mm", "bleed": f"{bleed}mm", "gap": f"{style['gap_mm']}mm",
                     "top": f"{margins['top']}mm", "bottom": f"{margins['bottom']}mm",
                     "inner": f"{margins['inner']}mm", "outer": f"{margins['outer']}mm"})
    variables = "".join(f"--{key}:{value};" for key, value in settings.items())
    return (
        f"@page {{size:{width}mm {height}mm; margin:0}} :root{{{variables}}}"
        ".page{--left:var(--inner);--right:var(--outer)}"
        ".page.side-left{--left:var(--outer);--right:var(--inner)}"
        ".page.cover{--left:var(--outer);--right:var(--outer)}"
        + (ASSETS / "book.css").read_text(encoding="utf-8")
    )


def render(records, book, style, args, root, workspace, width, height, bleed, spine):
    from playwright.sync_api import sync_playwright

    css = css_for(book, style, width, height, bleed)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=str(args.browser.resolve()) if args.browser else None)
        tab = browser.new_page()
        raw = pdf.open()
        issues = []
        for start in range(0, len(records), 16):
            batch = records[start:start + 16]
            sections = "".join(page_html(record, book.get("assets", {}), root) for record in batch)
            html = f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><style>{css}</style>{sections}</html>'
            draft = workspace / "layout.html"
            draft.write_text(html, encoding="utf-8")
            tab.goto(draft.as_uri(), wait_until="load")
            tab.evaluate("document.fonts.ready.then(() => true)")
            verdict = tab.evaluate("""() => {
                const missing = [...document.images].filter(img => !img.complete || !img.naturalWidth)
                    .map(img => [img.closest('.page').dataset.label, img.alt]);
                const overflowing = [...document.querySelectorAll('.page')].filter(page => {
                    const bounds = page.getBoundingClientRect();
                    return page.scrollHeight > page.clientHeight + 2
                        || [...page.querySelectorAll('.photo')].some(photo => photo.clientHeight < 4)
                        || [...page.querySelectorAll('.copy,.header,.caption')].some(el => {
                            const rect = el.getBoundingClientRect();
                            return rect.bottom > bounds.bottom + 1 || rect.right > bounds.right + 1;
                        });
                }).map(page => page.dataset.label);
                return {missing, overflowing};
            }""")
            if verdict["missing"]:
                raise ValueError(f"Browser could not load these page/image IDs: {verdict['missing']}. Convert unsupported files first.")
            if verdict["overflowing"]:
                issues.extend(verdict["overflowing"])
            data = tab.pdf(print_background=True, prefer_css_page_size=True)
            with pdf.open(stream=data, filetype="pdf") as pages:
                if len(pages) != len(batch):
                    raise ValueError(f"Expected {len(batch)} browser pages, got {len(pages)} near {batch[0][0]}.")
                raw.insert_pdf(pages)
        spine_pdf = None
        if spine:
            safe_title = escape(book.get("spine_title", book["title"]))
            font_size = min(10, spine * 1.6, max(3, (height - 16) * 2.2 / max(1, len(safe_title))))
            tab.set_content(f"""<!doctype html><meta charset="utf-8">
                <style>@page{{size:{spine}mm {height}mm;margin:0}}
                html,body{{margin:0}}body{{height:{height}mm;position:relative;
                background:{style['paper']};color:{style['ink']};print-color-adjust:exact}}
                span{{position:absolute;top:50%;left:50%;transform:translate(-50%,-50%) rotate(90deg);white-space:nowrap;font:{font_size}pt {style['heading']}}}</style>
                <span>{safe_title}</span>""")
            tab.evaluate("document.fonts.ready.then(() => true)")
            spine_pdf = pdf.open(stream=tab.pdf(print_background=True, prefer_css_page_size=True), filetype="pdf")
            if len(spine_pdf) != 1:
                raise ValueError("Spine text overflowed. Shorten spine_title.")
        browser.close()
    if issues:
        raise ValueError(f"Potential page overflow or an unusably small image slot at {', '.join(issues)}. Review layout or shorten the text.")
    return raw, spine_pdf


def relative_link(path, start):
    try:
        relative = os.path.relpath(path, start)
    except ValueError:
        return path.as_uri()
    return quote(Path(relative).as_posix(), safe="/:._-")


def create_review(ebook, records, assets, root, output, final_path):
    pages_dir = output / "pages"
    pages_dir.mkdir()
    lines = ["# 全书逐页图文对照", "", "[电子阅读版](01_电子阅读版.pdf)", ""]
    for index, (label, _, page) in enumerate(records):
        preview = pages_dir / f"page-{index + 1:03d}.png"
        ebook[index].get_pixmap(matrix=pdf.Matrix(1.35, 1.35), alpha=False).save(preview)
        link = relative_link(preview, output)
        lines += [f"## {label}", "", f"PDF 第 {index + 1} 面 · {page.get('chapter', '')} · {page.get('layout', 'text')}",
                  "", f"[![{label} 整页预览]({link})]({link})", ""]
        for field, title in (("title", "标题"), ("subtitle", "副题"), ("body", "正文")):
            if page.get(field):
                lines += [f"**{title}**", "", page[field], ""]
        for i, slot in enumerate(page.get("images", []), 1):
            asset_id = slot["id"]
            asset = assets[asset_id]
            target = relative_link((root / asset["path"]).resolve(), final_path)
            source = f" · 原片 {asset['source_id']}" if asset.get("source_id") else ""
            revision = f" · {asset['revision']}" if asset.get("revision") else ""
            caption = slot.get("caption", "").replace("\n", "\n  ")
            lines += [f"- 图槽 {i} · [{asset_id}]({target}){source}{revision}"
                      + (f" · {caption}" if caption else "")]
        lines.append("")
    (output / "全书逐页图文对照.md").write_text("\n".join(lines), encoding="utf-8")


def build(args):
    book = read_json(args.book)
    root = (args.project_root or args.book.parent).resolve()
    style = read_json(args.styles or ASSETS / "book-styles.json")[book.get("style", "vintage-archive")]
    records = prepare(book, root, set(args.sample or ()))
    trim_w, trim_h = book["trim_mm"]
    bleed = book.get("bleed_mm", 3)
    if min(trim_w, trim_h) <= 0 or bleed < 0:
        raise ValueError("Trim must be positive and bleed must be nonnegative.")
    if args.preset == "electronic" and (args.office_paper or args.wrap_paper):
        raise ValueError("Paper outputs require --preset print.")
    press = args.preset == "print"
    spine = book.get("spine_mm") if press else None
    if spine is not None and spine <= 0:
        raise ValueError("Spine width must be positive.")
    if args.wrap_paper and not spine:
        raise ValueError("A cover-wrap paper output requires spine_mm.")
    if spine and args.sample:
        raise ValueError("A spine output requires the complete book. Omit --sample or use the electronic preset.")
    width, height = trim_w + 2 * bleed, trim_h + 2 * bleed

    target = args.output.resolve()
    if target.exists():
        raise ValueError("Choose a new output directory so the previous build remains available.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix=".photobook-") as temp:
        workspace = Path(temp)
        out = workspace / "delivery"
        out.mkdir()
        raw, spine_raw = render(records, book, style, args, root, workspace, width, height, bleed, spine)
        master = create(raw, width, height, bleed)
        ebook = pdf.open()
        bookmarks = []
        last_chapter = None
        for index, (label, number, page) in enumerate(records):
            leaf = ebook.new_page(width=pt(trim_w), height=pt(trim_h))
            place(leaf, leaf.rect, master, index, master[index].trimbox)
            leaf.set_trimbox(leaf.rect)
            chapter = page.get("chapter")
            if number is None:
                bookmarks.append([1, label, index + 1])
                last_chapter = None
            elif chapter and chapter != last_chapter:
                bookmarks.append([1, chapter, index + 1])
                last_chapter = chapter
        ebook.set_toc(bookmarks)
        ebook.set_metadata({"title": book["title"]})
        ebook.save(out / "01_电子阅读版.pdf", garbage=4, deflate=True)
        create_review(ebook, records, book.get("assets", {}), root, out, target)
        if press:
            interior = pdf.open()
            interior.insert_pdf(master, from_page=1, to_page=len(master) - 2)
            interior.save(out / "02_印刷内页.pdf", garbage=4, deflate=True)
            faces = pdf.open()
            faces.insert_pdf(master, from_page=0, to_page=0)
            faces.insert_pdf(master, from_page=len(master) - 1, to_page=len(master) - 1)
            if args.office_paper:
                paper = PAPERS[args.office_paper]
                with office_copy(interior, (min(paper), max(paper)), duplex=True) as on_paper:
                    on_paper.save(out / "03_实际大小双面打印_正文.pdf", garbage=4, deflate=True)
                with office_copy(faces, (min(paper), max(paper)), duplex=False) as on_paper:
                    on_paper.save(out / "04_分面打印_正封与封底.pdf", garbage=4, deflate=True)
            if spine:
                with cover_wrap(faces, spine_raw, trim_w, trim_h, bleed, spine) as wrap:
                    wrap.save(out / "05_封面展开.pdf", garbage=4, deflate=True)
                    if args.wrap_paper:
                        with office_copy(wrap, PAPERS[args.wrap_paper], duplex=False,
                                         folds=(trim_w, trim_w + spine)) as on_paper:
                            on_paper.save(out / "06_实际大小打印_包封.pdf", garbage=4, deflate=True)
            faces.close()
            interior.close()
        report = {"style": book.get("style", "vintage-archive"), "trim_mm": [trim_w, trim_h],
                  "body_pages": [row[1] for row in records if row[1] is not None],
                  "spine_mm": spine, "files": {path.name: pdf_summary(path) for path in sorted(out.glob("*.pdf"))}}
        (out / "印前数据.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        ebook.close()
        master.close()
        raw.close()
        if spine_raw is not None:
            spine_raw.close()
        out.rename(target)
    print(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book", type=Path, help="Editable book JSON.")
    parser.add_argument("--output", type=Path, required=True, help="New version output directory.")
    parser.add_argument("--project-root", type=Path, help="Root for resolving image paths. Defaults to the JSON directory.")
    parser.add_argument("--styles", type=Path, help="Use a project style configuration JSON.")
    parser.add_argument("--browser", type=Path, help="Installed Chromium-based browser executable.")
    parser.add_argument("--preset", default="electronic", choices=("electronic", "print"))
    parser.add_argument("--office-paper", choices=PAPERS, help="Portrait paper for individual interior and cover pages.")
    parser.add_argument("--wrap-paper", choices=PAPERS, help="Paper for a landscape cover wrap.")
    parser.add_argument("--sample", nargs="+", type=int, help="Interior page numbers for a pilot, retaining their numeric labels.")
    args = parser.parse_args()
    try:
        build(args)
    except (ValueError, KeyError, OSError, ModuleNotFoundError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
