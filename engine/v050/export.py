"""Deterministic block serialization and actual EPUB integrity checks."""
from __future__ import annotations

from collections import Counter
import copy
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import unquote, urlsplit

from .document import digest, save_json


_PROTECTED = re.compile(r"(\[\^[A-Za-z0-9_-]+\]|!\[[^\]\n]*\]\([^\)\n]+\)|\$[^$\n]+\$|<sup>[^<>]+</sup>)")


class _Table(HTMLParser):
    """Preserve parser table semantics without accepting active HTML."""
    tags = {'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption',
            'br', 'p', 'b', 'i', 'em', 'strong', 'sup', 'sub'}
    attrs = {'rowspan', 'colspan', 'scope', 'align', 'valign', 'border', 'cellpadding', 'cellspacing'}

    def handle_starttag(self, tag, attrs):
        if tag not in self.tags or any(k not in self.attrs for k, v in attrs):
            raise ValueError('unsupported active or styled HTML in parser table')

    def handle_endtag(self, tag):
        if tag not in self.tags:
            raise ValueError('unsupported HTML in parser table')


def _validate_images(markdown, document):
    assets = Path(document['assets_root']).resolve()
    originals = document['input_hashes'].get('assets', {})
    for match in re.finditer(r'!\[[^\]\n]*\]\(([^\)\n]+)\)', markdown):
        name = match[1]
        parsed = urlsplit(name)
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError('image must refer to an original local asset')
        relative = unquote(parsed.path)
        file = (assets / relative).resolve()
        if not file.is_relative_to(assets):
            raise ValueError('image resource escapes its input directory')
        key = file.relative_to(assets).as_posix()
        if key not in originals or not file.is_file() or digest(file.read_bytes()) != originals[key]:
            raise ValueError('missing or changed original image resource: ' + key)


def configure_pandoc():
    """Use one supported writer for both production and round-trip validators."""
    candidates = [os.environ.get("PANDOC"), shutil.which("pandoc")]
    if os.name == "nt":
        candidates.append(str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Pandoc/pandoc.exe"))
    for candidate in dict.fromkeys(p for p in candidates if p):
        if not Path(candidate).is_file():
            continue
        result = subprocess.run([candidate, "--version"], capture_output=True, text=True, timeout=10)
        match = re.search(r"pandoc(?:\.exe)?\s+(\d+)\.(\d+)(?:\.(\d+))?", result.stdout)
        if result.returncode == 0 and match and tuple(int(p or 0) for p in match.groups()) >= (3, 6, 4):
            os.environ["PATH"] = str(Path(candidate).parent) + os.pathsep + os.environ.get("PATH", "")
            return dict(path=str(Path(candidate).resolve()), version=match[0])
    raise RuntimeError("Pandoc >= 3.6.4 is required; set PANDOC to its executable")


def inline(text):
    """Do not let literal OCR punctuation create lists, headings or HTML."""
    result = []
    for item in _PROTECTED.split(text):
        if _PROTECTED.fullmatch(item):
            result.append(item)
            continue
        item = item.replace('&', '&amp;')
        item = re.sub(r"([\\`*_[\]<>#^~|=+\-:$@%{}])", r"\\\1", item)
        item = re.sub(r"(?m)^(\s*)([-+]|\d+[.)])(?=\s)", lambda m: m[1] + ("\\" + m[2] if len(m[2]) == 1 else m[2][:-1] + "\\" + m[2][-1]), item)
        result.append(item)
    return "".join(result)


def _note_text(block):
    text = block["text"]
    edits = sorted(block.get("note_ref_spans", []), key=lambda x: x["start"])
    if any(a["end"] > b["start"] for a, b in zip(edits, edits[1:])):
        raise ValueError("footnote references overlap")
    for edit in reversed(edits):
        a, b = edit["start"], edit["end"]
        if not 0 <= a < b <= len(text) or text[a:b] != edit["literal"]:
            raise ValueError("footnote reference literal changed")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", str(edit["note_id"])):
            raise ValueError("unsafe note identity")
        text = text[:a] + f"[^{edit['note_id']}]" + text[b:]
    if not edits:
        text = block.get("display_text", text)
    return text


def render_book(document, prepared, *, facsimiles=None):
    blocks = prepared["blocks"]
    original = {b["source_id"]: b for b in document["blocks"]}
    if len(original) != len(document["blocks"]) or [b["source_id"] for b in blocks] != list(original):
        raise ValueError("source blocks were omitted, duplicated or reordered before export")
    refs = Counter(r["note_id"] for b in blocks for r in b.get("note_ref_spans", []))
    definitions = Counter(b["footnote"]["note_id"] for b in blocks if b.get("footnote"))
    if refs != definitions or any(n != 1 for n in refs.values()):
        raise ValueError("footnote references/definitions are not one-to-one")
    fragments, notes, ledger, navigation = [], [], [], []
    by_id = {b['source_id']: b for b in blocks}
    prefix_rows = {}
    heading_stack = []
    cursor = 0
    previous_body = False
    after_facsimile = False
    figure_offsets = {}
    for block in blocks:
        sid, role = block["source_id"], block.get("role", "body")
        before = original[sid]
        if block["text"] != before["text"] and prepared.get("reviewed_text_hashes", {}).get(sid) != digest(block["text"]):
            raise ValueError("substantive source text changed without a reviewed patch")
        if "display_text" in block and re.sub(r"\s", "", block["display_text"]) != re.sub(r"\s", "", block["text"]):
            raise ValueError("local display cleanup changed substantive characters")
        if (block["page"], block["order"]) != (before["page"], before["order"]):
            raise ValueError("source location changed")
        row = dict(source_id=sid, page=block["page"], order=block["order"],
                   original_text_sha256=digest(before["text"]), text_sha256=digest(block["text"]), role=role)
        replacement = (facsimiles or {}).get(sid)
        if replacement:
            anchor = replacement["anchor"]
            row.update(disposition=replacement["disposition"], facsimile_source_id=anchor)
            if sid == anchor:
                figure = replacement["markdown"]
                separator = "\n\n" if fragments else ""
                fragments.append(separator + figure)
                start = cursor + len(separator)
                cursor = start + len(figure)
                figure_offsets[anchor] = start
                row.update(span=[start, cursor], rendered_sha256=digest(figure))
            elif "caption_markup" in replacement:
                caption = replacement["caption_markup"]
                start = figure_offsets[anchor] + len("![")
                row.update(span=[start, start + len(caption)], rendered_sha256=digest(caption))
            ledger.append(row)
            previous_body = False
            after_facsimile = True
            continue
        if block.get("omitted"):
            reason = block.get("omission_reason")
            if not reason or role not in ("running_header", "running_footer", "page_number", "furniture", "running_furniture"):
                raise ValueError("unexplained or substantive source deletion")
            row.update(disposition="furniture_omitted", reason=reason, original_text=before["text"])
            ledger.append(row)
            continue
        if not block['text'].strip():
            row.update(disposition='empty_source', reason='empty source retained in ledger; no visible reading-flow content')
            ledger.append(row)
            continue
        heading = by_id.get(block.get('heading_source_id'))
        if (role == 'heading_prefix' and heading and heading.get('role') == 'heading'
                and not heading.get('omitted') and heading.get('heading_prefix_source_id') == sid
                and heading['page'] == block['page'] and heading['order'] == block['order'] + 1):
            prefix_rows[sid] = row
            continue
        if block.get("footnote"):
            note = block["footnote"]
            start = note["body_start"]
            if type(start) is not int or not 0 <= start < len(block["text"]):
                raise ValueError("invalid note body boundary")
            body = inline(block["text"][start:].strip()).replace("\n", "\n    ")
            text = f"[^{note['note_id']}]: {body}"
            notes.append((row, text))
            continue
        text = _note_text(block)
        folio=prepared.get('embedded_folios',{}).get(sid)
        if (folio and role=='body' and before['text'].endswith(folio['literal_suffix'])
                and block['text'].endswith(folio['literal_suffix'])
                and text.rstrip().endswith(folio['printed_label'])):
            text=text.rstrip()[:-len(folio['printed_label'])].rstrip()
            row['embedded_printed_folio']=folio
        if role == "heading":
            level = block.get("level") or 1
            if type(level) is not int or not 1 <= level <= 6:
                raise ValueError("invalid heading level")
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            rendered_level = min(6, heading_stack[-1][1] + 1) if heading_stack else 1
            heading_stack.append((level, rendered_level))
            level = rendered_level
            title = " ".join(text.splitlines()).strip()
            prefix = by_id.get(block.get('heading_prefix_source_id'))
            prefix_row = prefix_rows.pop(prefix['source_id'], None) if prefix else None
            prefix_text = ' '.join(prefix['text'].splitlines()).strip() if prefix_row else ''
            if prefix_text:
                title = prefix_text + ' ' + title
            text = "#" * level + " " + inline(title) + " {#src-" + sid[:20] + "}"
            navigation.append(dict(source_id=sid, level=level, text=title, page=block["page"]))
        elif role == 'inset_title':
            text='**'+inline(text)+'**'
        elif role == 'table' and text.lstrip().startswith('<table'):
            validator = _Table()
            validator.feed(text)
            validator.close()
        elif role == 'equation' and text.strip().startswith('$$') and text.strip().endswith('$$'):
            pass
        elif role == "toc":
            text = "  \n".join(inline(line) for line in text.splitlines())
        else:
            text = inline(text)
        join = bool(block.get("join_previous")) and not after_facsimile
        after_facsimile = False
        if join and (not previous_body or role != "body"):
            raise ValueError("paragraph join crosses a non-body boundary")
        separator = "\n\n" if fragments else ""
        if join:
            left = fragments[-1][-1:] if fragments else ""
            right = text[:1]
            if 'join_separator' in block:
                separator = block['join_separator']
                if not isinstance(separator, str) or re.search(r'\S|(?:\r?\n)[ \t]*(?:\r?\n)', separator):
                    raise ValueError('inherited paragraph separator must be whitespace without a blank line')
            else:
                separator = "" if left and right and re.fullmatch(r"[\u3400-\u9fff，。！？、；：‘’“”）】》]", left) and re.fullmatch(r"[\u3400-\u9fff，。！？、；：‘’“”（【《]", right) else " "
        fragments.append(separator + text)
        if role == 'heading' and prefix_row:
            a = cursor + len(separator) + level + 1
            rendered_prefix = inline(prefix_text)
            prefix_row.update(disposition='heading_member', span=[a, a + len(rendered_prefix)],
                              rendered_sha256=digest(rendered_prefix), heading_source_id=sid)
            ledger.append(prefix_row)
        row.update(disposition="rendered", span=[cursor + len(separator), cursor + len(separator) + len(text)],
                   rendered_sha256=digest(text), joined=join)
        cursor += len(separator) + len(text)
        ledger.append(row)
        previous_body = role == "body"
    for row, text in notes:
        fragments.append("\n\n" + text)
        row.update(disposition="footnote", span=[cursor + 2, cursor + 2 + len(text)], rendered_sha256=digest(text))
        cursor += 2 + len(text)
        ledger.append(row)
    markdown = "".join(fragments) + "\n"
    if prefix_rows:
        raise ValueError('heading prefix was not consumed by its adjacent heading')
    if len(ledger) != len(blocks) or {r["source_id"] for r in ledger} != set(original):
        raise ValueError("export lost a source")
    for row in ledger:
        if "span" in row:
            a, b = row["span"]
            if digest(markdown[a:b]) != row["rendered_sha256"]:
                raise ValueError("source projection range differs from written Markdown")
    return markdown, navigation, dict(contract="local_first_projection_v1", blocks=ledger,
        source_count=len(blocks), note_count=len(notes), original_input_digest=document["input_digest"],
        markdown_sha256=digest(markdown), mechanical_projection_complete=True,
        original_image_transcription_verified=False)


def export_book(document, prepared, destination, *, title, author="", make_epub=True):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    markdown, navigation, ledger = render_book(document, prepared)
    _validate_images(markdown, document)
    assets = Path(document["assets_root"])
    for relative, expected in document["input_hashes"].get("assets", {}).items():
        source, target = (assets / relative).resolve(), (destination / relative).resolve()
        if not source.is_relative_to(assets.resolve()) or not target.is_relative_to(destination):
            raise ValueError("image resource escapes its directory")
        if digest(source.read_bytes()) != expected:
            raise ValueError("source image changed during conversion")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    md = destination / "book.md"
    md.write_text(markdown, encoding="utf-8", newline="")
    save_json(destination / "book.sources.json", ledger)
    save_json(destination / "navigation.json", navigation)
    result = dict(markdown=str(md), sources=str(destination / "book.sources.json"),
                  source_count=ledger["source_count"], note_count=ledger["note_count"], navigation_count=len(navigation))
    if make_epub:
        result["pandoc"] = configure_pandoc()
        from engine import epub_content, epub_package, qc
        epub_content.markdown_manifest(md)
        epub = destination / "book.epub"
        subprocess.run([shutil.which("pandoc") or "pandoc", str(md), "-f", "markdown-smart", "-t", "epub3",
                        "-o", str(epub), "--toc", "--toc-depth=6", "--metadata", "title=" + title,
                        "--metadata", "author=" + author, "--metadata", "lang=zh-CN", "--resource-path", str(destination)],
                       cwd=destination, check=True, capture_output=True)
        epub_package.remove_generated_frontmatter_heading(md, epub, title)
        epub_package.normalize_global_notes(md, epub)
        checks = dict(package=qc.qc(str(epub)), content=epub_content.verify(md, epub),
                      navigation=qc.verify_navigation_manifest(epub, navigation))
        save_json(destination / "checks.json", checks)
        if not all(check["passed"] for check in checks.values()):
            raise ValueError("actual EPUB package/content/navigation checks failed; see checks.json")
        result.update(epub=str(epub), checks=checks, package_verified=True)
    else:
        result["package_verified"] = False
    return result
