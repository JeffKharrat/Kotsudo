"""Retake method M2: an FK layer on the baked clip (docs/animation-export.md,
section 17).

The lightest of the three retake methods. It needs only the baked clip (no
sidecar, no spot method, no Kotsudo rig):

* ``CR_<rig>_FK``: a Control Rig with one FK control per bone, generated from
  the skeleton (``ensure_fk_rig``). Each control sits on its bone and drives
  it (Get control -> Set bone, global space), like the builder's FK module.
* ``LS_<rig>_<clip>_FK``: a Level Sequence whose Control Rig track holds the
  baked clip on those controls (base layer, a key per frame) and an additive
  "Animator" layer on top, as in the layered workflow (M1).

The keys need no solving: a control is its bone, so its value on a frame is
the bone's pose from the bake, read through a rig instance (set the control
where the bone is, read the value back).

FK only: "rotate the forearm 10 degrees more" needs nothing else; an IK-style
edit (plant a hand) has to be made by rotating each bone of the chain.

Why not Unreal's stock pieces: an animation track playing the clip under
Unreal's FK Control Rig plays in the editor but bakes frozen on frame 0 from
Python in 5.6 (SequencerTools.export_anim_sequence), and so does the native
FK Control Rig loaded with the clip; a blueprint Control Rig track bakes
correctly (2026-11-24). The final export and the checks need that bake.
"""

import math

import unreal

from . import anim_import, anim_layers, anim_paths, graph_utils, mesh_thickness, pose_harness

CONTROL_SUFFIX = "_FKC"
FK_COLOR = (0.2, 0.75, 1.0)
RING_SHAPE = "Circle_Thin"
RING_MARGIN = 1.15        # ring radius against the mesh around the bone
RING_MIN = 0.005          # smallest ring radius, share of the skeleton's height
LEAF_SHARE = 0.25         # a bone skinning nothing: share of its parent's ring
RING_FIT_TAG = "KotsudoRingFit"
RING_FIT_VERSION = "3"    # bump to refit existing FK rigs (hand edits are kept until then)


def _log(message):
    unreal.log(f"[FKLayer] {message}")


def _warn(message):
    unreal.log_warning(f"[FKLayer] {message}")


def control_name(bone):
    return f"{graph_utils.sanitize_name(bone)}{CONTROL_SUFFIX}"


# ---------------------------------------------------------------------------
# The FK rig
# ---------------------------------------------------------------------------

def _rig_class(blueprint):
    path = blueprint.get_path_name().split(".")[0]
    return unreal.load_class(None, f"{path}.{path.split('/')[-1]}_C")


def _compile(blueprint):
    if hasattr(blueprint, "recompile_vm"):
        blueprint.recompile_vm()
    unreal.BlueprintEditorLibrary.compile_blueprint(blueprint)
    if hasattr(unreal.ControlRigBlueprintLibrary, "request_control_rig_init"):
        unreal.ControlRigBlueprintLibrary.request_control_rig_init(blueprint)


def ensure_fk_rig(mesh, rig_name, rebuild=False):
    """``CR_<rig>_FK`` for ``mesh``: made if missing, its controls and graph
    (re)built if incomplete or ``rebuild`` (in place, so sequences using it
    keep working). Returns (blueprint, {bone: control})."""
    path = anim_paths.fk_rig(rig_name)
    library = unreal.EditorAssetLibrary
    blueprint = library.load_asset(path) if library.does_asset_exist(path) else None
    if blueprint is None:
        made = unreal.ControlRigBlueprintFactory.create_control_rig_from_skeletal_mesh_or_skeleton(mesh, False)
        if made is None:
            raise RuntimeError(f"Could not make a Control Rig from {mesh.get_name()}.")
        made_path = made.get_path_name().split(".")[0]
        library.make_directory(anim_paths.split(path)[0])
        if made_path != path and not library.rename_asset(made_path, path):
            raise RuntimeError(f"Could not move the new FK rig {made_path} to {path}.")
        blueprint = library.load_asset(path)
    bones = [str(k.name) for k in blueprint.hierarchy.get_bones()]
    controls = {bone: control_name(bone) for bone in bones}
    complete = bones and all(
        blueprint.hierarchy.contains(graph_utils.make_key(unreal.RigElementType.CONTROL, c))
        for c in controls.values())
    if complete and not rebuild:
        if library.get_metadata_tag(blueprint, RING_FIT_TAG) != RING_FIT_VERSION:
            fit_rings(blueprint, controls, mesh)
            _compile(blueprint)
            library.set_metadata_tag(blueprint, RING_FIT_TAG, RING_FIT_VERSION)
            library.save_loaded_asset(blueprint, False)
            _log(f"Fitted the rings of {path} to the mesh, facing down their bones.")
        return blueprint, controls
    controls = _populate(blueprint, path, mesh)
    library.set_metadata_tag(blueprint, RING_FIT_TAG, RING_FIT_VERSION)
    library.save_loaded_asset(blueprint, False)
    return blueprint, controls


# The ring shape (Circle_Thin) lies in its XY plane, so it faces its Z axis.
_RING_TURN = {"X": unreal.Rotator(roll=0.0, pitch=90.0, yaw=0.0),   # Z onto X
              "Y": unreal.Rotator(roll=90.0, pitch=0.0, yaw=0.0),   # Z onto Y
              "Z": unreal.Rotator(roll=0.0, pitch=0.0, yaw=0.0)}


def _bone_children(hierarchy, key):
    return [c for c in hierarchy.get_children(key) if c.type == unreal.RigElementType.BONE]


def _aim_axis(hierarchy, key, child):
    """The bone's local axis (X, Y or Z) that points most at ``child``."""
    local = hierarchy.get_global_transform(key, True).inverse_transform_location(
        hierarchy.get_global_transform(child, True).translation)
    sizes = {"X": abs(local.x), "Y": abs(local.y), "Z": abs(local.z)}
    return max(sizes, key=sizes.get) if max(sizes.values()) > 1e-3 else None


def chain_axes(hierarchy, bone_keys=None):
    """{bone: local axis its chain flows along}. A bone with one child aims
    at it (Maya joints aim one axis down the chain: -Y on V010, X on its toes);
    a bone with none or several takes its parent's axis, else the skeleton's
    most common one."""
    bone_keys = list(bone_keys or hierarchy.get_bones())
    axes = {}
    for key in bone_keys:
        children = _bone_children(hierarchy, key)
        if len(children) == 1:
            axis = _aim_axis(hierarchy, key, children[0])
            if axis:
                axes[str(key.name)] = axis
    counts = {a: list(axes.values()).count(a) for a in "XYZ"}
    common = max(counts, key=counts.get) if axes else "X"
    for key in bone_keys:  # parents first
        bone = str(key.name)
        if bone not in axes:
            parent = hierarchy.get_first_parent(key)
            axes[bone] = axes.get(str(parent.name), common) if parent is not None else common
    return axes


def ring_rotations(hierarchy, bone_keys=None):
    """{bone: shape rotation turning its ring to face down the chain}."""
    return {bone: _RING_TURN[axis].quaternion() for bone, axis in chain_axes(hierarchy, bone_keys).items()}


def _ring_unit_cm(blueprint):
    """Radius in cm of the ring shape at shape scale 1: the shape library's
    own transform times its mesh (Unreal draws mesh * library * control)."""
    for library in blueprint.get_editor_property("shape_libraries") or []:
        library = library.load_synchronous() if hasattr(library, "load_synchronous") else library
        for shape in library.get_editor_property("shapes") if library else []:
            if str(shape.shape_name) == RING_SHAPE:
                mesh = shape.static_mesh
                mesh = mesh.load_synchronous() if hasattr(mesh, "load_synchronous") else mesh
                if mesh is not None:
                    return mesh.get_bounds().box_extent.x * shape.transform.scale3d.x
    return 5.0


def ring_radii(hierarchy, bone_keys, mesh):
    """{bone: ring radius in cm}: just outside the mesh around the bone
    (mesh_thickness). A bone that skins nothing takes the largest of its
    children's rings (it carries them: arm bones over their ribbons), else
    a quarter of its parent's, and at most half its distance to that
    parent (eyelids, cheeks on a big head)."""
    position = {str(k.name): graph_utils.get_bone_global_position(hierarchy, str(k.name)) for k in bone_keys}
    heights = [p.z for p in position.values()] or [0.0]
    floor = max(1.0, RING_MIN * (max(heights) - min(heights)))
    try:
        skin = mesh_thickness.bone_radii(mesh) if mesh is not None else {}
    except Exception as exc:
        _warn(f"Could not measure the mesh ({exc}); rings sized from the bones.")
        skin = {}
    radii = {bone: max(floor, r * RING_MARGIN) for bone, r in skin.items() if bone in position}
    for key in reversed(bone_keys):  # children first
        bone = str(key.name)
        if bone not in radii:
            kids = [str(c.name) for c in _bone_children(hierarchy, key) if str(c.name) in radii]
            if kids:
                radii[bone] = max(radii[k] for k in kids)
    for key in bone_keys:  # parents first
        bone = str(key.name)
        if bone not in radii:
            parent = hierarchy.get_first_parent(key)
            name = str(parent.name) if parent is not None else None
            if name in radii:
                radii[bone] = max(floor, min(LEAF_SHARE * radii[name],
                                             0.5 * (position[bone] - position[name]).length()))
            else:
                kids = [(position[str(c.name)] - position[bone]).length() for c in _bone_children(hierarchy, key)]
                radii[bone] = max(floor, max(kids, default=0.0) / 6.0)
    return radii


def _ring_shapes(blueprint, bone_keys, mesh):
    """{bone: shape transform} turning and sizing each ring."""
    hierarchy = blueprint.hierarchy
    turns = ring_rotations(hierarchy, bone_keys)
    radii = ring_radii(hierarchy, bone_keys, mesh)
    unit = _ring_unit_cm(blueprint) or 5.0
    shapes = {}
    for key in bone_keys:
        bone = str(key.name)
        scale = radii[bone] / unit
        shape = unreal.Transform()
        shape.rotation = turns[bone]
        shape.scale3d = unreal.Vector(scale, scale, scale)
        shapes[bone] = shape
    return shapes


def fit_rings(blueprint, controls, mesh):
    """Turn and size every ring of an existing FK rig (rigs made before
    2026-11-30 had them flat and sized from bone lengths)."""
    hierarchy = blueprint.hierarchy
    bone_keys = list(hierarchy.get_bones())
    shapes = _ring_shapes(blueprint, bone_keys, mesh)
    for bone, control in controls.items():
        if bone not in shapes:
            continue
        key = graph_utils.make_key(unreal.RigElementType.CONTROL, control)
        for initial in (True, False):
            hierarchy.set_control_shape_transform(key, shapes[bone], initial)
    return shapes


def _populate(blueprint, path, mesh=None):
    """One FK control per bone, and the graph driving each bone from it."""
    hierarchy = blueprint.hierarchy
    hierarchy_controller = blueprint.get_hierarchy_controller()
    # A rig made from a mesh by script has an empty graph and no controller yet.
    controller = (unreal.ControlRigBlueprintLibrary.get_controller(blueprint)
                  or blueprint.get_or_create_controller())
    model = controller.get_graph()
    forwards = graph_utils.find_forwards_solve_node_name(model)
    if not forwards:
        graph_utils.create_unit_node(controller, model, "BeginExecution", unreal.RigUnit_BeginExecution,
                                     unreal.Vector2D(0, 0))
        forwards = graph_utils.find_forwards_solve_node_name(model)
    if not forwards:
        raise RuntimeError("Could not add a Forwards Solve event to the FK rig.")

    bone_keys = list(hierarchy.get_bones())
    shapes = _ring_shapes(blueprint, bone_keys, mesh or blueprint.get_preview_mesh())
    world = graph_utils.invalid_key()
    color = unreal.LinearColor(FK_COLOR[0], FK_COLOR[1], FK_COLOR[2], 1.0)
    controls = {}
    # Parents first (the bone list is in hierarchy order).
    for key in bone_keys:
        bone = str(key.name)
        parent = hierarchy.get_first_parent(key)
        parent_bone = str(parent.name) if parent is not None and str(parent.name) not in ("", "None") else None
        parent_key = (graph_utils.make_key(unreal.RigElementType.CONTROL, controls[parent_bone])
                      if parent_bone in controls else world)
        name = control_name(bone)
        scale = shapes[bone].scale3d.x
        graph_utils.create_control(
            hierarchy, hierarchy_controller, parent_key, name, None, color, (scale,) * 3,
            shape_name=RING_SHAPE, shape_rotation=shapes[bone].rotation,
            global_transform=graph_utils.get_bone_global_transform(hierarchy, bone), display_name=bone)
        controls[bone] = name

    previous = forwards
    for index, key in enumerate(bone_keys):
        bone = str(key.name)
        safe = graph_utils.sanitize_name(bone)
        get_node, set_node = f"FK_{safe}_Get", f"FK_{safe}_Set"
        graph_utils.create_transform_getter(controller, model, get_node,
                                            unreal.Vector2D(400, 200 + index * 220), controls[bone])
        graph_utils.create_unit_node(controller, model, set_node, unreal.RigUnit_SetTransform,
                                     unreal.Vector2D(900, 200 + index * 220))
        graph_utils.set_key_pin(controller, model, set_node, ["Item"], "Bone", bone)
        graph_utils.set_any_pin(controller, model, set_node, ["Space"], "GlobalSpace")
        graph_utils.set_any_pin(controller, model, set_node, ["bInitial", "Initial"], "False")
        graph_utils.set_any_pin(controller, model, set_node, ["Weight"], "1.0")
        graph_utils.set_any_pin(controller, model, set_node, ["bPropagateToChildren"], "True")
        graph_utils.connect_pins(controller, model, f"{get_node}.Transform", f"{set_node}.Value")
        graph_utils.connect_exec(controller, model, previous, set_node)
        previous = set_node

    _compile(blueprint)
    unreal.EditorAssetLibrary.save_loaded_asset(blueprint, False)
    _log(f"Made {path}: {len(controls)} FK control(s), one per bone.")
    return controls


# ---------------------------------------------------------------------------
# Keys from the bake
# ---------------------------------------------------------------------------

def _component_poses(anim, bones, count):
    """{bone: [unreal.Transform per frame]} in component space."""
    options = unreal.AnimPoseEvaluationOptions()
    space = unreal.AnimPoseSpaces.WORLD
    poses = {bone: [] for bone in bones}
    for index in range(count):
        pose = unreal.AnimPoseExtensions.get_anim_pose_at_frame(anim, index, options)
        for bone in bones:
            poses[bone].append(unreal.AnimPoseExtensions.get_bone_pose(pose, bone, space))
    return poses


def compute_fk_values(blueprint, controls, baked):
    """Per frame, every FK control's value that puts its bone where the bake
    has it. Same shape as anim_layers.compute_control_values."""
    count = unreal.AnimationLibrary.get_num_keys(baked)
    instance = pose_harness.RigInstance(blueprint)
    hierarchy = instance.hierarchy
    order = [bone for bone in controls if instance.key("CONTROL", controls[bone]) is not None]
    keys = {bone: instance.key("CONTROL", controls[bone]) for bone in order}
    poses = _component_poses(baked, order, count)
    transforms = {controls[bone]: [] for bone in order}
    previous = {bone: (0.0, 0.0, 0.0) for bone in order}
    for index in range(count):
        instance.reset()
        for bone in order:  # parents first
            instance.set_global(keys[bone], poses[bone][index])
        for bone in order:
            value = hierarchy.get_control_value(keys[bone], unreal.RigControlValueType.CURRENT)
            euler = unreal.RigHierarchy.get_euler_transform_from_control_value(value)
            rotation = euler.rotation
            rotator = anim_layers.continuous_rotator(rotation.roll, rotation.pitch, rotation.yaw, previous[bone])
            previous[bone] = rotator
            location, scale = euler.location, euler.scale
            transforms[controls[bone]].append(
                ((location.x, location.y, location.z), rotator, (scale.x, scale.y, scale.z)))
    instance.reset()
    return {"transforms": transforms, "floats": {}, "missing": [b for b in controls if b not in keys],
            "frames": count}


# ---------------------------------------------------------------------------
# Check against the bake (no sidecar needed)
# ---------------------------------------------------------------------------

def compare_with_bake(anim, baked, frames=None):
    """Worst distance between two Anim Sequences of the same skeleton, per
    bone over the frames, in component space. Returns a small report."""
    count = min(unreal.AnimationLibrary.get_num_keys(baked), unreal.AnimationLibrary.get_num_keys(anim))
    frames = list(range(count)) if frames is None else [f for f in frames if f < count]
    pose0 = unreal.AnimPoseExtensions.get_anim_pose_at_frame(baked, 0, unreal.AnimPoseEvaluationOptions())
    bones = [str(b) for b in unreal.AnimPoseExtensions.get_bone_names(pose0)]
    a = _component_poses(anim, bones, count)
    b = _component_poses(baked, bones, count)
    worst = {}
    for bone in bones:
        wp = wr = 0.0
        wf = None
        for index in frames:
            ta, tb = a[bone][index], b[bone][index]
            p = math.dist((ta.translation.x, ta.translation.y, ta.translation.z),
                          (tb.translation.x, tb.translation.y, tb.translation.z))
            qa, qb = ta.rotation, tb.rotation
            r = anim_import._q_angle((qa.x, qa.y, qa.z, qa.w), (qb.x, qb.y, qb.z, qb.w))
            if p > wp:
                wp, wf = p, index
            wr = max(wr, r)
        worst[bone] = (wp, wr, wf)
    wp = max((v[0] for v in worst.values()), default=0.0)
    wr = max((v[1] for v in worst.values()), default=0.0)
    top = sorted(worst.items(), key=lambda item: -item[1][0])[:5]
    return {"position_cm": round(wp, 5), "rotation_deg": round(wr, 5),
            "worst_bones": [(n, round(p, 5), round(r, 5), f) for n, (p, r, f) in top],
            "bones": len(bones), "frames": len(frames)}


# ---------------------------------------------------------------------------
# One clip
# ---------------------------------------------------------------------------

def build_fk_clip(baked, mesh, skeleton, rig_name, clip, start=0, add_layer=True, check=True,
                  rebuild_rig=False):
    """Everything for one clip. Returns {"sequence", "stats", "check", "layer_job"}."""
    blueprint, controls = ensure_fk_rig(mesh, rig_name, rebuild=rebuild_rig)
    values = compute_fk_values(blueprint, controls, baked)
    count = values["frames"]
    length = unreal.AnimationLibrary.get_sequence_length(baked)
    fps = round((count - 1) / length, 3) if length > 0 else 30.0
    frames = [start + i for i in range(count)]
    sequence, binding = anim_layers.make_sequence(anim_paths.sequence(rig_name, clip, "fk_layer"), mesh, fps,
                                                  frames[0], frames[-1], actor_label=f"{rig_name}_Anim")
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    track = unreal.ControlRigSequencerLibrary.find_or_create_control_rig_track(
        world, sequence, _rig_class(blueprint), binding, False)
    if track is None or not track.get_sections():
        raise RuntimeError("Could not add the FK Control Rig track.")
    stats = anim_layers.write_base_keys(track.get_sections()[0], values, frames)
    _log(f"Clip '{clip}': FK base layer keyed on {stats['channels']} channel(s), {stats['animated']} animated, "
         f"{stats['keys']} key(s), {count} frame(s).")
    if stats["not_found"]:
        _warn(f"{len(stats['not_found'])} channel(s) not on the track: {stats['not_found'][:8]}")
    unreal.EditorAssetLibrary.save_loaded_asset(sequence, False)

    report = None
    if check:
        played = anim_layers.export_to_anim_sequence(
            sequence, binding, skeleton, mesh, f"{anim_paths.temp_folder(rig_name)}/A_{rig_name}_{clip}_FK_Check",
            template=baked)
        report = compare_with_bake(played, baked)
        _log(f"Clip '{clip}': FK base layer vs the bake: {report['position_cm']} cm / "
             f"{report['rotation_deg']} deg (worst {report['worst_bones'][:2]}).")
        unreal.EditorAssetLibrary.delete_directory(anim_paths.temp_folder(rig_name))
    layer_job = (sequence, list(values["transforms"])) if add_layer else None
    return {"sequence": sequence, "stats": stats, "check": report, "layer_job": layer_job}
