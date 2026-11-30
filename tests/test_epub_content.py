import base64,copy,pathlib,subprocess,tempfile,unittest,zipfile
import xml.etree.ElementTree as ET
from engine.epub_content import verify,package_manifest,local
from engine.epub_package import normalize_global_notes
from engine.qc import verify_navigation_manifest
from engine.v050.export import configure_pandoc


class ContentManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pandoc = configure_pandoc()['path']

    def build(self,folder,text):
        md=folder/'book.md';epub=folder/'book.epub';md.write_text(text,encoding='utf-8')
        subprocess.run([self.pandoc,str(md),'-f','markdown-smart','-t','epub3','-o',str(epub),'--toc','--resource-path',str(folder)],check=True,capture_output=True)
        return md,epub

    def mutate(self,epub,change):
        with zipfile.ZipFile(epub) as archive:infos=archive.infolist();files={i.filename:archive.read(i.filename) for i in infos}
        change(files)
        with zipfile.ZipFile(epub,'w') as archive:
            for info in infos:archive.writestr(info,files[info.filename])

    def change_body(self,epub,change):
        def mutate(files):
            name='EPUB/text/ch001.xhtml';tree=ET.fromstring(files[name]);change(tree);files[name]=ET.tostring(tree,encoding='utf-8')
        self.mutate(epub,mutate)

    def test_nested_container_body_and_note_prefix_and_tail_are_checked(self):
        for note in (False,True):
            with self.subTest(note=note),tempfile.TemporaryDirectory() as tmp:
                text='# ROOT\n\n- OUTER ORIGINAL\n  - INNER ORIGINAL\n'
                if note:text='# ROOT\n\nBody[^1].\n\n[^1]:\n    - OUTER ORIGINAL\n      - INNER ORIGINAL\n'
                md,epub=self.build(pathlib.Path(tmp),text)
                self.assertTrue(verify(md,epub)['passed'],verify(md,epub))
                self.change_body(epub,lambda tree:next(e for e in tree.iter() if e.text and 'OUTER ORIGINAL' in e.text).__setattr__('text',''))
                self.assertFalse(verify(md,epub)['passed'])

    def test_code_whitespace_is_literal(self):
        for code in ('```\n  FIRST  SECOND\n```','`FIRST  SECOND`'):
            with self.subTest(code=code),tempfile.TemporaryDirectory() as tmp:
                md,epub=self.build(pathlib.Path(tmp),'# ROOT\n\n'+code)
                self.assertTrue(verify(md,epub)['passed'],verify(md,epub))
                def change(tree):
                    element=next(e for e in tree.iter() if local(e)=='code');element.text='FIRST SECOND'
                self.change_body(epub,change);self.assertFalse(verify(md,epub)['passed'])

    def test_inline_code_neighbor_spaces_hardbreak_and_anchor_children_are_checked(self):
        for case in ('code_spaces','hardbreak','ref_image','back_image'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as tmp:
                text='# ROOT\n\nA `x` B\n' if case=='code_spaces' else '# ROOT\n\nA\\\nB\n'
                if case.endswith('image'):text='# ROOT\n\nBody[^1].\n\n[^1]: NOTE\n'
                md,epub=self.build(pathlib.Path(tmp),text);self.assertTrue(verify(md,epub)['passed'],verify(md,epub))
                def change(tree):
                    if case=='code_spaces':
                        code=next(e for e in tree.iter() if local(e)=='code');parent=next(e for e in tree.iter() if code in list(e))
                        parent.text='A';code.tail='B'
                    elif case=='hardbreak':
                        br=next(e for e in tree.iter() if local(e)=='br');parent=next(e for e in tree.iter() if br in list(e))
                        parent.text=(parent.text or '')+' '+(br.tail or '');parent.remove(br)
                    else:
                        anchor=next(e for e in tree.iter() if e.get('role')==('doc-noteref' if case=='ref_image' else 'doc-backlink'))
                        ET.SubElement(anchor,'{http://www.w3.org/1999/xhtml}img',src='hidden.png')
                self.change_body(epub,change);self.assertFalse(verify(md,epub)['passed'])

    def test_list_display_style_and_start_are_canonical_but_changes_fail(self):
        for marker,kind in (('a','a'),('A','A'),('i','i'),('I','I'),('9','1')):
            with self.subTest(marker=marker),tempfile.TemporaryDirectory() as tmp:
                md,epub=self.build(pathlib.Path(tmp),f'# ROOT\n\n{marker}.  ORIGINAL\n')
                self.assertTrue(verify(md,epub)['passed'],verify(md,epub))
                def change(tree):
                    element=next(e for e in tree.iter() if local(e)=='ol');element.set('type','a' if kind!='a' else 'I')
                self.change_body(epub,change);self.assertFalse(verify(md,epub)['passed'])
        with tempfile.TemporaryDirectory() as tmp:
            md,epub=self.build(pathlib.Path(tmp),'# ROOT\n\n9. ORIGINAL\n')
            self.change_body(epub,lambda tree:next(e for e in tree.iter() if local(e)=='ol').set('start','10'))
            self.assertFalse(verify(md,epub)['passed'])

    def test_wrong_note_target_backlink_and_duplicate_ref_fail(self):
        for case in ('target','backlink','duplicate','label'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as tmp:
                md,epub=self.build(pathlib.Path(tmp),'# ROOT\n\nONE[^1] TWO[^2].\n\n[^1]: IDENTICAL\n\n[^2]: IDENTICAL\n')
                self.assertTrue(verify(md,epub)['passed'])
                def change(tree):
                    refs=[e for e in tree.iter() if e.get('role')=='doc-noteref'];backs=[e for e in tree.iter() if e.get('role')=='doc-backlink']
                    if case=='target':refs[0].set('href',refs[1].get('href'))
                    elif case=='backlink':backs[0].set('href',backs[1].get('href'))
                    elif case=='duplicate':refs[1].set('id',refs[0].get('id'))
                    else:refs[0].text='9'
                self.change_body(epub,change);before=epub.read_bytes()
                self.assertFalse(verify(md,epub)['passed'])
                with self.assertRaises(ValueError):normalize_global_notes(md,epub)
                self.assertEqual(epub.read_bytes(),before)

    def test_actual_chapter_number_reset_is_normalized_with_graph_and_assets_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=pathlib.Path(tmp);md,epub=self.build(folder,'# ROOT\n\nONE[^1].\n\n# NEXT\n\nTWO[^2].\n\n[^1]: FIRST\n\n[^2]: SECOND\n')
            self.assertFalse(verify(md,epub)['passed'])
            with zipfile.ZipFile(epub) as z:assets={n:z.read(n) for n in z.namelist() if not n.endswith('.xhtml')}
            self.assertEqual(normalize_global_notes(md,epub)['notes'],2)
            self.assertTrue(verify(md,epub)['passed'],verify(md,epub))
            actual,_,_,_=package_manifest(epub)
            self.assertEqual([r['label'] for r in actual['refs']],['1','2'])
            normalize_global_notes(md,epub);self.assertTrue(verify(md,epub)['passed'])
            with zipfile.ZipFile(epub) as z:self.assertEqual(assets,{n:z.read(n) for n in assets})

    def test_figure_caption_and_original_asset_bytes_are_checked(self):
        for case in ('image','caption'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as tmp:
                folder=pathlib.Path(tmp);(folder/'image.png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jmXkAAAAASUVORK5CYII='))
                md,epub=self.build(folder,'# ROOT\n\n![CAPTION](image.png)\n')
                self.assertTrue(verify(md,epub)['passed'],verify(md,epub))
                if case=='image':
                    def change(files):files[next(n for n in files if n.endswith('.png'))]+=b'tamper'
                    self.mutate(epub,change)
                else:self.change_body(epub,lambda tree:next(e for e in tree.iter() if local(e)=='figcaption').__setattr__('text','ALTERED'))
                self.assertFalse(verify(md,epub)['passed'])

    def test_global_note_collision_or_ordinary_link_fails_without_replacing_zip(self):
        for case in ('id','xmlid','ordinary_link'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as tmp:
                md,epub=self.build(pathlib.Path(tmp),'# ROOT\n\nONE[^1].\n\n# NEXT\n\nTWO[^2].\n\n[^1]: FIRST\n\n[^2]: SECOND\n')
                def change(files):
                    name='EPUB/text/ch002.xhtml';tree=ET.fromstring(files[name]);p=next(e for e in tree.iter() if local(e)=='p' and 'TWO' in (e.text or ''))
                    if case=='ordinary_link':
                        a=ET.SubElement(p,'{http://www.w3.org/1999/xhtml}a',href='#fn1');a.text=''
                    else:p.set('id' if case=='id' else '{http://www.w3.org/XML/1998/namespace}id','fn2')
                    files[name]=ET.tostring(tree,encoding='utf-8')
                self.mutate(epub,change);before=epub.read_bytes()
                with self.assertRaises(ValueError):normalize_global_notes(md,epub)
                self.assertEqual(epub.read_bytes(),before)

    def test_generated_navigation_exemptions_must_be_leaves(self):
        for case in ('self','titlepage','ncx'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as tmp:
                md,epub=self.build(pathlib.Path(tmp),'# ROOT\n\nBody.')
                expected=[dict(level=1,text='ROOT')];self.assertTrue(verify_navigation_manifest(epub,expected)['passed'])
                def change(files):
                    ns='{http://www.w3.org/1999/xhtml}'
                    if case=='ncx':
                        name='EPUB/toc.ncx';tree=ET.fromstring(files[name]);point=next(e for e in tree.iter() if local(e)=='navPoint')
                        hidden=copy.deepcopy(point);next(e for e in hidden if local(e)=='content').set('src','nav.xhtml#toc');hidden.append(copy.deepcopy(point))
                        next(e for e in tree.iter() if local(e)=='navMap').append(hidden)
                    else:
                        name='EPUB/nav.xhtml';tree=ET.fromstring(files[name]);toc=next(e for e in tree.iter(ns+'nav') if 'toc' in e.get('{http://www.idpf.org/2007/ops}type',''))
                        ol=toc.find(ns+'ol');li=ET.SubElement(ol,ns+'li');a=ET.SubElement(li,ns+'a',href='nav.xhtml#toc' if case=='self' else 'text/title_page.xhtml');a.text='Generated'
                        nested=ET.SubElement(li,ns+'ol');nested.append(copy.deepcopy(ol[0]))
                        if case=='titlepage':files['EPUB/text/title_page.xhtml']=b'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body epub:type="titlepage"/></html>'
                    files[name]=ET.tostring(tree,encoding='utf-8')
                self.mutate(epub,change);self.assertFalse(verify_navigation_manifest(epub,expected)['passed'])
