"""Immutable MinerU inputs and a small, stable block representation.

The original Markdown remains an input artifact. No network model is needed to
load a document, and unsupported parser schemas are reported rather than guessed.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import zipfile

try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt


@contextmanager
def directory_lock(folder, name=".review.lock"):
    """Hold a nonblocking OS lock; process death releases it automatically."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if fcntl is None:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".pending")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def flatten(value, *, rows=False):
    """Preserve inline content; only explicit list/contents rows add separators."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return ("\n" if rows else "").join(flatten(item) for item in value)
    if not isinstance(value, dict):
        raise ValueError("unsupported MinerU content value")
    if value.get("image_path"):
        return "![](" + str(value["image_path"]).replace("\\", "/") + ")"
    if "content" in value and value['content'] not in (None, '', []):
        return flatten(value["content"], rows=value.get("type") in ("index", "list"))
    if 'text' in value and value['text'] not in (None, ''):
        return str(value["text"])
    if value.get("html"):
        return str(value["html"])
    if 'content' in value:
        return ''
    raise ValueError("unsupported MinerU content object: " + ",".join(sorted(value)))


def _inside(path: Path, root: Path):
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("resource escapes its input directory")
    return path


def load_document(folder, pdf=None):
    folder = Path(folder).resolve()
    extracted = folder / "extracted" if (folder / "extracted").is_dir() else folder
    md = extracted / "markdown.md"
    candidates = sorted(extracted.glob("*middle*.json"))
    if len(candidates) != 1 or not md.is_file():
        raise ValueError("expected markdown.md and exactly one *middle*.json in input/extracted")
    if pdf is None:
        pdfs = list(folder.glob("*.pdf"))
        if not pdfs and extracted == folder:
            pdfs = list(folder.parent.glob("*.pdf"))
        if len(pdfs) != 1:
            raise ValueError("supply one original PDF with --pdf")
        pdf = pdfs[0]
    pdf = Path(pdf).resolve()
    if not pdf.is_file():
        raise ValueError("original PDF is missing")
    import pymupdf
    with pymupdf.open(pdf) as handle:
        page_count = len(handle)
    raw_bytes = candidates[0].read_bytes()
    raw = json.loads(raw_bytes)
    pages = raw.get("pages") if isinstance(raw, dict) else raw
    if not isinstance(pages, list):
        raise ValueError("unsupported MinerU schema: expected pages with page_idx and blocks")
    document_id = digest(raw_bytes)
    blocks, warnings, seen = [], [], set()
    for page in pages:
        number = page.get("page_idx")
        if type(number) is not int or number < 0 or number >= page_count or number in seen:
            raise ValueError("invalid or duplicate physical page index")
        seen.add(number)
        for order, item in enumerate(page.get("blocks", [])):
            kind = item.get("type", "text")
            bbox = item.get("bbox")
            valid_box = (isinstance(bbox, list) and len(bbox) == 4
                         and all(type(x) in (int, float) and 0 <= x <= 1 for x in bbox)
                         and bbox[0] < bbox[2] and bbox[1] < bbox[3])
            if not valid_box:
                warnings.append(dict(kind="missing_geometry", page=number, order=order))
                bbox = None
            text = flatten(item, rows=kind in ("index", "list"))
            source_id = digest(f"{document_id}:{number}:{order}")
            blocks.append(dict(source_id=source_id, page=number, order=order,
                kind=kind, text=text, bbox=bbox, level=item.get("level"),
                continues_prev=item.get("continues_prev", False), raw=item))
    for page in range(page_count):
        if not any(b["page"] == page for b in blocks):
            warnings.append(dict(kind="empty_parser_page", page=page))
    blocks.sort(key=lambda b: (b["page"], b["order"]))
    assets = {}
    for file in sorted((extracted / "images").rglob("*")) if (extracted / "images").exists() else []:
        if file.is_file():
            _inside(file, extracted)
            assets[file.relative_to(extracted).as_posix()] = digest(file.read_bytes())
    hashes = dict(pdf=digest(pdf.read_bytes()), markdown=digest(md.read_bytes()),
                  middle=document_id, assets=assets)
    return dict(document_id=document_id, input_digest=digest(canonical(hashes)),
        input_hashes=hashes, pdf=str(pdf), input_folder=str(folder),
        assets_root=str(extracted), markdown=md.read_text(encoding="utf-8-sig"),
        blocks=blocks, page_count=page_count, warnings=warnings,
        parser_metadata=raw.get("metadata", {}) if isinstance(raw, dict) else {})


def ingest(pdf, destination, *, executable=None):
    """Run the existing local MinerU CLI once, with an exact input receipt."""
    pdf, destination = Path(pdf).resolve(), Path(destination).resolve()
    if not pdf.is_file():
        raise ValueError("PDF does not exist")
    if destination == pdf.parent or pdf.is_relative_to(destination):
        raise ValueError("use a dedicated parser output directory outside the source PDF")
    with directory_lock(destination, '.parse.lock'):
        return _ingest(pdf, destination, executable=executable)


def _ingest(pdf, destination, *, executable=None):
    receipt_path = destination / "parse-receipt.json"
    pdf_digest = digest(pdf.read_bytes())
    if receipt_path.is_file():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt.get("pdf_sha256") != pdf_digest:
            raise ValueError("parser cache belongs to a different PDF")
        result = Path(receipt["input_folder"])
        _inside(result, destination)
        loaded = load_document(result, pdf)
        if loaded["input_digest"] != receipt.get("input_digest"):
            raise ValueError("parser cache content changed")
        return result
    if any(p.name != '.parse.lock' for p in destination.iterdir()):
        raise ValueError("uncommitted parser output exists; inspect it before re-running MinerU")
    venv = Path(os.environ.get("MINERU_VENV", str(Path.home() / "mineru-venv")))
    executable = executable or shutil.which("mineru-kit") or str(venv / "Scripts/mineru-kit.exe")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", MINERU_MODEL_SOURCE="modelscope",
               MINERU_MODEL_VLM_SERVER_URL="", MINERU_MODEL_VLM_API_KEY="",
               MINERU_LLM_AIDED_FEATURES_TITLE_LEVELING="false",
               MINERU_LLM_AIDED_FEATURES_CROSS_PAGE_TABLE_CELL_MERGE="false")
    env.pop("PYTHONPATH", None)
    command = [str(executable), "parse", str(pdf), "-o", str(destination), "-f", "zip", "--tier", "standard"]
    started = time.monotonic()
    subprocess.run(command, check=True, env=env)
    archives = list(destination.glob("*.zip"))
    if len(archives) != 1:
        raise ValueError("MinerU must produce exactly one archive")
    extraction = destination / "extracted"
    extraction.mkdir()
    with zipfile.ZipFile(archives[0]) as archive:
        for info in archive.infolist():
            _inside(extraction / info.filename, extraction)
        archive.extractall(extraction)
    roots = sorted({p.parent for p in extraction.rglob("markdown.md")})
    if len(roots) != 1:
        raise ValueError("MinerU archive must contain exactly one markdown.md")
    result = roots[0]
    loaded = load_document(result, pdf)
    save_json(receipt_path, dict(pdf_sha256=pdf_digest, input_folder=str(result),
        command=command, input_digest=loaded["input_digest"], elapsed_seconds=time.monotonic() - started,
        inference="local", external_aided_features=False))
    return result
