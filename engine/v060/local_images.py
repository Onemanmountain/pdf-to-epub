"""Bound local image encoding cost while recording the actual submitted pixels."""
import base64
import io
from engine.v050.review import render_images

POLICY = "local_png_max_edge_v2_focused"


def render_local_images(document, task, *, max_edge=1600):
    if type(max_edge) is not int or max_edge < 512:
        raise ValueError("local image max edge must be an integer >= 512")
    from PIL import Image
    images = render_images(document, task)
    if task.get('visual_candidates'):
        import pymupdf
        # The short candidate is the entire model observation for this call.
        # Rasterize directly from the original PDF at a readable visual scale.
        with pymupdf.open(document['pdf']) as pdf:
            for item in images:
                page=pdf[item['page']];box=item['crop_box'];r=page.rect
                clip=pymupdf.Rect(r.x0+box[0]*r.width,r.y0+box[1]*r.height,
                                  r.x0+box[2]*r.width,r.y0+box[3]*r.height)
                scale=max(2.,min(8.,768/max(clip.width,clip.height)))
                pix=page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),clip=clip,alpha=False)
                item.update(width=pix.width,height=pix.height,base64_png=base64.b64encode(pix.tobytes('png')).decode('ascii'))
    for item in images:
        item["image_policy"] = f"{POLICY}:{max_edge}"
        if max(item["width"], item["height"]) > max_edge:
            with Image.open(io.BytesIO(base64.b64decode(item["base64_png"]))) as original:
                original.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                original.save(output, format="PNG")
                item.update(width=original.width, height=original.height,
                            base64_png=base64.b64encode(output.getvalue()).decode("ascii"))
    return images
