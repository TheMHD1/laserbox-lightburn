"""Geometry of the 1.1.9 MLP desktop camera preview, in its own coordinate system.

Independent square-to-quadrilateral homographies. All dimensions describe the
desktop model.
"""
from __future__ import annotations

from io import BytesIO
import math

from .camera import CameraError
from .grid_camera import COLS, ROWS, DEFAULT_SIZE, GridCamera

CELL = 40
SIZE = (CELL * (COLS-1), CELL * (ROWS-1))
PITCH_MM = 10
VIEW_MM = (PITCH_MM*(COLS-1), PITCH_MM*(ROWS-1))


def _bounded(value, limit):
    if type(value) not in (float, int) or not 0 <= value <= limit:
        raise CameraError("Value outside the desktop camera model.")
    return float(value)


def _quad_matrix(a, b, c, d):
    """Map a unit square to a,b,c,d clockwise from the top left, in sensor pixels."""
    x0, y0 = a
    x1, y1 = b
    x2, y2 = c
    x3, y3 = d
    bx, by = x1-x2, y1-y2
    dx, dy = x3-x2, y3-y2
    ex, ey = x0-x1+x2-x3, y0-y1+y2-y3
    det = bx*dy-dx*by
    if abs(det) < 1e-9:
        raise CameraError("Degenerate camera cell.")
    g, h = (ex*dy-ey*dx)/det, (bx*ey-by*ex)/det
    if min(1+g, 1+h, 1+g+h) <= 1e-8:
        raise CameraError("Camera projection crosses infinity.")
    return (x1*(1+g)-x0, x3*(1+h)-x0, x0, y1*(1+g)-y0, y3*(1+h)-y0, y0, g, h)


def _pillow_matrix(m):
    """Pillow evaluates output pixel centres. Align them to the worker's integer grid."""
    a, b, c, d, e, f, g, h = m
    # In each 40 px tile, (x,y)=(0,0) queries node (0,0). Input pixel
    # indices are centres, while Pillow represents the corner at (0,0).
    den = CELL - (g+h)/2
    return ((a+g/2)/den, (b+h/2)/den, (CELL*c-(a+b)/2)/den+.5,
            (d+g/2)/den, (e+h/2)/den, (CELL*f-(d+e)/2)/den+.5, g/den, h/den)


class StockPlane:
    """Model one specified material surface."""

    def __init__(self, grid: GridCamera, thickness_mm=3.0):
        if tuple(grid.image_size) != DEFAULT_SIZE:
            raise CameraError("The MLP view requires a 2592 × 1944 sensor grid.")
        self.grid_id = grid.grid_id
        self.height = _bounded(thickness_mm, 21)
        focus = _bounded(grid.focus, 21)
        if focus == 0:
            raise CameraError("A positive active-grid focus is required.")
        # The sphere projection used by the desktop app has two reference
        # depths. Camera offsets are zero in this version's active caller.
        z = 173.0 + (self.height-3)*1.175 - focus
        def shift(i, j, point):
            x, y = (i-25.5)*10, (j-15.5)*10
            rr = x*x + y*y
            change = 2400*(1/(60+math.sqrt(rr+170**2))-1/(60+math.sqrt(rr+z*z)))
            # JS Math.round ties toward positive infinity.
            return dict(x=math.floor(point[0]+x*change+.5), y=math.floor(point[1]+y*change+.5))

        adjusted = [[shift(i, j, p) for i, p in enumerate(row)] for j, row in enumerate(grid.points)]
        # Revalidate bounds and all cell orientations after height adjustment.
        self.nodes = GridCamera.from_dict({"type": "second", "points": adjusted}).points
        self.tiles = []
        for row, next_row in zip(self.nodes, self.nodes[1:]):
            self.tiles.append([_quad_matrix(a, b, c, d)
                               for a, b, c, d in zip(row, row[1:], next_row[1:], next_row)])
        self.tiles = tuple(map(tuple, self.tiles))

    def sensor_pixel(self, x_mm, y_mm):
        """Sensor pixel for a calibration-worker point, before the editor rotation."""
        x, y = _bounded(x_mm, VIEW_MM[0])/PITCH_MM, _bounded(y_mm, VIEW_MM[1])/PITCH_MM
        i, j = min(int(x), COLS-2), min(int(y), ROWS-2)
        a, b, c, d, e, f, g, h = self.tiles[j][i]
        u, v = x-i, y-j
        scale = 1/(1+g*u+h*v)
        return (a*u+b*v+c)*scale, (d*u+e*v+f)*scale

    def render(self, image):
        from PIL import Image
        if image.size != DEFAULT_SIZE or image.mode != "RGB":
            raise CameraError("Unexpected sensor image size or mode.")
        dst = Image.new("RGB", SIZE)
        for j, row in enumerate(self.tiles):
            for i, matrix in enumerate(row):
                patch = image.transform((CELL, CELL), Image.Transform.PERSPECTIVE,
                                        _pillow_matrix(matrix), Image.Resampling.BILINEAR)
                dst.paste(patch, (i*CELL, j*CELL))
        return dst

    def jpeg(self, data: bytes, *, correction=None, editor=False):
        """Rectify one in-memory camera frame. No writes, EXIF or machine controls."""
        try:
            from PIL import Image
            with Image.open(BytesIO(data), formats=("JPEG",)) as photo:
                if photo.size != DEFAULT_SIZE:
                    raise CameraError("The camera frame differs from the active grid.")
                with photo.convert("RGB") as rgb:
                    buf = BytesIO()
                    def save(frame):
                        # Laserbox 1.1.9 Education flat-mode ElementLoader.refreshBackground
                        # negates both axes about the centre *after* the grid correction.
                        # Leave the raw camera and existing worker-oriented feeds unchanged.
                        if editor:
                            with frame.transpose(Image.Transpose.ROTATE_180) as rotated:
                                rotated.save(buf, "JPEG", quality=90, subsampling=0)
                        else:
                            frame.save(buf, "JPEG", quality=90, subsampling=0)
                    with self.render(rgb) as plane:
                        if correction is not None:
                            from .connect.illumination import balance
                            with balance(plane, correction) as view:
                                save(view)
                        else:
                            save(plane)
                    return buf.getvalue()
        except ImportError as exc:
            raise CameraError("Install the pinned imaging library for the stock view.") from exc
        except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
            raise CameraError("The camera frame could not be rectified.") from exc
