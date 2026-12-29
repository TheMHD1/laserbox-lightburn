"""Bend the flat bed picture so that it lies where the laser marks.

The correction comes from burned marks, see laserbox/shop/align.py. LightBurn can
move, turn and stretch a picture but not bend it, so it is done here, before
LightBurn gets it. The machine's own calibration is not changed.
"""
from io import BytesIO

CELL = 40                    # pixels, 10 mm. Within one cell the picture is only stretched
PX = 4                       # per mm, as stock_camera.py


def mesh(beam, thickness, size):
    """(output box, source corners) for PIL, corners as NW, SW, SE, NE."""
    low, high = beam.thickness_range         # at other heights the nearest measured one is far better than none
    thickness = min(max(thickness, low), high)
    width, height = size
    at = {}
    for x in range(0, width + 1, CELL):
        for y in range(0, height + 1, CELL):
            px, py = beam.bed_to_photo(x / PX, y / PX, thickness)
            at[x, y] = px * PX, py * PX
    return [((x, y, x + CELL, y + CELL),
             (*at[x, y], *at[x, y + CELL], *at[x + CELL, y + CELL], *at[x + CELL, y]))
            for x in range(0, width, CELL) for y in range(0, height, CELL)]


def bend(jpeg, beam, thickness):
    """The corrected JPEG, or the same bytes when nothing was measured yet."""
    if not beam.calibrated:
        return jpeg
    from PIL import Image
    with Image.open(BytesIO(jpeg), formats=("JPEG",)) as photo:
        flat = photo.convert("RGB")
    out = flat.transform(flat.size, Image.Transform.MESH, mesh(beam, thickness, flat.size),
                         Image.Resampling.BILINEAR)
    buf = BytesIO()
    out.save(buf, "JPEG", quality=92, subsampling=0)
    return buf.getvalue()
