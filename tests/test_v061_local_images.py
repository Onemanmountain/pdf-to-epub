import base64
import io
import unittest
from unittest.mock import patch
from PIL import Image
from engine.v060.local_images import render_local_images


class LocalImageTests(unittest.TestCase):
    def test_submitted_png_matches_dimensions_and_keeps_original_geometry(self):
        stream = io.BytesIO()
        Image.new('RGB', (2052, 3192), 'white').save(stream, format='PNG')
        item = dict(page=3, width=2052, height=3192, crop_box=[0., 0., 1., 1.],
                    base64_png=base64.b64encode(stream.getvalue()).decode('ascii'))
        with patch('engine.v060.local_images.render_images', return_value=[item]):
            result = render_local_images({}, {})[0]
        with Image.open(io.BytesIO(base64.b64decode(result['base64_png']))) as image:
            self.assertEqual(image.size, (result['width'], result['height']))
            self.assertEqual(max(image.size), 1600)
        self.assertEqual(result['crop_box'], [0., 0., 1., 1.])
        self.assertEqual(result['page'], 3)

    def test_no_upscaling_or_pixel_change_for_small_images(self):
        item = dict(width=400, height=600, base64_png='unchanged', crop_box=[.1,.2,.3,.4])
        with patch('engine.v060.local_images.render_images', return_value=[item]):
            result = render_local_images({}, {})[0]
        self.assertEqual(result['base64_png'], 'unchanged')
        with self.assertRaises(ValueError):
            render_local_images({}, {}, max_edge=True)
