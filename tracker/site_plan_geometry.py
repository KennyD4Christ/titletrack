"""The outline of a plot on a site plan: checking it, and putting it in one canonical form. Pure: no database.

An outline is a list of points [x, y] in the plan's own coordinates: x and y between 0 and 1, from the top-left
corner of the image, whatever size the image is shown at. It lists the corners once, in order, and is closed for you:
do not repeat the first point at the end.

Everything is judged on a grid of one millionth: each coordinate is rounded to 6 decimals and then handled as a whole
number, so the tests below (area, crossing, touching) are exact, with no floating-point surprises. What is stored
and returned is the rounded outline.

Rejected, each with a message a person can act on: not a list; fewer than 3 or more than SITE_PLAN_MAX_VERTICES
points; a point that is not a pair of plain numbers (text, true/false, NaN and infinity included); a coordinate
outside 0 to 1; the same point twice in a row (the last point repeating the first included); points in a straight
line; an outline that crosses or touches itself (a bow-tie, a corner resting on another side, a side that
doubles back over itself); an outline smaller than SITE_PLAN_MIN_REGION_AREA of the plan. The frontend checks the same
things for a quick answer; this is the check that counts."""
import math

from django.conf import settings

SCALE = 1_000_000
DEFAULT_MAX_VERTICES = 64
DEFAULT_MIN_AREA = 0.000001


class InvalidGeometry(ValueError):
    """The outline cannot be used. The message says why (the API answers 400)."""


def max_vertices():
    return int(getattr(settings, "SITE_PLAN_MAX_VERTICES", DEFAULT_MAX_VERTICES))


def min_area():
    return float(getattr(settings, "SITE_PLAN_MIN_REGION_AREA", DEFAULT_MIN_AREA))


def clean_points(raw):
    """The outline as a list of [x, y] floats rounded to 6 decimals. Raises InvalidGeometry."""
    if not isinstance(raw, (list, tuple)):
        raise InvalidGeometry("The outline must be a list of points.")
    count = len(raw)
    if count < 3:
        raise InvalidGeometry("An outline needs at least 3 points.")
    if count > max_vertices():
        raise InvalidGeometry(f"An outline can have at most {max_vertices()} points.")

    grid = []
    for number, point in enumerate(raw, start=1):
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise InvalidGeometry(f"Point {number} must be a pair of numbers, [x, y].")
        pair = []
        for value in point:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise InvalidGeometry(f"Point {number} must contain only numbers.")
            if isinstance(value, float) and not math.isfinite(value):
                raise InvalidGeometry(f"Point {number} is not a usable number.")
            if value < 0 or value > 1:
                raise InvalidGeometry(f"Point {number} is outside the plan: x and y must be between 0 and 1.")
            pair.append(int(round(value * SCALE)))
        grid.append((pair[0], pair[1]))

    for i in range(count):
        if grid[i] == grid[(i + 1) % count]:
            if i == count - 1:
                raise InvalidGeometry("The last point repeats the first. Do not close the outline: it is closed for you.")
            raise InvalidGeometry(f"Points {i + 1} and {i + 2} are the same point.")

    # Order matters. A bow-tie's two lobes cancel, so its signed area can be exactly zero: it must be reported as
    # crossing itself, not as a straight line. So: all in one line, then crossing, and only then the size.
    if all(_cross(grid[0], grid[1], point) == 0 for point in grid[2:]):
        raise InvalidGeometry("The points are in a straight line, so they do not enclose an area.")
    if _crosses_itself(grid):
        raise InvalidGeometry("The outline crosses or touches itself. Draw it as one simple shape, "
                              "without crossing lines or a corner resting on another side.")
    twice_area = abs(sum(grid[i][0] * grid[(i + 1) % count][1] - grid[(i + 1) % count][0] * grid[i][1]
                         for i in range(count)))
    if twice_area / 2 / (SCALE * SCALE) < min_area():
        raise InvalidGeometry("The outline is too small. Zoom in and draw it larger.")
    return [[x / SCALE, y / SCALE] for x, y in grid]


# ---- exact geometry on the integer grid ----

def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _within(p, a, b):
    """p is on the box of segment a-b (used only once p is known to be on the line)."""
    return min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])


def _segments_meet(a, b, c, d):
    """True if the closed segments a-b and c-d share any point (crossing, touching or overlapping)."""
    d1, d2 = _cross(c, d, a), _cross(c, d, b)
    d3, d4 = _cross(a, b, c), _cross(a, b, d)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
        return True
    return ((d1 == 0 and _within(a, c, d)) or (d2 == 0 and _within(b, c, d))
            or (d3 == 0 and _within(c, a, b)) or (d4 == 0 and _within(d, a, b)))


def _crosses_itself(grid):
    """True if any two sides that do not share a corner meet anywhere.

    Two sides that DO share a corner are never compared, and need not be: if they overlapped (one doubling back
    over the other), the far end of one would lie on the other, and that end is also the end of a third side, which
    does not share a corner with the side it lies on, so the comparison below finds it. (With only three points
    every pair of sides shares a corner, and three points that double back are in a straight line, which is
    refused before this runs.) Corners that coincide are refused for the same reason."""
    count = len(grid)
    edges = [(grid[i], grid[(i + 1) % count]) for i in range(count)]
    for i in range(count):
        for j in range(i + 1, count):
            if j == i + 1 or (i == 0 and j == count - 1):          # neighbours: they share a corner
                continue
            (a, b), (c, d) = edges[i], edges[j]
            if _segments_meet(a, b, c, d):
                return True
    return False
