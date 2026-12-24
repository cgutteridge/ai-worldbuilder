"""Front gables for ``house_build`` pitched roofs (task 707).

Pure geometry: it places nothing. A gable is a cross roof whose ridge runs from the front of
a house back into the main roof. Its height is laid on the same half-block scale as the main
roof and the higher of the two wins, so the valleys fall out of the heightfield, and the
builder's attic backing closes the front wall into a triangle under it.
"""
from __future__ import annotations

import math

from cellmath import DIRS
from roof_geometry import fit_rotated_rectangle

PLACES = ('left', 'centre', 'right')
DEFAULT_WIDTH, MIN_WIDTH, MAX_WIDTH = 5, 3, 15


def validate_rows(label: str, rows) -> list[dict]:
    """Check one house's ``gables`` value and fill defaults.

    @param label: house label (for error text)
    @param rows: ``[{at: left|centre|right, width: int}, ...]``
    @returns: rows with both keys set
    @raises ValueError: on a wrong type, unknown key or out-of-range value
    """
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'gables[{label!r}] must be a non-empty list')
    out = []
    for row in rows:
        if not isinstance(row, dict) or set(row) - {'at', 'width'}:
            raise ValueError(f'gables[{label!r}] rows take only "at" and "width"')
        at, width = row.get('at', 'centre'), row.get('width', DEFAULT_WIDTH)
        if at not in PLACES:
            raise ValueError(f'gables[{label!r}].at must be one of {PLACES}')
        if isinstance(width, bool) or not isinstance(width, int) or not MIN_WIDTH <= width <= MAX_WIDTH:
            raise ValueError(f'gables[{label!r}].width must be an integer in [{MIN_WIDTH}, {MAX_WIDTH}]')
        out.append({'at': at, 'width': width})
    return out


def front_axis(cells: set, front: str) -> tuple[float, float]:
    """Unit vector out of the front of a house: the fitted rectangle's side nearest ``front``.

    @param cells: house columns
    @param front: ``N`` ``S`` ``E`` or ``W``
    @returns: ``(x, z)`` unit vector; the compass direction for a square-on or irregular outline
    """
    fit = fit_rotated_rectangle(cells)
    if fit is None:
        return DIRS[front]
    c, s = math.cos(math.radians(fit[0])), math.sin(math.radians(fit[0]))
    fx, fz = DIRS[front]
    return max(((c, s), (-c, -s), (-s, c), (s, -c)), key=lambda a: a[0] * fx + a[1] * fz)


def gable_depths(cells: set, front: str, row: dict, columns) -> tuple[dict, int]:
    """Roof distance steps of one gable over ``columns``, on the scale of the edge distance field.

    Left and right are as seen by someone in the street facing the house. Depth rises from
    0 just outside the gable's sides to the ridge, holds to the middle of the house, and
    then hips down, so the ridge reaches the main roof without running through to the rear.

    @param cells: the house's roofed columns
    @param front: face direction onto the street
    @param row: a validated gable row
    @param columns: roof columns that may be raised (footprint and eave ring)
    @returns: ``({(x, z): (depth, (uphill_x, uphill_z))}, width used)``; the width is narrowed
        to the house when the row asks for more
    """
    fx, fz = front_axis(cells, front)
    rx, rz = fz, -fx   # the viewer's right hand

    def across(c):
        return (c[0] + 0.5) * rx + (c[1] + 0.5) * rz

    def forward(c):
        return (c[0] + 0.5) * fx + (c[1] + 0.5) * fz

    sides = [across(c) for c in cells]
    left, right = min(sides) - 0.5, max(sides) + 0.5
    width = min(row['width'], math.floor(right - left + 1e-9))
    lo = {'left': left, 'right': right - width,
          'centre': left + math.floor((right - left - width) / 2 + 1e-9)}[row['at']]
    depths = [forward(c) for c in cells]
    middle = (min(depths) + max(depths)) / 2
    apex = (width + 1) // 2
    out = {}
    for c in columns:
        a = across(c) - lo
        side = min(a, width - a) + 0.5
        rear = apex - max(0.0, middle - forward(c))
        d = min(side, rear)
        if d <= 1e-9:
            continue
        if rear < side:
            uphill = (fx, fz)
        elif abs(a - width / 2) < 1e-9:
            uphill = (0.0, 0.0)
        else:
            sign = 1 if a < width / 2 else -1
            uphill = (sign * rx, sign * rz)
        out[c] = (d, uphill)
    return out, width
