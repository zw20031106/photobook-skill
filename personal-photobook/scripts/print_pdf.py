"""Exact page boxes and placement of native PDF page objects."""
import math

import pymupdf as pdf

PT_PER_MM = 72.0 / 25.4


def pt(mm):
    return mm * PT_PER_MM


def box(x0, y0, x1, y1):
    return pdf.Rect(*(pt(value) for value in (x0, y0, x1, y1)))


def place(page, destination, source, number, clip=None, exact=False):
    if source[number].get_contents():
        page.show_pdf_page(destination, source, number, clip=clip, keep_proportion=not exact)


def create(raw, width, height, bleed):
    output = pdf.open()
    for number in range(len(raw)):
        leaf = output.new_page(width=pt(width), height=pt(height))
        # Normalize Chromium's small media rounding before deriving the other page boxes.
        place(leaf, leaf.rect, raw, number, exact=True)
        leaf.set_bleedbox(leaf.rect)
        leaf.set_trimbox(box(bleed, bleed, width - bleed, height - bleed))
    return output


def cover_wrap(faces, spine_pdf, face_width, height, bleed, spine):
    output = pdf.open()
    total_width = 2 * face_width + spine + 2 * bleed
    total_height = height + 2 * bleed
    leaf = output.new_page(width=pt(total_width), height=pt(total_height))
    back_end = face_width + bleed
    front_start = back_end + spine
    place(leaf, box(0, 0, back_end, total_height), faces, 1,
          box(0, 0, back_end, total_height))
    place(leaf, box(back_end, 0, front_start, total_height), spine_pdf, 0, exact=True)
    place(leaf, box(front_start, 0, total_width, total_height), faces, 0,
          box(bleed, 0, face_width + 2 * bleed, total_height))
    leaf.set_bleedbox(leaf.rect)
    leaf.set_trimbox(box(bleed, bleed, total_width - bleed, total_height - bleed))
    return output


def crop_marks(leaf, trim, bleed):
    start, end = pt(1), pt(6)
    for x, bleed_x, horizontal in ((trim.x0, bleed.x0, -1), (trim.x1, bleed.x1, 1)):
        for y, bleed_y, vertical in ((trim.y0, bleed.y0, -1), (trim.y1, bleed.y1, 1)):
            leaf.draw_line((bleed_x + horizontal * start, y), (bleed_x + horizontal * end, y), width=.25)
            leaf.draw_line((x, bleed_y + vertical * start), (x, bleed_y + vertical * end), width=.25)


def office_copy(source, paper, duplex, folds=()):
    output = pdf.open()
    paper_w, paper_h = map(pt, paper)
    for number, original in enumerate(source):
        bleed = original.bleedbox
        if bleed.width + 2 * pt(6) > paper_w or bleed.height + 2 * pt(6) > paper_h:
            output.close()
            raise ValueError(f"{paper[0]} × {paper[1]} mm paper cannot contain bleed and crop marks at 100%.")
        x = (paper_w - bleed.width) / 2 - bleed.x0
        y = (paper_h - bleed.height) / 2 - bleed.y0
        offset = (x, y, x, y)
        dest_bleed = bleed + offset
        dest_trim = original.trimbox + offset
        leaf = output.new_page(width=paper_w, height=paper_h)
        place(leaf, dest_bleed, source, number, bleed)
        leaf.set_bleedbox(dest_bleed)
        leaf.set_trimbox(dest_trim)
        crop_marks(leaf, dest_trim, dest_bleed)
        for fold in folds:
            fx = dest_trim.x0 + pt(fold)
            for edge, direction in ((dest_bleed.y0, -1), (dest_bleed.y1, 1)):
                leaf.draw_line((fx, edge + direction * pt(1)), (fx, edge + direction * pt(6)),
                               color=(0.45, 0.45, 0.45), width=0.4, dashes="[2 2] 0")
    mode = "/DuplexFlipLongEdge" if duplex else "/Simplex"
    output.xref_set_key(output.pdf_catalog(), "ViewerPreferences",
                        f"<< /PrintScaling /None /Duplex {mode} >>")
    return output


def size_mm(rect):
    return [round(value / PT_PER_MM, 3) for value in rect]


def pdf_summary(path):
    with pdf.open(path) as doc:
        pages = []
        for index, page in enumerate(doc, 1):
            resolution = []
            for info in page.get_image_info():
                a, b, c, d, _, _ = info["transform"]
                placed = (math.hypot(a, b), math.hypot(c, d))
                if min(placed) > 0:
                    resolution.append(round(min(72 * info["width"] / placed[0],
                                                72 * info["height"] / placed[1])))
            pages.append({"pdf_page": index,
                          "media_mm": size_mm(page.mediabox),
                          "crop_mm": size_mm(page.cropbox),
                          "trim_mm": size_mm(page.trimbox),
                          "bleed_mm": size_mm(page.bleedbox),
                          "min_effective_ppi": min(resolution, default=None),
                          "image_placements": len(resolution),
                          "font_names": sorted({item[3] for item in page.get_fonts()})})
        return {"page_count": len(doc), "bookmarks": doc.get_toc(), "pages": pages}
