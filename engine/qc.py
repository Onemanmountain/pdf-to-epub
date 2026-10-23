# -*- coding: utf-8 -*-
"""
qc.py — Phase 4 EPUB 自动质检：
  ① zip 结构：mimetype 第一且不压缩；container.xml / content.opf 可解析
  ② manifest 引用的文件（图片/样式）全部存在
  ③ TOC 落点对账：每个目录项的目标文件里能找到（规范化后的）目录文字
CLI: python -m engine.qc --epub book.epub [--report qc.json]
"""
import argparse, json, re, sys, zipfile
import xml.etree.ElementTree as ET
import posixpath
from collections import Counter
from urllib.parse import unquote, urlsplit

XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"


def _xhtml_errors(name, tree):
    errors = []
    if tree.tag != f"{{{XHTML_NS}}}html":
        errors.append(f"{name}: 根元素不是 XHTML 命名空间的 html")
    allowed = {XHTML_NS, "http://www.w3.org/2000/svg", "http://www.w3.org/1998/Math/MathML"}
    for element in tree.iter():
        namespace = element.tag[1:].split("}", 1)[0] if element.tag.startswith("{") else ""
        if namespace not in allowed:
            errors.append(f"{name}: 非法内容命名空间 {element.tag}")
        for attribute in element.attrib:
            if attribute.startswith("{"):
                attr_namespace = attribute[1:].split("}", 1)[0]
                if attr_namespace not in allowed | {EPUB_NS, "http://www.w3.org/XML/1998/namespace", "http://www.w3.org/1999/xlink"}:
                    errors.append(f"{name}: 非法属性命名空间 {attribute}")
    return errors


def _footnote_errors(trees):
    contents = {name: tree for name, tree in trees.items()
                if tree.tag == f"{{{XHTML_NS}}}html"}
    anchors = {name: Counter(element.get("id") or element.get("{http://www.w3.org/XML/1998/namespace}id")
                            for element in tree.iter()) for name, tree in contents.items()}
    errors = []
    for name, tree in contents.items():
        for element in tree.iter():
            types = element.get(f"{{{EPUB_NS}}}type", "").split()
            roles = element.get("role", "").split()
            if "noteref" not in types and not {"doc-noteref", "doc-backlink"}.intersection(roles):
                continue
            href = element.get("href", "")
            try:
                target = urlsplit(href)
            except ValueError:
                errors.append(f"{name}: 非法脚注 href {href!r}")
                continue
            if target.scheme or target.netloc or target.query or not target.fragment:
                errors.append(f"{name}: 脚注 href 必须指向包内唯一锚点 {href!r}")
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(target.path))) if target.path else name
            fragment = unquote(target.fragment)
            count = anchors.get(path, {}).get(fragment, 0)
            if count != 1:
                errors.append(f"{name}: {href!r} -> {path}#{fragment} 锚点命中 {count} 处（要求唯一）")
    return errors

sys.stdout.reconfigure(encoding="utf-8")


def norm(s):
    return re.sub(r"[\s，。,.、·:：;；\"'“”‘’《》<>!\[\]【】?？#*]", "", s or "")


def strip_tags(html):
    return re.sub(r"<[^>]+>", "", html)


def qc(epub_path, report_path=None):
    checks = []
    def ck(name, okv, detail=""):
        checks.append({"name": name, "ok": bool(okv), "detail": detail})
        print(f"  {'✓' if okv else '✗'} {name} {detail}")

    z = zipfile.ZipFile(epub_path)
    names = z.namelist()
    # EPUB 的内容与 XML 资源必须严格解析，HTML 容错恢复不能代替语法验收。
    trees, syntax_errors = {}, []
    for name in names:
        if name.lower().endswith((".xhtml", ".html", ".xml", ".opf", ".ncx", ".svg")):
            try:
                trees[name] = ET.fromstring(z.read(name))
            except (ET.ParseError, ValueError) as error:
                syntax_errors.append(f"{name}: {error}")
    ck("全部 XHTML/HTML/XML 严格语法", not syntax_errors, "; ".join(syntax_errors))
    namespace_errors = [error for name, tree in trees.items()
                        if name.lower().endswith((".xhtml", ".html"))
                        for error in _xhtml_errors(name, tree)]
    ck("XHTML 标签命名空间", not namespace_errors, "; ".join(namespace_errors))

    # v0.3.2 内容安检：错误签名绝不允许进入成品（0.3.1 事故：ollama 死机后错误串被写进正文）
    import re as _re
    ERR_SIG = _re.compile(r"<error |urlopen error|Traceback \(most recent call last\)")
    hits = []
    for n in names:
        if n.endswith((".xhtml", ".html")):
            import html
            txt = html.unescape(z.read(n).decode("utf-8", "ignore"))
            m = ERR_SIG.search(txt)
            if m:
                hits.append(f"{n}: {m.group(0)}")
    ck("内容无错误签名（<error>/urlopen/Traceback）", not hits, "; ".join(hits[:3]))
    first = z.infolist()[0]
    ck("mimetype 为第一项", first.filename == "mimetype", first.filename)
    ck("mimetype 不压缩", first.compress_type == zipfile.ZIP_STORED,
       f"compress_type={first.compress_type}")

    # container -> opf
    try:
        cont = ET.fromstring(z.read("META-INF/container.xml"))
        opf_path = cont.iter("{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
        opf_path = next(r.get("full-path") for r in opf_path)
        if not opf_path:
            raise ValueError("rootfile 缺少 full-path")
        ck("container.xml -> opf", True, opf_path)
    except Exception as e:
        ck("container.xml -> opf", False, str(e)[:80])
        z.close()
        return _finish(checks, report_path)

    base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
    try:
        opf = ET.fromstring(z.read(opf_path))
    except (ET.ParseError, KeyError, ValueError) as error:
        ck("OPF 严格语法", False, f"{opf_path}: {error}")
        z.close()
        return _finish(checks, report_path)
    ns = {"opf": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/"}
    manifest = {m.get("id"): m.get("href") for m in opf.iter("{http://www.idpf.org/2007/opf}item")}
    missing = [h for h in manifest.values() if h and (base + h) not in names]
    ck("manifest 引用文件全部存在", not missing, f"缺失 {len(missing)} 个" if missing else f"共 {len(manifest)} 项")

    # 扩展名不具有强制性，manifest 声明为 XML/XHTML 的资源也必须验收。
    declared_errors = []
    for item in opf.iter("{http://www.idpf.org/2007/opf}item"):
        media = item.get("media-type", "")
        href = item.get("href", "")
        if not href or not (media.endswith("+xml") or media in {"application/xml", "text/xml", "text/html"}):
            continue
        name = posixpath.normpath(posixpath.join(base, unquote(urlsplit(href).path)))
        if name in names and name not in trees:
            try:
                trees[name] = ET.fromstring(z.read(name))
            except (ET.ParseError, ValueError) as error:
                declared_errors.append(f"{name}: {error}")
        if name in trees and media in {"application/xhtml+xml", "text/html"}:
            declared_errors.extend(_xhtml_errors(name, trees[name]))
    ck("manifest XML/XHTML 资源严格语法及命名空间", not declared_errors, "; ".join(declared_errors))
    footnote_errors = _footnote_errors(trees)
    ck("脚注 href 锚点唯一对应（含跨文件）", not footnote_errors, "; ".join(footnote_errors))

    # 找 nav（EPUB3 properties=nav 或 NCX）
    nav_href = next((h for m in opf.iter("{http://www.idpf.org/2007/opf}item")
                     if m.get("properties") == "nav" for h in [m.get("href")]), None)
    toc_entries = []
    if nav_href and (base + nav_href) in names:
        html = z.read(base + nav_href).decode("utf-8", "replace")
        toc_entries = re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)
    ncx = next((base + h for h in manifest.values() if h and h.endswith(".ncx")), None)
    if not toc_entries and ncx and ncx in names:
        xml = z.read(ncx).decode("utf-8", "replace")
        toc_entries = re.findall(r'<content[^>]+src="([^"]+)"[^>]*/?>.*?<text>(.*?)</text>', xml, re.S)
        toc_entries = [(h, t) for h, t in toc_entries]
    ck("找到目录条目", len(toc_entries) > 0, f"{len(toc_entries)} 条")

    # TOC 落点对账（剔除 pandoc 自动生成的样板条目：Title Page / Table of Contents 及自指项）
    BOILER = {"titlepage", "tableofcontents", "标题页", "目录"}
    mism = []
    file_cache = {}
    nav_self = (base + nav_href) if nav_href else None
    for href, label in toc_entries:
        if norm(strip_tags(label)).lower() in BOILER:
            continue
        fpath = href.split("#")[0]
        full = base + fpath if not fpath.startswith(base) else fpath
        if not fpath or full == nav_self:
            continue  # 自指/空锚（TOC 页指向自身）
        if full not in names:
            mism.append({"label": label, "reason": f"目标文件不存在 {fpath}"})
            continue
        if full not in file_cache:
            file_cache[full] = norm(strip_tags(z.read(full).decode("utf-8", "replace")))
        if norm(strip_tags(label)) and norm(strip_tags(label)) not in file_cache[full]:
            mism.append({"label": strip_tags(label).strip()[:30], "reason": "目标文件内找不到目录文字"})
    ck("TOC 落点对账", not mism, f"不符 {len(mism)} 条" if mism else f"{len(toc_entries)} 条全部命中")
    z.close()
    return _finish(checks, report_path, mism)


def _finish(checks, report_path, mism=None):
    passed = all(c["ok"] for c in checks)
    result = {"passed": passed, "checks": checks, "toc_mismatches": mism or []}
    print(f"[qc] {'通过' if passed else '未通过'}")
    if report_path:
        with open(report_path, "w", encoding="utf-8") as report:
            json.dump(result, report, ensure_ascii=False, indent=2)
        print(f"[qc] 报告 -> {report_path}")
    return result


def verify_navigation_manifest(epub_path,expected):
    """Exact proved membership/order/depth and unique actual heading landing."""
    errors=[];actual=[];targets=[]
    with zipfile.ZipFile(epub_path) as archive:
        container=ET.fromstring(archive.read('META-INF/container.xml'))
        opf_path=next(e.get('full-path') for e in container.iter() if e.tag.endswith('}rootfile'))
        opf=ET.fromstring(archive.read(opf_path));base=posixpath.dirname(opf_path)
        nav_item=next(e for e in opf.iter() if e.tag.endswith('}item') and 'nav' in e.get('properties','').split())
        nav_path=posixpath.normpath(posixpath.join(base,nav_item.get('href')))
        nav=ET.fromstring(archive.read(nav_path))
        tocs=[e for e in nav.iter(f'{{{XHTML_NS}}}nav') if 'toc' in e.get(f'{{{EPUB_NS}}}type','').split()]
        if len(tocs)!=1:return dict(passed=False,errors=['navigation must have exactly one TOC'])
        toc=tocs[0]
        def walk(ol,depth):
            for li in ol:
                if li.tag!=f'{{{XHTML_NS}}}li':errors.append('unregistered navigation list child');continue
                children=list(li)
                if (len(li.findall(f'{{{XHTML_NS}}}a'))!=1 or len(li.findall(f'{{{XHTML_NS}}}ol'))>1
                        or any(c.tag not in (f'{{{XHTML_NS}}}a',f'{{{XHTML_NS}}}ol') for c in children)):
                    errors.append('navigation item has unregistered children/anchors');continue
                anchor=li.find(f'{{{XHTML_NS}}}a')
                if anchor is None:errors.append('navigation item has no direct anchor');continue
                url=urlsplit(anchor.get('href',''))
                if url.scheme or url.netloc or url.query:
                    errors.append('navigation target is not a package anchor');continue
                path=posixpath.normpath(posixpath.join(posixpath.dirname(nav_path),unquote(url.path)))
                if path==nav_path:
                    if li.find(f'{{{XHTML_NS}}}ol') is not None:errors.append('generated self TOC has unproved children')
                    continue
                try:document=ET.fromstring(archive.read(path))
                except (KeyError,ET.ParseError):errors.append('navigation target document absent/invalid');continue
                # Pandoc's generated metadata title page is outside the book
                # source universe and is identified by its document semantics.
                if any('titlepage' in e.get(f'{{{EPUB_NS}}}type','').split() for e in document.iter()):
                    if li.find(f'{{{XHTML_NS}}}ol') is not None:errors.append('generated title page has unproved navigation children')
                    continue
                fragment=unquote(url.fragment)
                hits=[e for e in document.iter() if fragment and (e.get('id')==fragment or e.get('{http://www.w3.org/XML/1998/namespace}id')==fragment)]
                if len(hits)!=1:errors.append('navigation fragment does not identify exactly one element');continue
                target=hits[0];local=target.tag.rsplit('}',1)[-1]
                if local not in ('h1','h2','h3','h4','h5','h6'):
                    headings=[e for e in target if e.tag.rsplit('}',1)[-1] in ('h1','h2','h3','h4','h5','h6')]
                    if local not in ('section','div') or len(headings)!=1:
                        errors.append('navigation anchor does not land on its own heading');continue
                    target=headings[0];local=target.tag.rsplit('}',1)[-1]
                actual.append(dict(level=depth,text=''.join(anchor.itertext()),heading_level=int(local[1:]),heading_text=''.join(target.itertext())))
                targets.append((path,fragment))
                nested=li.find(f'{{{XHTML_NS}}}ol')
                if nested is not None:walk(nested,depth+1)
        if len(toc.findall(f'{{{XHTML_NS}}}ol'))!=1:errors.append('TOC must have one direct ordered list')
        root_list=toc.find(f'{{{XHTML_NS}}}ol')
        if root_list is None:errors.append('navigation has no ordered member list')
        else:walk(root_list,1)
        ncx_item=next((e for e in opf.iter() if e.tag.endswith('}item') and e.get('media-type')=='application/x-dtbncx+xml'),None)
        if ncx_item is not None:
            ncx_path=posixpath.normpath(posixpath.join(base,ncx_item.get('href')))
            ncx=ET.fromstring(archive.read(ncx_path));ncx_members=[];ncx_targets=[]
            def ncx_walk(parent,depth):
                for point in parent:
                    if point.tag.rsplit('}',1)[-1]!='navPoint':continue
                    content=next((e for e in point if e.tag.rsplit('}',1)[-1]=='content'),None)
                    label=next((e for e in point if e.tag.rsplit('}',1)[-1]=='navLabel'),None)
                    if content is None or label is None:errors.append('NCX member lacks target/label');continue
                    url=urlsplit(content.get('src',''))
                    path=posixpath.normpath(posixpath.join(posixpath.dirname(ncx_path),unquote(url.path)))
                    if url.scheme or url.netloc or url.query:errors.append('NCX target is not a package anchor');continue
                    if path==nav_path:
                        if any(e.tag.rsplit('}',1)[-1]=='navPoint' for e in point):errors.append('generated NCX self TOC has unproved children')
                        continue
                    document=ET.fromstring(archive.read(path))
                    if any('titlepage' in e.get(f'{{{EPUB_NS}}}type','').split() for e in document.iter()):
                        if any(e.tag.rsplit('}',1)[-1]=='navPoint' for e in point):errors.append('generated NCX title page has unproved children')
                        continue
                    texts=[e for e in label if e.tag.rsplit('}',1)[-1]=='text']
                    if len(texts)!=1:errors.append('NCX member has no unique text label');continue
                    ncx_members.append((depth,''.join(texts[0].itertext())));ncx_targets.append((path,unquote(url.fragment)))
                    ncx_walk(point,depth+1)
            nav_map=next((e for e in ncx.iter() if e.tag.rsplit('}',1)[-1]=='navMap'),None)
            if nav_map is None:errors.append('NCX lacks its navigation member map')
            else:ncx_walk(nav_map,1)
            if ncx_members!=[(n['level'],n['text']) for n in expected] or ncx_targets!=targets:
                errors.append('NCX members/order/depth/anchors differ from proved EPUB navigation')
    projected=[(n['level'],n['text']) for n in expected]
    if [(n['level'],n['text']) for n in actual]!=projected:errors.append('navigation members/order/depth differ from proved book forest')
    if [(n['heading_level'],n['heading_text']) for n in actual]!=projected:errors.append('navigation heading landing text/depth differ from proved book forest')
    return dict(passed=not errors,expected_count=len(expected),actual_count=len(actual),errors=errors)


def verify_content_manifest(markdown_path,epub_path):
    """Compare every rendered glyph and the exact reciprocal note graph."""
    from .epub_content import verify
    return verify(markdown_path,epub_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epub", required=True)
    ap.add_argument("--report", default=None)
    args = ap.parse_args()
    r = qc(args.epub, args.report)
    sys.exit(0 if r["passed"] else 1)


if __name__ == "__main__":
    main()
