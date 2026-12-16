"""Local-first safety/quality tests; these never create a model client."""
import copy
import unittest

from engine.v050.local import prepare, reflow_text


def block(sid, page=0, order=0, kind='text', text='正文', bbox=(.12, .2, .86, .75), **kwargs):
    return dict(source_id=sid, page=page, order=order, kind=kind, text=text,
                bbox=list(bbox) if bbox else None, level=kwargs.pop('level', None),
                continues_prev=kwargs.pop('continues_prev', False), raw={}, **kwargs)


def document(*rows, page_count=None):
    return dict(blocks=list(rows), page_count=page_count if page_count is not None
                else max((b['page'] for b in rows), default=-1) + 1)


class LocalPreparationTests(unittest.TestCase):
    def test_immutable_sources_and_deterministic_decisions(self):
        source = document(block('a', text='这是\n正文。'), block('b', 1, text='正文\ufffd有误'))
        old = copy.deepcopy(source)
        result = prepare(source)
        self.assertEqual(source, old)
        self.assertEqual(result, prepare(source))
        self.assertEqual(result['blocks'][0]['text'], '这是\n正文。')
        self.assertEqual(result['blocks'][0]['display_text'], '这是正文。')
        self.assertEqual(result['stats']['model_calls'], 0)
        self.assertIn('damaged_text', result['stats']['issue_kinds'])

    def test_reflow_preserves_markdown_paragraphs_and_latin_word_boundaries(self):
        self.assertEqual(reflow_text('这是一\n段正文。\n\n另一段。'), '这是一段正文。\n\n另一段。')
        self.assertEqual(reflow_text('English words\ncontinue here'), 'English words continue here')
        for value in ['- 项目一\n- 项目二', '标题\n  缩进段落', '$x\ny$', '```\na\nb\n```',
                      '| a | b |\n| c | d |', '<small>第一行\n第二行</small>', '换行  \n保留']:
            self.assertEqual(reflow_text(value), value)

    def test_furniture_requires_repetition_geometry_and_body_context(self):
        rows = []
        for page in range(2, 5):
            rows += [block('h'+str(page), page, kind='header', text='书名', bbox=(.3, .08, .7, .105)),
                     block('p'+str(page), page, 1, kind='page_number', text=str(page-1), bbox=(.7, .92, .76, .94)),
                     block('b'+str(page), page, 2, text='完整正文。'*25)]
        rows += [block('cover', 0, kind='footer', text='人民出版社', bbox=(.3, .92, .7, .95)),
                 block('one-off', 5, kind='header', text='唯一页眉', bbox=(.3, .08, .7, .105)),
                 block('b5', 5, 1, text='完整正文。'*25),
                 block('middle', 6, kind='header', text='书名', bbox=(.3, .4, .7, .43)),
                 block('b6', 6, 1, text='完整正文。'*25)]
        result = prepare(document(*rows))
        omitted = {b['source_id'] for b in result['blocks'] if b['omitted']}
        self.assertEqual(omitted, {'h2', 'h3', 'h4', 'p2', 'p3', 'p4'})
        self.assertEqual(len([o for o in result['operations'] if o['op'] == 'omit_furniture']), 6)
        for row in result['blocks']:
            if row['omitted']:
                self.assertTrue(row['text'])
                self.assertTrue(row['omission_reason'])

    def test_copyright_and_sparse_title_pages_are_not_deleted(self):
        rows = []
        for page in range(2, 6):
            rows += [block('c'+str(page), page, kind='footer', text='版权所有 禁止翻印', bbox=(.2, .91, .8, .94)),
                     block('n'+str(page), page, 1, kind='page_number', text=str(page), bbox=(.7, .92, .76, .94))]
        result = prepare(document(*rows))
        self.assertFalse(any(b['omitted'] for b in result['blocks']))

    def test_text_on_contents_page_can_match_established_header_pattern(self):
        rows = []
        for page in range(2, 5):
            rows += [block('h'+str(page), page, kind='header', text='书名', bbox=(.2, .1, .5, .12)),
                     block('b'+str(page), page, 1, text='正文内容。'*30)]
        rows += [block('toc', 5, kind='index', text='作者 某篇文章 12\n'*20),
                 block('misparsed-head', 5, 1, text='书名', bbox=(.2, .1, .5, .12))]
        result = {b['source_id']: b for b in prepare(document(*rows))['blocks']}
        self.assertTrue(result['misparsed-head']['omitted'])
        self.assertEqual(result['misparsed-head']['role'], 'running_furniture')
        self.assertEqual(result['misparsed-head']['text'], '书名')

    def test_printed_contents_entries_are_not_chapter_headings(self):
        rows = [block('toc', kind='index', text='第一编 文学\n1. 第一章题 …… 3\n第二编 科学\n2. 第二章题 …… 8'),
                block('toc-part', 0, 1, 'paragraph_title', '第二编 科学', level=2),
                block('part', 1, 0, 'paragraph_title', '文学', level=2),
                block('chapter', 2, 0, 'paragraph_title', '1. 第一章题', level=2),
                block('part2', 3, 0, 'text', '科学', bbox=(.3, .3, .6, .35)),
                block('chapter2', 4, 0, 'paragraph_title', '2. 第二章题', level=2)]
        result = {b['source_id']: b for b in prepare(document(*rows))['blocks']}
        self.assertEqual(result['toc-part']['role'], 'toc_entry')
        self.assertEqual(result['part']['level'], 1)
        self.assertEqual(result['chapter']['level'], 2)
        self.assertEqual(result['part2']['role'], 'heading')
        self.assertEqual(result['part2']['level'], 1)
        self.assertEqual(result['chapter2']['level'], 2)

    def test_cover_vertical_title_keeps_text_without_chapter_membership(self):
        row = block('cover', kind='doc_title', text='书名', bbox=(.7, .1, .8, .7), level=1)
        result = prepare(document(row))['blocks'][0]
        self.assertEqual(result['role'], 'frontmatter')
        self.assertFalse(result['omitted'])
        self.assertEqual(result['text'], '书名')

    def test_contents_match_recovers_misclassified_header_at_chapter_start(self):
        rows = [block('toc', kind='index', text='作者 怎样读书 138'),
                block('chapter', 1, 0, 'header', '怎样读书', bbox=(.15, .19, .45, .225)),
                block('body', 1, 1, text='正常的文章正文。'*30)]
        result = prepare(document(*rows))
        self.assertEqual(result['blocks'][1]['role'], 'heading')
        self.assertFalse(result['blocks'][1]['omitted'])
        self.assertFalse(any(i['kind'] == 'uncertain_furniture' for i in result['issues']))

    def test_cip_circle_classification_is_not_a_footnote_error(self):
        source = document(block('cip', text='I. ①读… II. ①中… III. ①读书方法 IV. ①G792'))
        result = prepare(source)
        self.assertFalse(any(i['kind'] == 'footnote_pairing' for i in result['issues']))

    def test_width_normalized_title_matching_does_not_rewrite_source_glyph(self):
        rows = [block('toc', kind='index', text='第一编 不同的国度？\n1. 小节 …… 3'),
                block('label', 1, text='第一编', bbox=(.3, .2, .5, .24)),
                block('title', 1, 1, text='不同的国度?', bbox=(.2, .28, .6, .32))]
        result = prepare(document(*rows))
        self.assertEqual(result['blocks'][1]['role'], 'heading_prefix')
        self.assertEqual(result['blocks'][2]['role'], 'heading')
        self.assertEqual(result['blocks'][2]['level'], 1)
        self.assertEqual(result['blocks'][2]['text'], '不同的国度?')

    def test_unique_footnotes_pair_using_literal_spans_in_source(self):
        body = block('a', text='正文$^{①}$以及注释<sup>2</sup>。')
        one = block('n1', 0, 1, 'page_footnote', '① 第一条注释。')
        two = block('n2', 0, 2, 'page_footnote', '2 第二条注释。')
        result = prepare(document(body, one, two))
        by_id = {b['source_id']: b for b in result['blocks']}
        self.assertEqual(result['stats']['footnote_pairs'], 2)
        for ref in by_id['a']['note_ref_spans']:
            self.assertEqual(body['text'][ref['start']:ref['end']], ref['literal'])
            note = by_id[ref['note_source_id']]
            self.assertEqual(note['footnote']['note_id'], ref['note_id'])
            self.assertEqual(note['text'][note['footnote']['body_start']:][0], '第')

    def test_duplicate_markers_and_unmarked_notes_never_pair_by_position(self):
        rows = [block('body', text='第一处①和第二处①。'),
                block('n1', 0, 1, 'page_footnote', '① 一个注释。'),
                block('n2', 0, 2, 'page_footnote', '没有注号的注释。')]
        result = prepare(document(*rows))
        self.assertEqual(result['stats']['footnote_pairs'], 0)
        self.assertTrue(any(i['kind'] == 'footnote_pairing' for i in result['issues']))
        self.assertEqual([b['text'] for b in result['blocks']], [b['text'] for b in rows])

    def test_bare_numbers_and_circle_list_items_are_not_references(self):
        rows = [block('body', text='1972年1月，数字1不是注号。\n① 列表项目'),
                block('n', 0, 1, 'page_footnote', '1 不能用裸数字配对。')]
        result = prepare(document(*rows))
        self.assertEqual(result['stats']['footnote_pairs'], 0)

    def test_stars_respect_markdown_emphasis_and_page_boundaries(self):
        rows = [block('a', text='**强调**。此处注释。\\*'),
                block('n', 0, 1, 'page_footnote', '* 译注。'),
                block('other', 1, text='另页①无本页注体。')]
        result = prepare(document(*rows))
        self.assertEqual(result['stats']['footnote_pairs'], 1)
        self.assertEqual(result['blocks'][0]['note_ref_spans'][0]['literal'], '\\*')
        self.assertNotIn('note_ref_spans', result['blocks'][2])

    def test_unique_cjk_word_star_pairs_with_unique_same_page_star_note(self):
        for text in ['由李某*兼任。', '授予证书*。', '人称“孤僧”*。', '词尾\\*，后续正文。']:
            with self.subTest(text=text):
                rows = [block('body', text=text), block('note', 0, 1, 'page_footnote', '* 译者注。')]
                result = prepare(document(*rows))
                self.assertEqual(result['stats']['footnote_pairs'], 1)
                ref = result['blocks'][0]['note_ref_spans'][0]
                self.assertEqual(text[ref['start']:ref['end']], ref['literal'])

    def test_ambiguous_or_non_reference_stars_do_not_pair(self):
        for text in ['x*y', '汉字*一处和汉字*另一处', '*强调*', '*中文强调*', '**粗体**',
                     '* 项目', '`词尾*`', '唯一句后。*但*还有强调']:
            with self.subTest(text=text):
                rows = [block('body', text=text), block('note', 0, 1, 'page_footnote', '* 译者注。')]
                result = prepare(document(*rows))
                self.assertEqual(result['stats']['footnote_pairs'], 0)

    def test_cross_page_continuation_requires_aligned_edges(self):
        left = block('a', text='很长的正文内容'*10 + '，', bbox=(.12, .25, .86, .88))
        right = block('b', 1, text='后续的正文内容'*10 + '。', bbox=(.12, .17, .86, .6))
        result = prepare(document(left, right))
        self.assertTrue(result['blocks'][1]['join_previous'])
        self.assertEqual(result['blocks'][1]['join_previous_source_id'], 'a')
        right['bbox'][0] = .17  # Indented new paragraph defeats the comma cue.
        result = prepare(document(left, right))
        self.assertFalse(result['blocks'][1]['join_previous'])

    def test_heading_between_body_pages_blocks_join_even_with_parser_flag(self):
        rows = [block('a', text='未完，', bbox=(.12, .2, .86, .88)),
                block('head', 1, 0, 'paragraph_title', '新一章', level=1),
                block('b', 1, 1, text='这是新章正文。', bbox=(.12, .26, .86, .8), continues_prev=True)]
        result = prepare(document(*rows))
        self.assertFalse(result['blocks'][2]['join_previous'])

    def test_embedded_quotation_heading_is_flagged_without_demoting_all_subheads(self):
        rows = [block('intro', text='以下是他的来信：', bbox=(.1, .25, .9, .4)),
                block('quote', 0, 1, 'paragraph_title', '信中的标题', bbox=(.3, .45, .7, .49), level=2),
                block('subhead', 1, 0, 'paragraph_title', '正常小节', bbox=(.1, .2, .8, .24), level=2)]
        result = prepare(document(*rows))
        flagged = [i for i in result['issues'] if i['kind'] == 'embedded_heading']
        self.assertEqual(len(flagged), 1)
        self.assertEqual(flagged[0]['source_ids'], ['intro', 'quote'])
        self.assertEqual(result['blocks'][1]['role'], 'heading')
        self.assertEqual(result['blocks'][2]['role'], 'heading')

    def test_footnote_between_page_bodies_does_not_block_valid_continuation(self):
        rows = [block('a', text='正文未完①', bbox=(.12, .2, .86, .8)),
                block('note', 0, 1, 'page_footnote', '① 注体。', bbox=(.12, .85, .86, .9)),
                block('b', 1, text='接续正文。', bbox=(.12, .17, .86, .7), continues_prev=True)]
        result = prepare(document(*rows))
        self.assertTrue(result['blocks'][2]['join_previous'])

    def test_unpaired_footnote_retained_in_reading_order_blocks_join(self):
        rows = [block('a', text='正文未完', bbox=(.12, .2, .86, .8)),
                block('note', 0, 1, 'page_footnote', '① 注体。', bbox=(.12, .85, .86, .9)),
                block('b', 1, text='接续正文。', bbox=(.12, .17, .86, .7), continues_prev=True)]
        result = prepare(document(*rows))
        self.assertFalse(result['blocks'][2]['join_previous'])
        self.assertTrue(any(i['kind'] == 'paragraph_boundary' and 'note' in i['source_ids'] for i in result['issues']))

    def test_unknown_structure_geometry_and_empty_pages_are_visible_issues(self):
        rows = [block('mystery', kind='unknown_payload', text='不能丢弃', bbox=None),
                block('left', 1, text='左栏文字', bbox=(.1, .1, .45, .9)),
                block('right', 1, 1, text='右栏文字', bbox=(.55, .1, .9, .9))]
        result = prepare(document(*rows, page_count=3))
        self.assertEqual(result['blocks'][0]['text'], '不能丢弃')
        self.assertFalse(result['blocks'][0]['omitted'])
        self.assertTrue({'unknown_structure', 'invalid_geometry', 'column_order', 'unparsed_page'} <= set(result['stats']['issue_kinds']))

    def test_duplicate_source_ids_fail_before_ambiguous_proposals(self):
        with self.assertRaises(ValueError):
            prepare(document(block('same'), block('same', 1)))

    def test_heading_hierarchy_stays_contiguous_and_preserves_siblings_after_overrides(self):
        rows = [
            block('cover', 0, 0, 'paragraph_title', '书名', level=1),
            block('h2a', 1, 0, 'paragraph_title', '导读甲', level=2),
            block('h2b', 2, 0, 'paragraph_title', '导读乙', level=2),
            block('h3b', 2, 1, 'paragraph_title', '导读乙小节', level=3),
            block('ch1', 3, 0, 'paragraph_title', '第一章 正文', level=1),
            block('s3a', 3, 1, 'paragraph_title', '跳级小节甲', level=3),
            block('s3b', 3, 2, 'paragraph_title', '跳级小节乙', level=3),
            block('s4b', 3, 3, 'paragraph_title', '跳级子节', level=4),
            block('s2c', 3, 4, 'paragraph_title', '常规小节丙', level=2),
        ]
        result = prepare(document(*rows, page_count=4), structure_overrides={
            'cover': dict(role='body', level=None),
            's3a': dict(role='heading', level=3),
            's3b': dict(role='heading', level=3),
            's4b': dict(role='heading', level=4),
            's2c': dict(role='heading', level=2),
        })
        levels = [(b['source_id'], b['level']) for b in result['blocks'] if b['role'] == 'heading']
        self.assertEqual(levels, [
            ('h2a', 1), ('h2b', 1), ('h3b', 2),
            ('ch1', 1), ('s3a', 2), ('s3b', 2), ('s4b', 3), ('s2c', 2),
        ])


if __name__ == '__main__':
    unittest.main()
