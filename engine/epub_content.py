"""Rendered glyph, list, literal-code, image and note-association manifests.

Comparison never rewrites source text. Every visible text/tail participates,
including text owned by a container with nested blocks. Packaging-generated
note numbers/backlinks have explicit identities rather than being dropped.
"""
import base64
import hashlib
import posixpath
import re
import subprocess
from pathlib import Path
import xml.etree.ElementTree as ET
from urllib.parse import unquote,urlsplit
import zipfile

XHTML='http://www.w3.org/1999/xhtml';EPUB='http://www.idpf.org/2007/ops'


def local(e):return e.tag.rsplit('}',1)[-1]


def is_ref(e):
    return (e.get('role')=='doc-noteref' or 'footnote-ref' in e.get('class','').split()
            or 'noteref' in e.get(f'{{{EPUB}}}type','').split())


def is_back(e):
    return (e.get('role')=='doc-backlink' or any(c in e.get('class','').split() for c in ('footnote-back','footnote-backref'))
            or 'backlink' in e.get(f'{{{EPUB}}}type','').split())


def target(href,origin):
    url=urlsplit(href)
    if url.scheme or url.netloc or url.query or not url.fragment:raise ValueError('note target is not a local package fragment')
    return (posixpath.normpath(posixpath.join(posixpath.dirname(origin),unquote(url.path))) if url.path else origin,unquote(url.fragment))


def read_package(path):
    with zipfile.ZipFile(path) as archive:
        infos=archive.infolist();files={i.filename:archive.read(i.filename) for i in infos}
    container=ET.fromstring(files['META-INF/container.xml'])
    opf_path=next(e.get('full-path') for e in container.iter() if local(e)=='rootfile')
    opf=ET.fromstring(files[opf_path]);base=posixpath.dirname(opf_path)
    manifest={e.get('id'):e for e in opf.iter() if local(e)=='item'};spine=[]
    for ref in (e for e in opf.iter() if local(e)=='itemref'):
        item=manifest[ref.get('idref')]
        if 'nav' in item.get('properties','').split():continue
        name=posixpath.normpath(posixpath.join(base,item.get('href')));tree=ET.fromstring(files[name])
        if any('titlepage' in e.get(f'{{{EPUB}}}type','').split() for e in tree.iter()):continue
        spine.append((name,tree))
    return files,infos,spine


def _image_digest(src,origin,loader):
    if src.startswith('data:image/'):
        header,payload=src.split(',',1)
        if not header.endswith(';base64'):raise ValueError('unsupported embedded image representation')
        data=base64.b64decode(payload,validate=True)
    else:
        url=urlsplit(src)
        if url.scheme or url.netloc or url.query or url.fragment:raise ValueError('image is not an original local asset')
        data=loader(posixpath.normpath(posixpath.join(posixpath.dirname(origin),unquote(url.path))))
    return hashlib.sha256(data).hexdigest()


def project_tree(tree,origin,image_loader):
    parents={c:p for p in tree.iter() for c in p};events=[];notes=[];refs=[];backs=[];errors=[];note_keys=set()
    anchors=set()
    for element in tree.iter():
        for identity in {element.get('id'),element.get('{http://www.w3.org/XML/1998/namespace}id')} - {None}:
            if identity in anchors:errors.append('duplicate actual DOM anchor identity')
            anchors.add(identity)
    blocks={'p','h1','h2','h3','h4','h5','h6','li','th','td','figcaption','pre'}
    def is_note(e):
        if e.get('role')=='doc-footnote' or 'footnote' in e.get(f'{{{EPUB}}}type','').split():return True
        if local(e)!='li' or not re.fullmatch(r'fn\d+',e.get('id','')):return False
        current=e
        while current in parents:
            current=parents[current]
            if current.get('role')=='doc-endnotes' or 'footnotes' in current.get('class','').split():return True
        return False
    def containers(e,note):
        result=[];current=e
        styles={'1':'decimal','a':'lower-alpha','A':'upper-alpha','i':'lower-roman','I':'upper-roman'}
        while current is not note and current in parents:
            current=parents[current]
            if current is note:break
            tag=local(current)
            if tag in ('ol','ul'):
                if tag=='ol':
                    match=re.search(r'(?:^|;)\s*list-style-type\s*:\s*([\w-]+)\s*(?:;|$)',current.get('style',''))
                    style=match[1].lower() if match else styles.get(current.get('type','1'),'type:'+current.get('type',''))
                    result.append((tag,current.get('start','1'),style))
                else:result.append((tag,None,None))
        return result
    def push(value,owner,note,exact,element):
        if value=='':return
        basis=owner if owner is not None else element
        key=(id(owner) if owner is not None else 0,id(note) if note is not None else 0,exact)
        if not events or events[-1]['key']!=key:
            kind=local(owner) if owner is not None else 'text'
            if owner is not None and kind=='div' and 'figcaption' in owner.get('class','').split():kind='figcaption'
            events.append(dict(key=key,kind=kind,lists=containers(basis,note),
                               exact=exact,note=(origin,note.get('id')) if note is not None else None,parts=[]))
        parts=events[-1]['parts']
        if isinstance(value,str) and parts and isinstance(parts[-1],str):parts[-1]+=value
        else:parts.append(value)
    def walk(e,owner=None,note=None,exact=False):
        tag=local(e)
        if tag in ('head','script','style'):return
        if is_note(e):
            note=e;owner=None;key=(origin,e.get('id'))
            if not e.get('id') or key in note_keys:errors.append('missing/duplicate actual footnote identity')
            note_keys.add(key);notes.append(dict(key=key,id=e.get('id'),element=e))
        if tag in blocks or tag=='div' and 'figcaption' in e.get('class','').split():owner=e
        if tag=='code' and (owner is None or local(owner)!='pre'):
            if len(e):errors.append('inline code contains unaccounted generated descendants')
            push(dict(code=e.text or ''),owner,note,exact,e)
            return
        exact=exact or tag in ('pre','code')
        if note is not None and tag=='p' and len(e)==1:
            child=e[0]
            if (is_back(child) and not len(child) and not (e.text or '').strip() and re.fullmatch(r'fn\d+',note.get('id',''))
                    and ''.join(child.itertext())==note.get('id')[2:] and (child.tail or '') in ('.','. ')):
                backs.append(dict(owner=(origin,note.get('id')),target=target(child.get('href',''),origin),element=child,label=''.join(child.itertext())))
                return  # The entire paragraph contains only a generated N.
        if tag=='br':push(dict(hardbreak=True),owner,note,exact,e)
        elif tag=='img':
            push(dict(image=_image_digest(e.get('src',''),origin,image_loader),alt=e.get('alt','')),owner,note,exact,e)
        else:push(e.text or '',owner,note,exact,e)
        for i,child in enumerate(e):
            tail=child.tail or ''
            if is_ref(child):
                if any(local(c)!='sup' or len(c) for c in child):errors.append('reference contains unproved visible descendants')
                item=dict(key=(origin,child.get('id')),id=child.get('id'),target=target(child.get('href',''),origin),
                          label=''.join(child.itertext()),element=child,owner=(origin,note.get('id')) if note is not None else None)
                refs.append(item);push(dict(reference=item),owner,note,exact,e)
            elif is_back(child):
                if len(child):errors.append('backlink contains unproved visible descendants')
                if note is None:errors.append('backlink outside a footnote')
                else:
                    label=''.join(child.itertext());backs.append(dict(owner=(origin,note.get('id')),target=target(child.get('href',''),origin),element=child,label=label))
                    if (i==0 and not (e.text or '').strip() and re.fullmatch(r'fn\d+',note.get('id',''))
                            and label==note.get('id')[2:] and tail.startswith('. ')):tail=tail[2:]
            else:walk(child,owner,note,exact)
            push(tail,owner,note,exact,e)
    root=tree.find(f'{{{XHTML}}}body') if local(tree)=='html' else tree
    if root is None:raise ValueError('actual XHTML body absent')
    walk(root)
    return dict(events=events,notes=notes,refs=refs,backs=backs,errors=errors)


def canonical(projection,aliases=None):
    aliases=aliases or {};body=[];notes={n['key']:[] for n in projection['notes']}
    for event in projection['events']:
        parts=[]
        for part in event['parts']:
            if isinstance(part,dict) and 'reference' in part:
                ref=part['reference'];mapped=aliases.get(ref['key'])
                value=dict(note=aliases.get(ref['target'],ref['target'][1]),reference=mapped or ref['id'],
                           label=mapped[5:] if mapped and mapped.startswith('fnref') else ref['label'])
            elif isinstance(part,str):value=part if event['exact'] else re.sub(r'\s+',' ',part)
            else:value=part
            if isinstance(value,str) and parts and isinstance(parts[-1],str):parts[-1]+=value
            else:parts.append(value)
        if not event['exact']:
            if parts and isinstance(parts[0],str):parts[0]=parts[0].lstrip(' ')
            if parts and isinstance(parts[-1],str):parts[-1]=parts[-1].rstrip(' ')
        parts=[p for p in parts if p!='']
        if not parts:continue
        unit=dict(kind=event['kind'],lists=event['lists'],exact=event['exact'],parts=parts)
        if event['note'] is None:body.append(unit)
        else:notes.setdefault(event['note'],[]).append(unit)
    return body,notes


def markdown_manifest(path):
    path=Path(path).resolve()
    rendered=subprocess.run(['pandoc',str(path),'-f','markdown-smart','-t','html4','--mathml'],check=True,capture_output=True).stdout.decode('utf-8')
    tree=ET.fromstring('<div>'+rendered+'</div>');origin=path.as_posix()
    def load(name):
        asset=Path(name).resolve()
        if not asset.is_relative_to(path.parent):raise ValueError('image resource escapes the original staged asset directory')
        return asset.read_bytes()
    return project_tree(tree,origin,load)


def package_manifest(path):
    files,infos,spine=read_package(path);combined=dict(events=[],notes=[],refs=[],backs=[],errors=[])
    for name,tree in spine:
        part=project_tree(tree,name,lambda resource:files[resource])
        for key in combined:combined[key].extend(part[key])
    return combined,files,infos,spine


def association_errors(projection):
    errors=list(projection['errors']);defs={n['key']:n for n in projection['notes']};refkeys=set();refs_by_note={}
    for ref in projection['refs']:
        if not ref['id'] or ref['key'] in refkeys:errors.append('missing/duplicate note reference identity')
        refkeys.add(ref['key'])
        if ref['owner'] is not None:errors.append('nested footnote references are not supported by this manifest')
        if ref['target'] not in defs:errors.append('note reference target does not identify its actual definition')
        refs_by_note.setdefault(ref['target'],[]).append(ref)
    for note in projection['notes']:
        refs=refs_by_note.get(note['key'],[]);backs=[b for b in projection['backs'] if b['owner']==note['key']]
        if len(refs)!=1 or len(backs)!=1:errors.append('note must have exactly one body reference and reciprocal backlink');continue
        if backs[0]['target']!=refs[0]['key']:errors.append('footnote backlink does not return to its own reference')
    return errors


def verify(markdown_path,epub_path):
    expected=markdown_manifest(markdown_path);actual,_,_,_=package_manifest(epub_path)
    body_expected,notes_expected=canonical(expected);body_actual,notes_actual=canonical(actual)
    errors=association_errors(expected)+association_errors(actual)
    if body_expected!=body_actual:errors.append('actual EPUB body/heading/list/code/image/reference text, structure or order differs from Markdown rendering')
    expected_notes={key[1]:value for key,value in notes_expected.items()};actual_notes={}
    for key,value in notes_actual.items():
        if key[1] in actual_notes:errors.append('footnote IDs/numbering reset across actual spine documents')
        actual_notes[key[1]]=value
    if expected_notes!=actual_notes:errors.append('actual EPUB footnote text/structure/identity differs from Markdown rendering')
    expected_refs=[(r['id'],r['target'][1],r['label']) for r in expected['refs']]
    actual_refs=[(r['id'],r['target'][1],r['label']) for r in actual['refs']]
    if expected_refs!=actual_refs:errors.append('actual note numbering/order/target differs from exact Markdown references')
    return dict(passed=not errors,body_units_expected=len(body_expected),body_units_actual=len(body_actual),
                notes_expected=len(notes_expected),notes_actual=len(notes_actual),references_expected=len(expected_refs),references_actual=len(actual_refs),errors=errors)
