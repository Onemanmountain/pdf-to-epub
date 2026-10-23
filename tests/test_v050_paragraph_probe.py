import unittest

from PIL import Image, ImageDraw

from scripts.v050_paragraph_probe import assess, page_geometry


def page(prefix, margin=100, first_flush=False, last_full=False, witnesses=3, font=20):
    """Rectangular glyphs make layout tests independent of fonts and book wording."""
    image = Image.new('L', (1000, 1200), 255)
    draw = ImageDraw.Draw(image)
    blocks = []
    for paragraph in range(4):
        top = 140 + paragraph * 230
        indent = not (paragraph == 0 and first_flush) and paragraph < witnesses
        for line in range(4):
            start = margin + (48 if line == 0 and indent else 0)
            end = margin + (834 if line != 3 or (paragraph == 3 and last_full) else 354)
            for x in range(start, end - 17, 24):
                draw.rectangle((x, top + line * 44, x + 17, top + line * 44 + font - 1), fill=0)
        blocks.append(dict(source_id=f'{prefix}{paragraph}', text='unfinished content',
                           bbox=[margin / 1000, top / 1200, (margin + 835) / 1000,
                                 (top + 132 + font) / 1200]))
    return image, blocks


class ParagraphProbeTests(unittest.TestCase):
    def evaluate(self, left_options=None, right_options=None):
        left_image, left = page('a', margin=120, last_full=True, **(left_options or {}))
        right_image, right = page('b', margin=80, first_flush=True, **(right_options or {}))
        return assess(left[-1], right[0], page_geometry(left_image, left),
                      page_geometry(right_image, right))

    def test_separate_page_margins_and_clear_indent_witnesses(self):
        accepted, _, evidence = self.evaluate()
        self.assertTrue(accepted)
        self.assertEqual(evidence['next_indent_fonts'], 0)
        self.assertEqual(len(evidence['next_page']['indent_witnesses']), 2)

    def test_short_previous_last_line_rejected(self):
        image, blocks = page('a', last_full=False)
        other, rows = page('b', first_flush=True)
        accepted, reason, _ = assess(blocks[-1], rows[0], page_geometry(image, blocks), page_geometry(other, rows))
        self.assertFalse(accepted)
        self.assertIn('full_last_line', reason)

    def test_new_indented_paragraph_rejected(self):
        image, blocks = page('a', last_full=True)
        other, rows = page('b', first_flush=False)
        accepted, reason, _ = assess(blocks[-1], rows[0], page_geometry(image, blocks), page_geometry(other, rows))
        self.assertFalse(accepted)
        self.assertIn('flush_next_line', reason)

    def test_only_one_indented_witness_rejected(self):
        accepted, reason, _ = self.evaluate(right_options={'witnesses': 2})
        self.assertFalse(accepted)
        self.assertIn('other_indented_paragraphs', reason)

    def test_changed_font_rejected(self):
        accepted, reason, _ = self.evaluate(right_options={'font': 30})
        self.assertFalse(accepted)
        self.assertIn('matching_font', reason)

    def test_sentence_ending_rejected_even_when_geometry_matches(self):
        image, blocks = page('a', last_full=True)
        other, rows = page('b', first_flush=True)
        blocks[-1]['text'] = '完整句子。”'
        accepted, reason, _ = assess(blocks[-1], rows[0], page_geometry(image, blocks), page_geometry(other, rows))
        self.assertFalse(accepted)
        self.assertIn('unfinished_sentence', reason)

    def test_multiple_columns_rejected(self):
        image, blocks = page('a', last_full=True)
        blocks.extend([dict(source_id='column-a', bbox=[.1, .9, .45, .95]),
                       dict(source_id='column-b', bbox=[.55, .9, .9, .95])])
        profile = page_geometry(image, blocks)
        self.assertFalse(profile['usable'])
        self.assertTrue(profile['multiple_columns'])

    def ending_is_rejected(self, text, note=False):
        image, blocks = page('a', last_full=True)
        other, rows = page('b', first_flush=True)
        blocks[-1]['text'] = text
        if note:
            blocks[-1]['note_ref_spans'] = [dict(start=len(text) - 1, end=len(text), literal=text[-1])]
        accepted, _, _ = assess(blocks[-1], rows[0], page_geometry(image, blocks), page_geometry(other, rows))
        self.assertFalse(accepted)

    # Frozen probe v1 has known terminal-punctuation gaps. These must pass
    # before any future production integration; the audited v1 stays unchanged.
    @unittest.expectedFailure
    def test_known_limit_english_period(self):
        self.ending_is_rejected('Complete sentence.')

    @unittest.expectedFailure
    def test_known_limit_ellipsis(self):
        self.ending_is_rejected('话音未落……')

    @unittest.expectedFailure
    def test_known_limit_ending_hidden_by_exact_note_span(self):
        self.ending_is_rejected('完整句子。①', note=True)


if __name__ == '__main__':
    unittest.main()
