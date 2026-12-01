"""M1 (full control bake), archived 2026-12-01: the functions that were in
rig_builder/anim_layers.py. Each frame, Maya's control world states were
turned into Unreal control targets, the rig solved, and every control's value
keyed (a key on every control, every frame). Replaced by key copy
(rig_builder/anim_keys.py). Kept for reference; see README.md here.
"""

import unreal

from rig_builder import anim_import, anim_paths, pose_harness
from rig_builder.anim_layers import (CONSTANT_TOLERANCE, _AXES, _distance, _log, _warn,  # noqa: F401
                                     continuous_rotator, create_sequence, export_to_anim_sequence)

# Set -> solve passes per frame: repeated until every control is within the
# tolerance of its target (4 on Murakami V010).
MAX_SOLVE_PASSES = 12
SETTLE_TOLERANCE_CM = 0.01

# ---------------------------------------------------------------------------
# Control values per frame (the pose-check rule, frame by frame)
# ---------------------------------------------------------------------------

def _depth(hierarchy, key):
    depth = 0
    parent = hierarchy.get_first_parent(key)
    while parent is not None and str(parent.name) not in ("", "None"):
        depth += 1
        parent = hierarchy.get_first_parent(parent)
    return depth


def compute_control_values(rig_blueprint, document):
    """Per frame, every animator control's value in Unreal.

    Returns ``{"transforms": {control: [(location, rotator, scale), ...]},
    "floats": {channel element name: [value, ...]}, "missing": [...]}``.
    Rotators are (roll, pitch, yaw), already continuous over the clip.
    """
    instance = pose_harness.RigInstance(rig_blueprint)
    hierarchy = instance.hierarchy
    controls = document.get("controls") or {}
    rest = document.get("control_rest") or {}
    frames = document["time"]["frames"]

    instance.reset()
    for _ in range(3):
        instance.run()
    keys, missing = {}, []
    for name in controls:
        key = instance.key("CONTROL", name)
        if key is None:
            missing.append(name)
        else:
            keys[name] = key
    # Parents first: setting a control moves its children with it.
    order = sorted(keys, key=lambda n: _depth(hierarchy, keys[n]))
    ue_rest = {name: instance.global_transform(keys[name], True) for name in order}

    # Animation channels (custom attributes) of each control, by element.
    float_plan = []
    for name in order:
        for attribute, record in (controls[name].get("channels") or {}).items():
            if attribute.startswith(("translate", "rotate", "scale")):
                continue
            channel = instance.channel_key(keys[name], attribute)
            if channel is None:
                missing.append(f"{name}.{attribute}")
                continue
            float_plan.append((str(channel.name), channel, record.get("values") or []))

    transforms = {name: [] for name in order}
    floats = {element: [] for element, _, _ in float_plan}
    previous = {name: (0.0, 0.0, 0.0) for name in order}
    worst_passes, unsettled = 0, []
    for index in range(len(frames)):
        instance.reset()
        for _, channel, values in float_plan:
            instance.set_float(channel, values[index])
        targets = [(keys[name], pose_harness._posed_control(
            ue_rest[name], rest.get(name),
            {"t": controls[name]["samples"][index][0], "q": controls[name]["samples"][index][1]}))
            for name in order]
        # Set -> solve until every control stays on its target: a control in a
        # space the rig computes (follow / space nulls) only lands once the
        # controls that space follows have, so deep chains (eyelids under
        # the head under the neck spline) need ~4 passes.
        for passes in range(1, MAX_SOLVE_PASSES + 1):
            for key, target in targets:
                instance.set_global(key, target)
            instance.run()
            off = max(_distance(hierarchy.get_global_transform(key, False), target) for key, target in targets)
            if off <= SETTLE_TOLERANCE_CM:
                break
        worst_passes = max(worst_passes, passes)
        if off > SETTLE_TOLERANCE_CM:
            unsettled.append((frames[index], round(off, 4)))

        for name in order:
            value = hierarchy.get_control_value(keys[name], unreal.RigControlValueType.CURRENT)
            euler = unreal.RigHierarchy.get_euler_transform_from_control_value(value)
            rotation = euler.rotation
            rotator = continuous_rotator(rotation.roll, rotation.pitch, rotation.yaw, previous[name])
            previous[name] = rotator
            location, scale = euler.location, euler.scale
            transforms[name].append(((location.x, location.y, location.z), rotator, (scale.x, scale.y, scale.z)))
        for element, channel, _ in float_plan:
            value = hierarchy.get_control_value(channel, unreal.RigControlValueType.CURRENT)
            floats[element].append(unreal.RigHierarchy.get_float_from_control_value(value))
    instance.reset()
    _log(f"Controls placed on every frame in at most {worst_passes} solve pass(es).")
    if unsettled:
        _warn(f"{len(unsettled)} frame(s) where a control stayed off its Maya target after "
              f"{MAX_SOLVE_PASSES} passes (frame, cm): {unsettled[:5]}")
    return {"transforms": transforms, "floats": floats, "missing": missing,
            "solve_passes": worst_passes, "unsettled": unsettled}

def _is_constant(values):
    return max(values) - min(values) <= CONSTANT_TOLERANCE


def write_base_keys(section, values, frames):
    """Key the computed values into ``section``'s channels. Returns counts."""
    channels = {str(c.channel_name): c for c in section.get_all_channels()}
    frame_numbers = [unreal.FrameNumber(int(round(f))) for f in frames]
    linear = unreal.MovieSceneKeyInterpolation.LINEAR
    display = unreal.MovieSceneTimeUnit.DISPLAY_RATE
    stats = {"channels": 0, "animated": 0, "keys": 0, "not_found": []}

    def key(name, series):
        channel = channels.get(name)
        if channel is None:
            stats["not_found"].append(name)
            return
        for existing in list(channel.get_keys()):
            channel.remove_key(existing)
        stats["channels"] += 1
        if _is_constant(series):
            channel.add_key(frame_numbers[0], float(series[0]), 0.0, display, linear)
            stats["keys"] += 1
            return
        stats["animated"] += 1
        for frame, value in zip(frame_numbers, series):
            channel.add_key(frame, float(value), 0.0, display, linear)
        stats["keys"] += len(series)

    for control, samples in values["transforms"].items():
        for part, slot in (("Location", 0), ("Rotation", 1), ("Scale", 2)):
            for axis_index, axis in enumerate(_AXES):
                key(f"{control}.{part}.{axis}", [sample[slot][axis_index] for sample in samples])
    for element, series in values["floats"].items():
        key(element, series)
    return stats

def build_layered_clip(rig_blueprint, rig_class, mesh, skeleton, document, manifest=None,
                       report_path=None, add_layer=True, check=True, baked_anim=None):
    """Everything for one clip. Returns {"sequence", "stats", "report"}.
    ``baked_anim``: the clip's imported baked Anim Sequence (route A), used
    as the template of the check's Anim Sequence (same frame rate)."""
    clip = document.get("clip") or "clip"
    rig_name = document.get("rig_name") or "rig"
    frames = document["time"]["frames"]
    if any(abs(f - round(f)) > 1e-6 for f in frames):
        raise RuntimeError("Sub-frame samples are not supported yet (export the clip with step 1).")

    values = compute_control_values(rig_blueprint, document)
    if values["missing"]:
        _warn(f"{len(values['missing'])} control(s)/channel(s) of the clip are not in the rig: "
              f"{', '.join(values['missing'][:8])}")

    sequence, binding, track = create_sequence(anim_paths.sequence(rig_name, clip, "full_bake"), mesh, rig_class,
                                               document, actor_label=f"{rig_name}_Anim")
    sections = track.get_sections()
    if not sections:
        raise RuntimeError("The Control Rig track has no section.")
    base = sections[0]
    stats = write_base_keys(base, values, frames)
    _log(f"Clip '{clip}': base layer keyed on {stats['channels']} channel(s), {stats['animated']} animated, "
         f"{stats['keys']} key(s), {len(frames)} frame(s).")
    if stats["not_found"]:
        _warn(f"{len(stats['not_found'])} channel(s) not on the track: {stats['not_found'][:8]}")

    # The animator layer needs the sequence open in Sequencer: the caller
    # queues it (add_layers_later) so it happens on later editor frames.
    layer_job = (sequence, list(values["transforms"])) if add_layer else None
    unreal.EditorAssetLibrary.save_loaded_asset(sequence, False)

    report = None
    if check:
        temp = f"{anim_paths.temp_folder(rig_name)}/A_{rig_name}_{clip}_FullBake_Check"
        anim = export_to_anim_sequence(sequence, binding, skeleton, mesh, temp, template=baked_anim)
        report = anim_import.check_anim_sequence(anim, document, manifest, report_path,
                                                 label=f"{clip} on the Control Rig (base layer)")
        unreal.EditorAssetLibrary.delete_directory(anim_paths.temp_folder(rig_name))
    return {"sequence": sequence, "stats": stats, "report": report, "layer_job": layer_job}
