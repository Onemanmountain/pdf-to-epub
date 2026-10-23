import copy
import unittest

from engine.v050.paragraphs import inherit


LEFT = 'This is a sufficiently long preceding source'
RIGHT = 'and this is a sufficiently long following source'


def block(sid, text, page=0, role='body', **fields):
    return dict(source_id=sid, text=text, page=page, order=0, role=role,
                omitted=False, join_previous=False, **fields)


def prepared(rows):
    return dict(blocks=rows, operations=[], stats={}, issues=[dict(
        kind='paragraph_boundary', source_ids=['a', 'b'], page=1, severity='low', issue_id='boundary')])


class SourceParagraphTests(unittest.TestCase):
    def run_pair(self, markdown, rows=None, protected=()):
        rows = rows or [block('a', LEFT), block('b', RIGHT, page=1)]
        return inherit({'markdown': markdown}, prepared(rows), protected)

    def test_exact_unique_same_paragraph_and_immutable_inputs(self):
        state = prepared([block('a', LEFT), block('b', RIGHT, page=1)])
        original = copy.deepcopy(state)
        result = inherit({'markdown': LEFT + '\n' + RIGHT}, state)
        self.assertEqual(state, original)
        self.assertTrue(result['blocks'][1]['join_previous'])
        self.assertEqual(result['blocks'][1]['join_separator'], '\n')
        self.assertEqual(result['blocks'][1]['text'], RIGHT)
        self.assertFalse(result['issues'])

    def test_empty_and_space_separator_preserved(self):
        for gap in ['', ' ']:
            result = self.run_pair(LEFT + gap + RIGHT)
            self.assertTrue(result['blocks'][1]['join_previous'])
            self.assertEqual(result['blocks'][1]['join_separator'], gap)

    def test_real_paragraph_break_retains_alert(self):
        result = self.run_pair(LEFT + '\n \n' + RIGHT)
        self.assertFalse(result['blocks'][1]['join_previous'])
        self.assertEqual(result['issues'][0]['source_markdown_status'], 'source_markdown_break')

    def test_repeated_long_and_both_short_sources_do_not_anchor(self):
        self.assertFalse(self.run_pair(LEFT + ' ' + RIGHT + '\n\n' + LEFT)['blocks'][1]['join_previous'])
        rows = [block('a', 'brief'), block('b', 'short', page=1)]
        self.assertFalse(self.run_pair('brief short', rows)['blocks'][1]['join_previous'])

    def test_adjacent_complete_short_source_in_both_directions(self):
        for a, b in [(LEFT, 'end.'), ('begin', RIGHT)]:
            result = self.run_pair(a + ' ' + b, [block('a', a), block('b', b, page=1)])
            self.assertTrue(result['blocks'][1]['join_previous'])
            self.assertEqual(result['operations'][0]['anchor_mode'], 'unique_long_with_adjacent_full_short')
            self.assertEqual(result['blocks'][1]['join_separator'], ' ')

    def test_globally_repeated_short_source_is_located_only_by_long_neighbor(self):
        for a, b in [(LEFT, 'again'), ('again', RIGHT)]:
            markdown = 'again\n\n' + a + b + '\n\nagain'
            result = self.run_pair(markdown, [block('a', a), block('b', b, page=1)])
            self.assertTrue(result['blocks'][1]['join_previous'])
            self.assertEqual(result['blocks'][1]['join_separator'], '')

    def test_nonadjacent_short_source_is_not_searched_for(self):
        for a, b in [(LEFT, 'end.'), ('begin', RIGHT)]:
            result = self.run_pair(a + ' intervening words ' + b, [block('a', a), block('b', b, page=1)])
            self.assertFalse(result['blocks'][1]['join_previous'])
            self.assertEqual(result['issues'][0]['source_markdown_status'], 'source_short_not_adjacent')

    def test_short_source_does_not_borrow_a_tail_already_owned_by_previous_source(self):
        preceding = 'A different complete source that ends with short'
        rows = [block('c', preceding), block('a', 'short'), block('b', RIGHT, page=1)]
        result = self.run_pair(preceding + ' ' + RIGHT, rows)
        self.assertFalse(result['blocks'][-1]['join_previous'])
        self.assertEqual(result['issues'][0]['source_markdown_status'], 'source_anchor_nonmonotonic')

    def test_one_short_source_cannot_have_conflicting_left_and_right_contexts(self):
        rows = [block('a', LEFT), block('b', 'echo'), block('c', RIGHT)]
        result = self.run_pair(LEFT + 'echo hidden content echo' + RIGHT, rows)
        self.assertFalse(any(row['join_previous'] for row in result['blocks']))
        self.assertEqual(result['issues'][0]['source_markdown_status'], 'source_short_context_ambiguous')

    def test_repeated_complete_paragraphs_cannot_disambiguate_a_long_anchor(self):
        rows = [block('a', LEFT), block('b', 'short', page=1)]
        result = self.run_pair((LEFT + 'short\n\n') * 2, rows)
        self.assertFalse(result['blocks'][1]['join_previous'])

    def test_short_pair_still_preserves_source_paragraph_break(self):
        rows = [block('a', LEFT), block('b', 'end.', page=1)]
        result = self.run_pair(LEFT + '\n\nend.', rows)
        self.assertFalse(result['blocks'][1]['join_previous'])
        self.assertEqual(result['issues'][0]['source_markdown_status'], 'source_markdown_break')

    def test_nonmonotonic_and_overlapping_full_anchors_rejected(self):
        self.assertFalse(self.run_pair(RIGHT + ' ' + LEFT)['blocks'][1]['join_previous'])
        rows = [block('a', LEFT + ' ' + RIGHT), block('b', RIGHT, page=1)]
        self.assertFalse(self.run_pair(LEFT + ' ' + RIGHT, rows)['blocks'][1]['join_previous'])

    def test_an_anchor_out_of_order_with_its_neighbor_is_not_used(self):
        third = 'The neighboring source is actually earlier in the draft'
        rows = [block('a', LEFT), block('b', RIGHT), block('c', third)]
        result = self.run_pair(LEFT + ' ' + third + ' ' + RIGHT, rows)
        self.assertFalse(result['blocks'][1]['join_previous'])

    def test_lists_quotes_headings_and_hardbreaks_are_not_plain_paragraphs(self):
        for markdown in ['- ' + LEFT + '\n- ' + RIGHT, '> ' + LEFT + '\n> ' + RIGHT,
                         '# ' + LEFT + '\n' + RIGHT, LEFT + '  \n' + RIGHT]:
            self.assertFalse(self.run_pair(markdown)['blocks'][1]['join_previous'], markdown)

    def test_visible_heading_unknown_or_unpaired_note_blocks_join(self):
        for role in ['heading', 'unknown', 'footnote']:
            rows = [block('a', LEFT), block('middle', 'intervening content', role=role), block('b', RIGHT, page=1)]
            result = self.run_pair(LEFT + ' ' + RIGHT, rows)
            self.assertFalse(result['blocks'][-1]['join_previous'])
            self.assertTrue(result['issues'])

    def test_matched_note_moves_only_when_draft_itself_is_continuous(self):
        rows = [block('a', LEFT), block('note', 'known note body', role='footnote', footnote={'note_id': 'n'}),
                block('b', RIGHT, page=1)]
        self.assertTrue(self.run_pair(LEFT + ' ' + RIGHT, rows)['blocks'][-1]['join_previous'])
        result = self.run_pair(LEFT + '\nknown note body\n' + RIGHT, rows)
        self.assertFalse(result['blocks'][-1]['join_previous'])

    def test_omitted_furniture_still_present_in_markdown_is_a_barrier(self):
        result = self.run_pair(LEFT + '\nrunning header\n' + RIGHT)
        self.assertFalse(result['blocks'][1]['join_previous'])

    def test_explicit_negative_join_decision_is_preserved(self):
        result = self.run_pair(LEFT + ' ' + RIGHT, protected={'b'})
        self.assertFalse(result['blocks'][1]['join_previous'])
        self.assertEqual(result['issues'][0]['source_markdown_status'], 'explicit_join_decision')

    def test_explicit_positive_join_decision_survives_source_break(self):
        rows = [block('a', LEFT), block('b', RIGHT, page=1)]
        rows[1].update(join_previous=True, join_previous_source_id='a', join_separator=' ')
        result = self.run_pair(LEFT + '\n\n' + RIGHT, rows, {'b'})
        self.assertTrue(result['blocks'][1]['join_previous'])
        self.assertEqual(result['blocks'][1]['join_separator'], ' ')

    def test_existing_automatic_join_inherits_empty_english_word_separator(self):
        left, right = 'A very long passage ends with revo', 'lution and continues on the next page'
        rows = [block('a', left), block('b', right, page=1)]
        rows[1].update(join_previous=True, join_previous_source_id='a')
        result = self.run_pair(left + right, rows)
        self.assertEqual(result['blocks'][1]['join_separator'], '')
        self.assertEqual(result['stats']['source_paragraph_joins'], 0)
        self.assertEqual(result['stats']['source_paragraph_separators'], 1)

    def test_same_page_continuity_and_skipped_page_barrier(self):
        rows = [block('a', LEFT), block('b', RIGHT)]
        self.assertTrue(self.run_pair(LEFT + ' ' + RIGHT, rows)['blocks'][1]['join_previous'])
        rows[1]['page'] = 2
        self.assertFalse(self.run_pair(LEFT + ' ' + RIGHT, rows)['blocks'][1]['join_previous'])

    def test_dense_independent_index_entries_do_not_inherit_bad_draft_join(self):
        rows = [block(str(i), f'Term number {i} (Translation {i}), 123, 234') for i in range(6)]
        rows[-2]['source_id'], rows[-1]['source_id'] = 'a', 'b'
        markdown = '\n'.join(row['text'] for row in rows)
        result = self.run_pair(markdown, rows)
        self.assertFalse(any(row['join_previous'] for row in result['blocks']))
        self.assertEqual(result['issues'][0]['source_markdown_status'], 'independent_index_entries')


if __name__ == '__main__':
    unittest.main()
