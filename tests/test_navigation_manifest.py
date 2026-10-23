import pathlib,subprocess,tempfile,unittest,zipfile
from engine.qc import verify_navigation_manifest,verify_content_manifest


class NavigationManifestTests(unittest.TestCase):
    def test_actual_pandoc_multilevel_navigation_and_unique_landing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=pathlib.Path(tmp)/'synthetic.epub'
            subprocess.run(['pandoc','-f','markdown-smart','-t','epub3','-o',str(path),'--toc','--toc-depth=6','--metadata','title=Synthetic'],input=b'# ROOT\n\nBody.\n\n## CHILD\n\nMore.\n\n# SAFE\n\nEnd.',check=True,capture_output=True)
            expected=[dict(level=1,text='ROOT'),dict(level=2,text='CHILD'),dict(level=1,text='SAFE')]
            self.assertTrue(verify_navigation_manifest(path,expected)['passed'])
            for wrong in (expected[:-1],list(reversed(expected)),[dict(level=1,text='ROOT'),dict(level=1,text='CHILD'),dict(level=1,text='SAFE')]):
                with self.subTest(wrong=wrong):self.assertFalse(verify_navigation_manifest(path,wrong)['passed'])
            with zipfile.ZipFile(path) as z:files={name:z.read(name) for name in z.namelist()}
            target=next(n for n,v in files.items() if n.endswith('.xhtml') and b'<h2' in v)
            files[target]=files[target].replace(b'>CHILD</h2>',b'>OTHER</h2>')
            altered=pathlib.Path(tmp)/'altered.epub'
            with zipfile.ZipFile(altered,'w') as z:
                for name,data in files.items():z.writestr(name,data)
            self.assertFalse(verify_navigation_manifest(altered,expected)['passed'])

    def test_body_and_footnotes_are_compared_to_actual_epub_spine(self):
        with tempfile.TemporaryDirectory() as tmp:
            md=pathlib.Path(tmp)/'source.md';epub=pathlib.Path(tmp)/'source.epub'
            md.write_text('# ROOT\n\nOriginal “quote” body[^1].\n\n## CHILD\n\nNext paragraph.\n\n[^1]: Original exact note.',encoding='utf-8')
            subprocess.run(['pandoc',str(md),'-f','markdown-smart','-t','epub3','-o',str(epub),'--toc'],check=True,capture_output=True)
            self.assertTrue(verify_content_manifest(md,epub)['passed'])
            md.write_text(md.read_text(encoding='utf-8').replace('exact note','wrong note'),encoding='utf-8')
            self.assertFalse(verify_content_manifest(md,epub)['passed'])

    def test_original_note_dot_and_ordered_list_are_not_generated_number_decoration(self):
        with tempfile.TemporaryDirectory() as tmp:
            md=pathlib.Path(tmp)/'source.md';epub=pathlib.Path(tmp)/'source.epub'
            for body in ('. NOTE.','1. NOTE.'):
                md.write_text('# ROOT\n\nBody[^1].\n\n[^1]: '+body,encoding='utf-8')
                subprocess.run(['pandoc',str(md),'-f','markdown-smart','-t','epub3','-o',str(epub),'--toc'],check=True,capture_output=True)
                self.assertTrue(verify_content_manifest(md,epub)['passed'],body)
                md.write_text('# ROOT\n\nBody[^1].\n\n[^1]: NOTE.',encoding='utf-8')
                self.assertFalse(verify_content_manifest(md,epub)['passed'],body)
