"""Strict v050 projection plus evidence-bound source continuations and paragraph layout."""
from html import unescape
from pathlib import Path
import re
import shutil
import subprocess

from engine import epub_content, epub_package, qc
from engine.v050.document import digest, save_json
from engine.v050.export import render_book as base_render, configure_pandoc, _validate_images
from .augment import verify_augmentation
from .facsimile import prepare_figures
from .layout import apply_projection
from .punctuation import apply_punctuation_to_markdown


def render_book(document, prepared, normalize_punctuation=False):
    replacements, _, figures = prepare_figures(document, prepared)
    return _render(document, prepared, replacements, figures, normalize_punctuation)


def _render(document, prepared, replacements, figures, normalize_punctuation=False):
    markdown, navigation, ledger = _project(document, prepared, replacements, figures)
    if normalize_punctuation:
        markdown, ledger, stats = apply_punctuation_to_markdown(markdown, ledger, prepared)
        ledger["punctuation_stats"] = stats
        rows = {row["source_id"]: row for row in ledger["blocks"]}
        for entry in navigation:
            sid = entry["source_id"]
            row = rows[sid]
            if not row.get("punctuation_changes"):
                continue
            heading = markdown[slice(*row["span"])]
            prefix, suffix = "#" * entry["level"] + " ", " {#src-" + sid[:20] + "}"
            if not heading.startswith(prefix) or not heading.endswith(suffix):
                raise ValueError("normalized heading does not match its source projection")
            # Reverse the base exporter's literal Markdown escaping, not the
            # punctuation pass: the rebased span is the authoritative title.
            entry["text"] = unescape(re.sub(r"\\([!-~])", r"\1", heading[len(prefix):-len(suffix)]))
    return markdown, navigation, ledger


def _project(document, prepared, replacements, figures):
    markdown, navigation, ledger = base_render(document, prepared, facsimiles=replacements)
    if figures:
        ledger["facsimiles"] = figures
    augmentation = document.get("augmentation")
    if not augmentation:
        markdown, ledger = apply_projection(document, prepared, markdown, ledger)
        return markdown, navigation, ledger
    verify_augmentation(document)
    sources = {b["source_id"]: b for b in document["blocks"]}
    rows = {b["source_id"]: b for b in ledger["blocks"]}
    ordered = [b["source_id"] for b in document["blocks"]]
    for sid in ordered:
        source, row = sources[sid], rows[sid]
        row["origin"] = source.get("origin", "mineru_original")
        if sid not in augmentation["added_source_ids"]:
            continue
        row.update(evidence_id=source["evidence_id"], reviewer=source["reviewer"], evidence=source["evidence"],
                   parent_input_digest=augmentation["parent_input_digest"], derived_order=True,
                   augmentation_manifest_sha256=augmentation["manifest_sha256"])
        if source.get("origin") == "runtime_model":
            row["runtime_provenance"] = source["runtime_provenance"]
        relation = source["relation"]
        row["relation"] = relation
        if relation["kind"] == "independent":
            continue
        anchor = relation["anchor_source_id"]
        if ordered.index(sid) == 0 or ordered[ordered.index(sid) - 1] != anchor:
            raise ValueError("manual continuation sources are not immediately adjacent")
        previous = rows[anchor]
        if (row["role"] not in {"body", "toc_entry"} or previous["role"] not in {"body", "toc_entry"}
                or row["disposition"] != "rendered" or previous["disposition"] != "rendered"
                or row["page"] != previous["page"] or "<" in sources[anchor]["text"]):
            raise ValueError("manual continuation crosses a protected source role/structure")
        left, right = previous["span"][1], row["span"][0]
        if markdown[left:right] != "\n\n":
            raise ValueError("manual continuation requires an exact independent-paragraph whitespace seam")
        separator = relation["separator"]
        delta = len(separator) - (right - left)
        markdown = markdown[:left] + separator + markdown[right:]
        for other in ledger["blocks"]:
            if "span" in other and other["span"][0] >= right:
                other["span"] = [value + delta for value in other["span"]]
        row.update(joined=True, continuation_of=anchor, join_separator=separator)
    # The transformation only changes seams outside source spans. Every source
    # must retain exactly the bytes proved by the initial strict projection.
    for row in ledger["blocks"]:
        if "span" in row:
            a, b = row["span"]
            if digest(markdown[a:b]) != row["rendered_sha256"]:
                raise ValueError("manual continuation changed source projection bytes")
    if len(rows) != len(sources) or set(rows) != set(sources):
        raise ValueError("derived projection source identity mismatch")
    ledger.update(contract="v060_manual_derived_projection_v1", original_input_digest=augmentation["parent_input_digest"],
                  derived_input_digest=document["input_digest"], augmentation_manifest_sha256=augmentation["manifest_sha256"],
                  original_source_count=len(sources) - augmentation["count"],
                  manual_source_count=augmentation.get("manual_source_count", augmentation["count"]),
                  runtime_model_source_count=augmentation.get("runtime_model_source_count", 0),
                  markdown_sha256=digest(markdown))
    markdown, ledger = apply_projection(document, prepared, markdown, ledger)
    return markdown, navigation, ledger


def export_book(document, prepared, destination, *, title, author="", make_epub=True, normalize_punctuation=False):
    if not (normalize_punctuation or document.get("facsimiles") or document.get("augmentation")
            or prepared.get("source_layout")):
        from engine.v050.export import export_book as original_export
        return original_export(document, prepared, destination, title=title, author=author, make_epub=make_epub)
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    replacements, figure_assets, figures = prepare_figures(document, prepared)
    markdown, navigation, ledger = _render(document, prepared, replacements, figures, normalize_punctuation)
    assets = Path(document["assets_root"]).resolve()
    for relative, expected in document["input_hashes"].get("assets", {}).items():
        source, target = (assets / relative).resolve(), (destination / relative).resolve()
        if not source.is_relative_to(assets) or not target.is_relative_to(destination) or digest(source.read_bytes()) != expected:
            raise ValueError("derived export original asset mismatch")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    asset_hashes = document["input_hashes"].get("assets", {}).copy()
    for relative, data in figure_assets.items():
        target = (destination / relative).resolve()
        if relative in asset_hashes or not target.is_relative_to(destination):
            raise ValueError("facsimile asset collides with an existing resource or escapes output")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        asset_hashes[relative] = digest(data)
    _validate_images(markdown, dict(assets_root=destination, input_hashes=dict(assets=asset_hashes)))
    md = destination / "book.md"
    md.write_text(markdown, encoding="utf-8", newline="")
    save_json(destination / "book.sources.json", ledger)
    save_json(destination / "navigation.json", navigation)
    result = dict(markdown=str(md), sources=str(destination / "book.sources.json"), source_count=ledger["source_count"],
                  note_count=ledger["note_count"], navigation_count=len(navigation), package_verified=False)
    if normalize_punctuation:
        result["punctuation_stats"] = ledger["punctuation_stats"]
    if make_epub:
        result["pandoc"] = configure_pandoc()
        epub_content.markdown_manifest(md)
        epub = destination / "book.epub"
        subprocess.run([result["pandoc"]["path"], str(md), "-f", "markdown-smart", "-t", "epub3", "-o", str(epub),
            "--toc", "--toc-depth=6", "--metadata", "title=" + title, "--metadata", "author=" + author,
            "--metadata", "lang=zh-CN", "--resource-path", str(destination)], cwd=destination, check=True, capture_output=True)
        epub_package.remove_generated_frontmatter_heading(md, epub, title)
        epub_package.normalize_global_notes(md, epub)
        checks = dict(package=qc.qc(str(epub)), content=epub_content.verify(md, epub),
                      navigation=qc.verify_navigation_manifest(epub, navigation))
        save_json(destination / "checks.json", checks)
        if not all(check["passed"] for check in checks.values()):
            raise ValueError("derived actual EPUB checks failed")
        result.update(epub=str(epub), checks=checks, package_verified=True)
    return result
