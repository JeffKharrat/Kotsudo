"""How thick a Skeletal Mesh is around each of its bones, from its skin.

Unreal's Python can read skin weights but not vertex positions, so the mesh
is exported to a temporary glTF binary (Unreal's own exporter) and read
here: positions, joints, weights and inverse bind matrices.

For each bone, the vertices it mostly drives (weight >= ``DOMINANT``) are put
in the bone's own frame, and their distance from the bone's line (towards
its chain child) is measured. The radius is a high percentile of those
distances, so a few stray vertices don't blow it up.

Used to size the FK layer's ring controls (anim_fk_layer) so each ring sits
just outside the body.
"""

import json
import math
import os
import shutil
import struct
import tempfile

import unreal

DOMINANT = 0.5       # a vertex belongs to the bone that drives at least this much of it
PERCENTILE = 0.85    # of the vertices' distances from the bone's line
METERS_TO_CM = 100.0

_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
_FORMATS = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}
_NORMALIZE = {5121: 255.0, 5123: 65535.0}


def _read_glb(path):
    data = open(path, "rb").read()
    json_length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + json_length])
    offset = 20 + json_length
    bin_length = struct.unpack_from("<I", data, offset)[0]
    return doc, data[offset + 8:offset + 8 + bin_length]


def _accessor(doc, blob, index):
    """An accessor's items as lists of numbers (weights normalized to 0-1)."""
    acc = doc["accessors"][index]
    view = doc["bufferViews"][acc["bufferView"]]
    fmt = _FORMATS[acc["componentType"]]
    count = _COMPONENTS[acc["type"]]
    size = struct.calcsize("<" + fmt)
    stride = view.get("byteStride") or size * count
    start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    scale = _NORMALIZE.get(acc["componentType"]) if acc.get("normalized") else None
    items = []
    for i in range(acc["count"]):
        values = struct.unpack_from("<" + fmt * count, blob, start + i * stride)
        items.append([v / scale for v in values] if scale else list(values))
    return items


def _apply(matrix, point):
    """A column-major 4x4 matrix applied to a point."""
    x, y, z = point
    m = matrix
    return (m[0] * x + m[4] * y + m[8] * z + m[12],
            m[1] * x + m[5] * y + m[9] * z + m[13],
            m[2] * x + m[6] * y + m[10] * z + m[14])


def _invert_affine(m):
    """Inverse of a column-major affine 4x4 matrix."""
    a, b, c = m[0], m[4], m[8]
    d, e, f = m[1], m[5], m[9]
    g, h, i = m[2], m[6], m[10]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    inv = [(e * i - f * h) / det, -(b * i - c * h) / det, (b * f - c * e) / det,
           -(d * i - f * g) / det, (a * i - c * g) / det, -(a * f - c * d) / det,
           (d * h - e * g) / det, -(a * h - b * g) / det, (a * e - b * d) / det]
    t = (m[12], m[13], m[14])
    tx = -(inv[0] * t[0] + inv[1] * t[1] + inv[2] * t[2])
    ty = -(inv[3] * t[0] + inv[4] * t[1] + inv[5] * t[2])
    tz = -(inv[6] * t[0] + inv[7] * t[1] + inv[8] * t[2])
    return [inv[0], inv[3], inv[6], 0.0, inv[1], inv[4], inv[7], 0.0,
            inv[2], inv[5], inv[8], 0.0, tx, ty, tz, 1.0]


def export_glb(mesh, folder=None):
    """Export ``mesh`` to a temporary .glb; returns its path."""
    folder = folder or tempfile.mkdtemp(prefix="kotsudo_mesh_")
    path = os.path.join(folder, f"{mesh.get_name()}.glb")
    options = unreal.GLTFExportOptions()
    for prop, value in (("bake_material_inputs", unreal.GLTFMaterialBakeMode.DISABLED),
                        ("export_vertex_colors", False)):
        try:
            options.set_editor_property(prop, value)
        except Exception:
            pass
    unreal.GLTFExporter.export_to_gltf(mesh, path, options, set())
    if not os.path.exists(path):
        raise RuntimeError(f"Could not export {mesh.get_name()} to glTF.")
    return path


def bone_radii(mesh, chain_child=None):
    """{bone: radius in cm} of the mesh around each bone it skins. Bones that
    drive no vertex are left out. ``chain_child``: {bone: child bone} giving
    each bone's direction (default: its only child, else its farthest)."""
    path = export_glb(mesh)
    try:
        doc, blob = _read_glb(path)
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    skin = doc["skins"][0]
    joints = [doc["nodes"][n].get("name", str(n)) for n in skin["joints"]]
    ibms = _accessor(doc, blob, skin["inverseBindMatrices"])
    binds = [_invert_affine(m) for m in ibms]
    origin = {name: (bind[12], bind[13], bind[14]) for name, bind in zip(joints, binds)}

    # each joint's parent and children, from the node tree
    index_of = {n: i for i, n in enumerate(skin["joints"])}
    parent = {}
    for node_index, node in enumerate(doc["nodes"]):
        for child in node.get("children", []):
            if node_index in index_of and child in index_of:
                parent[joints[index_of[child]]] = joints[index_of[node_index]]
    children = {}
    for child, par in parent.items():
        children.setdefault(par, []).append(child)

    def direction(bone, i):
        """The bone's line, as a unit vector in its own frame."""
        target = (chain_child or {}).get(bone)
        kids = children.get(bone, [])
        if target is None and kids:
            target = max(kids, key=lambda k: math.dist(origin[k], origin[bone]))
        if target is not None:
            local = _apply(ibms[i], origin[target])
        elif bone in parent:  # a leaf: carry on from its parent
            back = _apply(ibms[i], origin[parent[bone]])
            local = (-back[0], -back[1], -back[2])
        else:
            return None
        length = math.sqrt(sum(v * v for v in local))
        return tuple(v / length for v in local) if length > 1e-6 else None

    lines = [direction(bone, i) for i, bone in enumerate(joints)]
    distances = {i: [] for i in range(len(joints))}
    for mesh_doc in doc["meshes"]:
        for primitive in mesh_doc["primitives"]:
            attributes = primitive["attributes"]
            positions = _accessor(doc, blob, attributes["POSITION"])
            sets = []
            for n in range(4):
                if f"JOINTS_{n}" in attributes and f"WEIGHTS_{n}" in attributes:
                    sets.append((_accessor(doc, blob, attributes[f"JOINTS_{n}"]),
                                 _accessor(doc, blob, attributes[f"WEIGHTS_{n}"])))
            for v, position in enumerate(positions):
                best, weight = None, 0.0
                for joint_items, weight_items in sets:
                    for j, w in zip(joint_items[v], weight_items[v]):
                        if w > weight:
                            best, weight = int(j), w
                if best is None or weight < DOMINANT:
                    continue
                local = _apply(ibms[best], position)
                line = lines[best]
                if line is None:
                    distances[best].append(math.sqrt(sum(c * c for c in local)))
                    continue
                along = sum(a * b for a, b in zip(local, line))
                off = [c - along * l for c, l in zip(local, line)]
                distances[best].append(math.sqrt(sum(c * c for c in off)))
    radii = {}
    for i, values in distances.items():
        if values:
            values.sort()
            radii[joints[i]] = values[min(len(values) - 1, int(PERCENTILE * len(values)))] * METERS_TO_CM
    return radii
