"""Remove only a mechanically proved Pandoc-generated frontmatter heading.

Pandoc 3.6.4 EPUB.hs inserts a metadata-title h1 when the first input block is
not Header 1 / Div(Header...). This packaging artifact has no source identity
or book navigation authority. Original frontmatter blocks remain in place.
"""
import hashlib
import json
import os
import posixpath
import subprocess
import zipfile
import xml.etree.ElementTree as ET
from urllib.parse import unquote,urlsplit
from .qc import XHTML_NS,EPUB_NS


def normalize_global_notes(markdown_path,epub_path):
    """Rename only proved Pandoc note identities, keeping the association graph.

    Definition order and body reference order must independently agree with
    the Markdown rendering before any package bytes are changed.
    """
    from .epub_content import markdown_manifest,package_manifest,canonical,association_errors,target
    expected=markdown_manifest(markdown_path)
    actual,files,infos,spine=package_manifest(epub_path)
    errors=association_errors(expected)+association_errors(actual)
    if errors:raise ValueError('unproved note associations: '+ '; '.join(errors))
    if len(expected['notes'])!=len(actual['notes']) or len(expected['refs'])!=len(actual['refs']):
        raise ValueError('note/reference universe differs from Markdown')
    aliases={};ref_to_note={r['target']:r for r in actual['refs']}
    for n,(want,got) in enumerate(zip(expected['notes'],actual['notes']),1):
        if want['id']!=f'fn{n}':raise ValueError('Markdown note definitions are not in continuous reference order')
        aliases[got['key']]=want['id']
    for n,(want,got) in enumerate(zip(expected['refs'],actual['refs']),1):
        if want['id']!=f'fnref{n}' or want['label']!=str(n):raise ValueError('Markdown reference order is not continuous')
        if aliases.get(got['target'])!=want['target'][1]:raise ValueError('actual body reference identifies a different note')
        aliases[got['key']]=want['id']
    eb,en=canonical(expected);ab,an=canonical(actual,aliases)
    if eb!=ab or {k[1]:v for k,v in en.items()}!={aliases[k]:v for k,v in an.items()}:
        raise ValueError('actual glyphs/structure/notes differ before global note numbering')
    # Only the known writer-local ordinal or an already-global ordinal may be
    # renamed. Arbitrary malformed IDs/labels are never repaired into passing.
    local_counts={}
    for note in actual['notes']:
        origin=note['key'][0];local_counts[origin]=local_counts.get(origin,0)+1
        local_n=local_counts[origin];global_n=int(aliases[note['key']][2:])
        ref=ref_to_note[note['key']]
        valid=False
        for number in {local_n,global_n}:
            if note['id']==f'fn{number}' and ref['id']==f'fnref{number}' and ref['label']==str(number):valid=True
        if not valid:raise ValueError('note identity is not a known Pandoc ordinal')
        for back in [b for b in actual['backs'] if b['owner']==note['key']]:
            if back['label']!=note['id'][2:]:raise ValueError('generated backlink number differs from its definition')
    rename={**{n['key']:aliases[n['key']] for n in actual['notes']},
            **{r['key']:aliases[r['key']] for r in actual['refs']}}
    owned={id(n['element']) for n in actual['notes']}|{id(r['element']) for r in actual['refs']}
    for origin,tree in spine:
        authored={identity for e in tree.iter() if id(e) not in owned
                  for identity in (e.get('id'),e.get('{http://www.w3.org/XML/1998/namespace}id')) if identity}
        if any(new in authored for (path,_),new in rename.items() if path==origin):raise ValueError('global note ID collides with authored content')
        generated_links={id(r['element']) for r in actual['refs']}|{id(b['element']) for b in actual['backs']}
        for element in tree.iter():
            if element.get('{http://www.w3.org/XML/1998/namespace}id') and id(element) in owned:
                raise ValueError('generated note has an unproved alternate xml:id')
            if not element.get('href') or id(element) in generated_links:continue
            try:key=target(element.get('href'),origin)
            except ValueError:continue
            if key in rename and key[1]!=rename[key]:raise ValueError('ordinary link refers to a renamed note identity')
    def link(element,key):
        url=urlsplit(element.get('href',''));element.set('href',url._replace(fragment=rename[key]).geturl())
    def label(element,value):
        leaves=[e for e in element.iter() if (e.text or '').strip()]
        if len(leaves)!=1 or any((e.tail or '').strip() for e in element.iter() if e is not element):
            raise ValueError('unproved generated note label representation')
        leaves[0].text=value
    for note in actual['notes']:note['element'].set('id',rename[note['key']])
    for ref in actual['refs']:
        ref['element'].set('id',rename[ref['key']]);link(ref['element'],ref['target']);label(ref['element'],rename[ref['key']][5:])
    for back in actual['backs']:link(back['element'],back['target']);label(back['element'],rename[back['owner']][2:])
    ET.register_namespace('',XHTML_NS);ET.register_namespace('epub',EPUB_NS)
    changed={name:ET.tostring(tree,encoding='utf-8',xml_declaration=True) for name,tree in spine}
    # Validate the exact serialized candidate before atomically replacing the
    # original package, including the generated backlinks and global labels.
    temp=epub_path.with_suffix('.notes.tmp')
    try:
        with zipfile.ZipFile(temp,'w') as archive:
            for info in infos:archive.writestr(info,changed.get(info.filename,files[info.filename]))
        from .epub_content import verify
        checked=verify(markdown_path,temp)
        if not checked['passed']:raise ValueError('globally numbered package failed content/association validation: '+str(checked['errors']))
        os.replace(temp,epub_path)
    finally:
        if temp.exists():temp.unlink()
    return dict(notes=len(actual['notes']),references=len(actual['refs']),passed=True,
                resources=[dict(path=name,before=hashlib.sha256(files[name]).hexdigest(),after=hashlib.sha256(value).hexdigest()) for name,value in changed.items() if value!=files[name]])


def remove_generated_frontmatter_heading(markdown_path,epub_path,title):
    ast=json.loads(subprocess.run(['pandoc',str(markdown_path),'-f','markdown-smart','-t','json'],check=True,capture_output=True).stdout)
    blocks=ast['blocks'];first=blocks[0] if blocks else {}
    starts_heading=(first.get('t')=='Header' and first['c'][0]==1 or
                    first.get('t')=='Div' and first['c'][1] and first['c'][1][0].get('t')=='Header')
    if starts_heading:return dict(removed=0,reason='writer does not inject an initial heading')
    for block in blocks:
        kind=block.get('t')
        if kind=='Header':
            if block['c'][0]==1:break
            raise ValueError('frontmatter contains a subheading before the first level-1 heading; normalize heading levels before packaging')
        if kind=='Div' and block['c'][1] and block['c'][1][0].get('t')=='Header':
            if block['c'][1][0]['c'][0]==1:break
            raise ValueError('frontmatter contains a subheading before the first level-1 heading; normalize heading levels before packaging')
    def local(e):return e.tag.rsplit('}',1)[-1]
    with zipfile.ZipFile(epub_path) as archive:
        infos=archive.infolist();files={i.filename:archive.read(i.filename) for i in infos}
    container=ET.fromstring(files['META-INF/container.xml'])
    opf_path=next(e.get('full-path') for e in container.iter() if local(e)=='rootfile')
    opf=ET.fromstring(files[opf_path]);base=posixpath.dirname(opf_path)
    manifest={e.get('id'):e for e in opf.iter() if local(e)=='item'}
    documents=[]
    for ref in (e for e in opf.iter() if local(e)=='itemref'):
        item=manifest[ref.get('idref')]
        if 'nav' in item.get('properties','').split():continue
        path=posixpath.normpath(posixpath.join(base,item.get('href')));tree=ET.fromstring(files[path])
        if any('titlepage' in e.get(f'{{{EPUB_NS}}}type','').split() for e in tree.iter()):continue
        documents.append((path,tree))
    if not documents:raise ValueError('no original body spine for generated-heading check')
    path,tree=documents[0];body=tree.find(f'{{{XHTML_NS}}}body')
    section=body[0] if body is not None and len(body) else None
    if section is None or local(section)!='section' or not len(section):raise ValueError('unexpected generated frontmatter container')
    heading=section[0];fragment=section.get('id')
    if (local(heading)!='h1' or heading.get('class')!='unnumbered' or heading.get('id') is not None
            or ''.join(heading.itertext())!=title or not fragment
            or set(section.get('class','').split())!={'level1','unnumbered'}):
        raise ValueError('unproved generated frontmatter heading; original package retained')
    changed={}
    ET.register_namespace('',XHTML_NS);ET.register_namespace('epub',EPUB_NS)
    section.remove(heading);changed[path]=ET.tostring(tree,encoding='utf-8',xml_declaration=True)
    def target_matches(href,origin):
        url=urlsplit(href)
        return (not url.scheme and not url.netloc and not url.query
                and posixpath.normpath(posixpath.join(posixpath.dirname(origin),unquote(url.path)))==path
                and unquote(url.fragment)==fragment)
    removed={}
    for item in manifest.values():
        nav='nav' in item.get('properties','').split();ncx=item.get('media-type')=='application/x-dtbncx+xml'
        if not nav and not ncx:continue
        resource=posixpath.normpath(posixpath.join(base,item.get('href')));document=ET.fromstring(files[resource])
        parents={child:parent for parent in document.iter() for child in parent};hits=[]
        for e in document.iter():
            if nav and local(e)=='li':
                a=e.find(f'{{{XHTML_NS}}}a')
                if a is not None and target_matches(a.get('href',''),resource):
                    if ''.join(a.itertext())!=title or e.find(f'{{{XHTML_NS}}}ol') is not None:raise ValueError('generated TOC item has unproved children or text')
                    hits.append(e)
            elif ncx and local(e)=='navPoint':
                content=next((c for c in e if local(c)=='content'),None)
                if content is not None and target_matches(content.get('src',''),resource):
                    if any(local(c)=='navPoint' for c in e):raise ValueError('generated NCX item has unproved children')
                    label=next((c for c in e if local(c)=='navLabel'),None)
                    texts=[] if label is None else [c for c in label if local(c)=='text']
                    if len(texts)!=1 or ''.join(texts[0].itertext())!=title:raise ValueError('generated NCX text differs from metadata title')
                    hits.append(e)
        if len(hits)!=1:raise ValueError('generated navigation item is not uniquely bound to the injected heading')
        parents[hits[0]].remove(hits[0]);removed[resource]=1
        if ncx:
            for order,e in enumerate((e for e in document.iter() if local(e)=='navPoint'),1):e.set('playOrder',str(order))
        changed[resource]=ET.tostring(document,encoding='utf-8',xml_declaration=True)
    if not removed:raise ValueError('generated heading navigation was not checked')
    temp=epub_path.with_suffix('.package.tmp')
    with zipfile.ZipFile(temp,'w') as archive:
        for info in infos:archive.writestr(info,changed.get(info.filename,files[info.filename]))
    os.replace(temp,epub_path)
    return dict(removed=1,navigation_removed=removed,
        resources=[dict(path=name,before=hashlib.sha256(files[name]).hexdigest(),after=hashlib.sha256(value).hexdigest()) for name,value in changed.items()],
        proof='original first-block AST and exact Pandoc-injected heading/section/navigation identity')
