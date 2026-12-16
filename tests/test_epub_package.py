import copy,pathlib,subprocess,tempfile,unittest,zipfile
import xml.etree.ElementTree as ET
from engine.epub_package import remove_generated_frontmatter_heading
from engine.qc import verify_navigation_manifest,verify_content_manifest,qc


class PackagingTests(unittest.TestCase):
    def build(self,folder,text):
        md=folder/'book.md';epub=folder/'book.epub';md.write_bytes(text.encode())
        subprocess.run(['pandoc',str(md),'-f','markdown-smart','-t','epub3','-o',str(epub),'--toc','--metadata','title=Synthetic'],check=True,capture_output=True)
        return md,epub

    def test_frontmatter_original_title_and_body_survive_generated_heading_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            md,epub=self.build(pathlib.Path(tmp),'Synthetic\n\nOriginal front matter.\n\n# ROOT\n\nBody.')
            before=md.read_bytes();report=remove_generated_frontmatter_heading(md,epub,'Synthetic')
            self.assertEqual(report['removed'],1);self.assertEqual(md.read_bytes(),before)
            self.assertTrue(verify_content_manifest(md,epub)['passed'])
            self.assertTrue(verify_navigation_manifest(epub,[dict(level=1,text='ROOT')])['passed'])
            self.assertTrue(qc(str(epub))['passed'])

    def test_authored_initial_heading_identical_to_metadata_title_is_never_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            md,epub=self.build(pathlib.Path(tmp),'# Synthetic\n\nOriginal body.')
            before=epub.read_bytes();report=remove_generated_frontmatter_heading(md,epub,'Synthetic')
            self.assertEqual(report['removed'],0);self.assertEqual(epub.read_bytes(),before)

    def test_changed_generated_heading_fails_before_package_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=pathlib.Path(tmp);md,epub=self.build(folder,'Front matter.\n\n# ROOT\n\nBody.')
            with zipfile.ZipFile(epub) as archive:infos=archive.infolist();files={i.filename:archive.read(i.filename) for i in infos}
            path='EPUB/text/ch001.xhtml';files[path]=files[path].replace(b'<h1 class="unnumbered">Synthetic</h1>',b'<h1 class="unnumbered">OTHER</h1>')
            with zipfile.ZipFile(epub,'w') as archive:
                for info in infos:archive.writestr(info,files[info.filename])
            before=epub.read_bytes()
            with self.assertRaisesRegex(ValueError,'unproved generated'):remove_generated_frontmatter_heading(md,epub,'Synthetic')
            self.assertEqual(epub.read_bytes(),before)

    def test_changed_duplicate_or_nonleaf_generated_navigation_is_atomic(self):
        for case in ('text','fragment','duplicate','children','ncx_text'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as tmp:
                md,epub=self.build(pathlib.Path(tmp),'Front matter.\n\n# ROOT\n\nBody.')
                with zipfile.ZipFile(epub) as archive:infos=archive.infolist();files={i.filename:archive.read(i.filename) for i in infos}
                name='EPUB/toc.ncx' if case=='ncx_text' else 'EPUB/nav.xhtml'
                tree=ET.fromstring(files[name]);parents={c:p for p in tree.iter() for c in p}
                if case=='ncx_text':
                    point=next(e for e in tree.iter() if e.tag.rsplit('}',1)[-1]=='navPoint'
                               and any(c.tag.rsplit('}',1)[-1]=='content' and c.get('src','').endswith('#synthetic') for c in e))
                    label=next(e for e in point if e.tag.rsplit('}',1)[-1]=='navLabel')
                    next(e for e in label if e.tag.rsplit('}',1)[-1]=='text').text='OTHER'
                else:
                    ns='{http://www.w3.org/1999/xhtml}';li=next(e for e in tree.iter(ns+'li') if e.find(ns+'a') is not None)
                    anchor=li.find(ns+'a')
                    if case=='text':anchor.text='OTHER'
                    elif case=='fragment':anchor.set('href',anchor.get('href').replace('#synthetic','#other'))
                    elif case=='duplicate':parents[li].append(copy.deepcopy(li))
                    else:ET.SubElement(li,ns+'ol')
                files[name]=ET.tostring(tree,encoding='utf-8')
                with zipfile.ZipFile(epub,'w') as archive:
                    for info in infos:archive.writestr(info,files[info.filename])
                before=epub.read_bytes()
                with self.assertRaises(ValueError):remove_generated_frontmatter_heading(md,epub,'Synthetic')
                self.assertEqual(epub.read_bytes(),before)

    def test_frontmatter_subheading_before_first_h1_reports_clear_error_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            md,epub=self.build(pathlib.Path(tmp),'Front matter.\n\n## SUB\n\nBody.\n\n# ROOT\n\nEnd.')
            before=epub.read_bytes()
            with self.assertRaisesRegex(ValueError,'before the first level-1 heading'):
                remove_generated_frontmatter_heading(md,epub,'Synthetic')
            self.assertEqual(epub.read_bytes(),before)
