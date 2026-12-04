"""Smooth tube meshes around controller curves (pure Python, no Maya needed).

Unreal draws Control Rig controls as static meshes, so every Maya controller
curve is exported as a thin tube around it. The tube is one continuous piece:

* one ring of ``sides`` vertices per curve point, shared by the segments on
  both sides of it, so the tube never opens or overlaps at a bend;
* rings are turned along the curve by parallel transport (no sudden twist),
  and on a closed curve any leftover twist is spread evenly over the loop;
* at a corner the ring is stretched across the bend (a mitre joint) so the
  tube keeps its width, like a bent pipe;
* points on straight runs are dropped, so straight lines cost one segment;
* open curves get a flat cap at each end.

Cost: ``sides`` vertices per point and ``2 * sides`` triangles per segment.
"""

import math

TUBE_VERSION = 2        # part of the shape id: a new version re-imports every shape
TUBE_SIDES = 8
MAX_MITRE = 3.0         # cap on the corner stretch (very sharp turns)
STRAIGHT_DEGREES = 0.5  # a point that turns the curve less than this is dropped


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _add(a, b):
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def _scale(a, s):
    return [a[0] * s, a[1] * s, a[2] * s]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _norm(v):
    length = math.sqrt(_dot(v, v))
    return [c / length for c in v] if length > 1e-9 else [0.0, 0.0, 0.0]


def _perpendicular(t):
    helper = [0.0, 1.0, 0.0] if abs(t[1]) < 0.9 else [1.0, 0.0, 0.0]
    return _norm(_cross(helper, t))


def _clean(points, closed):
    """Drop repeated points and points on straight runs."""
    out = []
    for p in points:
        if not out or max(abs(p[i] - out[-1][i]) for i in range(3)) > 1e-6:
            out.append(list(p))
    if closed and len(out) > 1 and max(abs(out[0][i] - out[-1][i]) for i in range(3)) <= 1e-4:
        out.pop()
    limit = math.cos(math.radians(STRAIGHT_DEGREES))
    changed = True
    while changed and len(out) > (3 if closed else 2):
        changed = False
        n = len(out)
        indices = range(n) if closed else range(1, n - 1)
        for i in indices:
            a, b, c = out[i - 1], out[i], out[(i + 1) % n]
            if _dot(_norm(_sub(b, a)), _norm(_sub(c, b))) >= limit:
                out.pop(i)
                changed = True
                break
    return out


def _rotate_about(v, axis, angle):
    """Rotate v (perpendicular to the unit axis) about the axis."""
    return _add(_scale(v, math.cos(angle)), _scale(_cross(axis, v), math.sin(angle)))


def _strand_rings(points, closed, radius, sides):
    """Ring vertex positions per point for one strand."""
    n = len(points)
    segments = n if closed else n - 1
    dirs = [_norm(_sub(points[(i + 1) % n], points[i])) for i in range(segments)]

    tangents, incoming, outgoing = [], [], []
    for i in range(n):
        d_in = dirs[i - 1] if (closed or i > 0) else None
        d_out = dirs[i] if (closed or i < n - 1) else None
        t = _norm(_add(d_in, d_out)) if d_in and d_out else (d_in or d_out)
        if t == [0.0, 0.0, 0.0]:        # the curve doubles back on itself
            t = d_out
        tangents.append(t)
        incoming.append(d_in)
        outgoing.append(d_out)

    # Parallel transport: each ring turns as little as possible from the last.
    normals = [_perpendicular(tangents[0])]
    for i in range(1, n):
        t = tangents[i]
        nrm = _norm(_sub(normals[-1], _scale(t, _dot(normals[-1], t))))
        normals.append(nrm if nrm != [0.0, 0.0, 0.0] else _perpendicular(t))
    if closed:
        t0 = tangents[0]
        end = _norm(_sub(normals[-1], _scale(t0, _dot(normals[-1], t0))))
        if end != [0.0, 0.0, 0.0]:
            twist = math.atan2(_dot(_cross(end, normals[0]), t0), _dot(end, normals[0]))
            normals = [_rotate_about(normals[i], tangents[i], twist * i / float(n)) for i in range(n)]

    rings = []
    for i in range(n):
        t, nrm = tangents[i], normals[i]
        bin_ = _cross(t, nrm)
        stretch, bend = 1.0, None
        if incoming[i] and outgoing[i]:
            half_cos = _dot(incoming[i], t)
            stretch = min(1.0 / max(half_cos, 1e-3), MAX_MITRE)
            bend = _norm(_sub(outgoing[i], incoming[i]))
        ring = []
        for k in range(sides):
            angle = 2.0 * math.pi * k / sides
            offset = _scale(_add(_scale(nrm, math.cos(angle)), _scale(bin_, math.sin(angle))), radius)
            if bend and bend != [0.0, 0.0, 0.0] and stretch > 1.0:
                offset = _add(offset, _scale(bend, (stretch - 1.0) * _dot(offset, bend)))
            ring.append(_add(points[i], offset))
        rings.append(ring)
    return rings


def tube_mesh(strands, radius, sides=TUBE_SIDES):
    """Polygon data for tubes around polylines.

    ``strands`` is a list of {'raw' or 'points': [[x, y, z], ...], 'closed': bool}.
    Returns (points, counts, connects) for maya.api.OpenMaya.MFnMesh.create:
    quads along the tube, one n-gon cap at each open end, faces pointing out.
    """
    out_points, counts, connects = [], [], []
    for strand in strands:
        raw = strand.get('raw') or strand.get('points') or []
        closed = bool(strand.get('closed'))
        # An "open" curve whose last point is its first (a linear square drawn
        # with a closing CV) is a loop: join it instead of capping both ends.
        if not closed and len(raw) > 3 and max(abs(raw[0][i] - raw[-1][i]) for i in range(3)) <= 1e-4:
            closed = True
        pts = _clean(raw, closed)
        if len(pts) < 2:
            continue
        if closed and len(pts) < 3:
            closed = False
        rings = _strand_rings(pts, closed, radius, sides)
        base = len(out_points)
        for ring in rings:
            out_points.extend(ring)
        n = len(rings)

        def vid(i, k):
            return base + (i % n) * sides + (k % sides)

        for i in range(n if closed else n - 1):
            for k in range(sides):
                counts.append(4)
                connects.extend([vid(i, k), vid(i, k + 1), vid(i + 1, k + 1), vid(i + 1, k)])
        if not closed:
            counts.append(sides)
            connects.extend([vid(0, k) for k in reversed(range(sides))])
            counts.append(sides)
            connects.extend([vid(n - 1, k) for k in range(sides)])
    return out_points, counts, connects
