"""Project a model-confirmed manuscript from its original PDF region."""
from pathlib import Path

import pymupdf

from engine.v050.document import digest
from engine.v050.export import inline


def _contains(outer, inner):
    return (isinstance(outer, (list, tuple)) and len(outer) == 4
            and isinstance(inner, (list, tuple)) and len(inner) == 4
            and all(type(n) in (int, float) for n in (*outer, *inner))
            and outer[0] <= inner[0] < inner[2] <= outer[2]
            and outer[1] <= inner[1] < inner[3] <= outer[3])


def validate_scope(document, blocks, item):
    """Require the actual reviewed PDF crop, unchanged sources and intact neighbors."""
    provenance = item["runtime_provenance"]
    page = item["physical_page"]
    box = item["bbox"]
    if (item.get("classification") != "handwritten_facsimile" or provenance["origin"] != "runtime_model"
            or type(page) is not int or not 1 <= page <= document["page_count"]
            or provenance["physical_page"] != page or provenance["pdf_sha256"] != document["input_hashes"]["pdf"]
            or not _contains((0, 0, 1, 1), box) or not _contains(provenance["crop_box"], box)):
        raise ValueError("facsimile requires a model-confirmed region of the original page")
    evidence = item["evidence"]
    path = Path(evidence["path"])
    if (evidence["sha256"] != provenance["image_sha256"] or not path.is_file()
            or digest(path.read_bytes()) != evidence["sha256"]):
        raise ValueError("facsimile review image evidence mismatch")
    ids = item["source_ids"]
    order = [b["source_id"] for b in blocks]
    if not ids or ids[0] not in order or item["loop_source_id"] not in ids:
        raise ValueError("facsimile lacks its nominated loop source")
    start = order.index(ids[0])
    if order[start:start + len(ids)] != ids:
        raise ValueError("facsimile sources must be contiguous in reading order")
    for block in blocks[start:start + len(ids)]:
        if (block["page"] != page - 1 or not _contains(box, block["bbox"])
                or item["source_text_sha256"].get(block["source_id"]) != digest(block["text"])
                or block.get("footnote") or block.get("note_ref_spans") or block.get("omitted")
                or block.get("within_source_paragraph_breaks")
                or block.get("role") not in {"body", "heading", "inset_title", "heading_prefix", "frontmatter",
                                             "reference", "toc", "toc_entry", "list", "footnote", "caption"}
                or (block.get("role") in {"caption", "footnote", "toc", "toc_entry", "list"}
                    and block["source_id"] != item["loop_source_id"])
                or any(block.get(key) and block[key] not in ids
                       for key in ("heading_prefix_source_id", "heading_source_id"))):
            raise ValueError("facsimile source differs from the reviewed visible region")
    caption_id = item.get("caption_source_id")
    if caption_id:
        index = start + len(ids)
        if index >= len(blocks) or order[index] != caption_id:
            raise ValueError("facsimile caption must immediately follow its image")
        caption = blocks[index]
        if (caption["page"] != page - 1 or caption.get("omitted") or caption.get("footnote")
                or caption.get("note_ref_spans") or not caption["text"].strip()):
            raise ValueError("facsimile caption has a conflicting source decision")


def prepare_figures(document, prepared):
    """Return projection instructions, original pixels and a per-figure evidence ledger."""
    replacements, assets, figures = {}, {}, []
    groups = document.get("facsimiles", [])
    if not groups:
        return replacements, assets, figures
    if digest(Path(document["pdf"]).read_bytes()) != document["input_hashes"]["pdf"]:
        raise ValueError("facsimile original PDF has changed")
    blocks = prepared["blocks"]
    by_id = {b["source_id"]: b for b in blocks}
    with pymupdf.open(document["pdf"]) as pdf:
        for group in groups:
            validate_scope(document, blocks, group)
            ids, caption_id = group["source_ids"], group.get("caption_source_id")
            if set(replacements).intersection([*ids, caption_id]):
                raise ValueError("overlapping facsimile review groups")
            page = pdf[group["physical_page"] - 1]
            x0, y0, x1, y1 = group["bbox"]
            rect = page.rect
            clip = pymupdf.Rect(rect.x0 + x0 * rect.width, rect.y0 + y0 * rect.height,
                                rect.x0 + x1 * rect.width, rect.y0 + y1 * rect.height)
            scale = min(300 / 72, 4096 / max(clip.width, clip.height))
            pix = page.get_pixmap(clip=clip, matrix=pymupdf.Matrix(scale, scale), alpha=False)
            data = pix.tobytes("png")
            checksum = digest(data)
            relative = f"facsimiles/{checksum}.png"
            assets[relative] = data
            anchor = ids[0]
            for sid in ids:
                replacements[sid] = dict(disposition="facsimile_member", anchor=anchor)
            caption = inline(" ".join(by_id[caption_id]["text"].splitlines()).strip()) if caption_id else ""
            # Paginated readers may ignore viewport units and slice large images across screens.
            # Size only the displayed crop; retain its full resolution in the EPUB.
            display_px = max(1, min(400, round(clip.height * 96 / 72)))
            style = f"height:{display_px}px;max-height:75vh;width:auto;max-width:100%"
            replacements[anchor].update(disposition="facsimile_image",
                                        markdown=f'![{caption}]({relative}){{style="{style}"}}')
            if caption_id:
                replacements[caption_id] = dict(disposition="facsimile_caption", anchor=anchor, caption_markup=caption)
            figures.append(dict(**group, image_path=relative, image_sha256=checksum,
                                image_width=pix.width, image_height=pix.height))
    return replacements, assets, figures
