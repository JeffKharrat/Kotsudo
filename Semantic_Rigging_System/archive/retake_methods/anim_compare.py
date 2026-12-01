"""R3: the three retake methods side by side (docs/animation-export.md, section 17).

The same scripted edits go into the Animator layer of each method's retake
sequence (M1 full control bake, M2 FK layer, M3 retake window), each one is
baked to a final clip with the exact export, measured against the bake, and
the keys are taken out again: the sequences are left as they were.

The edits span the M3 window of the clip (so the three methods are asked the
same thing): held on the window's frames, ramped in and out over the ease
frames. M1 and M2 get a linear ramp in their keys; M3 gets it from its
section's ease, so its keys are only the held value.

Numbers per clip, method and edit:

* ``lands``: the edited bone's change on the held frames (mean, and the
  share of what was asked: 10 deg, 45 deg, 10 cm);
* ``leak_cm``: the largest move of a bone the edit should not touch (outside
  the edited limb), any frame;
* ``spill_cm``: the largest move of any bone outside the edit's frames;
* ``steepest_step``: the edited bone's largest change from one frame to the
  next (how abrupt the blend is);
* E4, the empty layer: ``untouched_cm``, the final clip against the bake,
  and ``playback_cm``, what Sequencer shows against the bake (the base
  layer's own error: the Kotsudo rig's in M1, inside the window in M3).
"""

import math
import time

import unreal

from . import anim_fk_layer, anim_import, anim_layers, anim_paths, anim_window

# Edits: what is keyed in each method, which bone is measured, and which
# limb it may move (the subtree of ``limb``). None = the method can't do it.
DEFAULT_EDITS = {
    "E1": {"label": "head +10 deg", "kind": "rotate", "amount": 10.0, "bone": "Head", "limb": "Head",
           "full_bake": ("C_HeadFK_CTL", "Rotation.X"), "window": ("C_HeadFK_CTL", "Rotation.X"),
           "fk_layer": ("Head_FKC", "Rotation.X")},
    "E2": {"label": "left arm swung 45 deg (FK)", "kind": "rotate", "amount": 45.0, "bone": "L_ArmLeaf1",
           "limb": "L_ArmLeaf1",
           "full_bake": ("L_ArmLeaf1FK_CTL", "Rotation.Z"), "window": ("L_ArmLeaf1FK_CTL", "Rotation.Z"),
           "fk_layer": ("L_ArmLeaf1_FKC", "Rotation.Z")},
    "E3": {"label": "left hand moved 10 cm (IK)", "kind": "move", "amount": 10.0, "bone": "L_ArmLeaf3",
           "limb": "L_ArmLeaf1",
           "full_bake": ("L_ArmLeaf1IK_CTL", "Location.X"), "window": ("L_ArmLeaf1IK_CTL", "Location.X"),
           "fk_layer": None},
    "E4": {"label": "empty layer", "kind": "none"},
}

WHY_NOT = {
    ("E3", "fk_layer"): "an FK-only layer has no IK: moving the hand means counter-rotating the shoulder "
                        "and elbow by hand",
}


def _log(message):
    unreal.log(f"[RetakeCompare] {message}")


def _warn(message):
    unreal.log_warning(f"[RetakeCompare] {message}")


# ---------------------------------------------------------------------------
# The sequences' pieces
# ---------------------------------------------------------------------------

def _tracks(sequence, method, rig_name):
    """(track holding the Animator layer, base section, layer sections)."""
    if method == "window":
        track = anim_window.rig_tracks(sequence, rig_name)[1]
    else:
        proxies = unreal.ControlRigSequencerLibrary.get_control_rigs(sequence) or []
        track = proxies[0].track if proxies else None
    if track is None:
        return None, None, []
    sections = list(track.get_sections())
    return track, (sections[0] if sections else None), sections[1:]


def _channel(section, control, channel):
    wanted = f"{control}.{channel}"
    for c in section.get_all_channels():
        name = str(c.channel_name)
        if name == wanted or name.startswith(wanted):
            return c
    return None


def _key_count(sections):
    count = 0
    for section in sections:
        for c in section.get_all_channels():
            try:
                count += c.get_num_keys()
            except Exception:
                pass
    return count


def window_of(sequence, rig_name):
    """(first held frame, last held frame, ease in, ease out) of an M3
    sequence, read from its Kotsudo section."""
    _track, base, _layers = _tracks(sequence, "window", rig_name)
    if base is None:
        return None
    tick = sequence.get_tick_resolution()
    rate = sequence.get_display_rate()
    ticks_per_frame = (tick.numerator / tick.denominator) / (rate.numerator / rate.denominator)
    text = base.get_editor_property("easing").export_text()

    def field(name):
        for part in text.strip("()").split(","):
            if part.startswith(name + "="):
                return part.split("=", 1)[1]
        return None

    ease_in = int(round(int(field("ManualEaseInDuration") or 0) / ticks_per_frame)) \
        if field("bManualEaseIn") == "True" else 0
    ease_out = int(round(int(field("ManualEaseOutDuration") or 0) / ticks_per_frame)) \
        if field("bManualEaseOut") == "True" else 0
    first, end = base.get_start_frame(), base.get_end_frame()  # end exclusive
    return first + ease_in, end - 1 - ease_out, ease_in, ease_out


# ---------------------------------------------------------------------------
# Measuring
# ---------------------------------------------------------------------------

def _poses(anim, bones, count, space):
    options = unreal.AnimPoseEvaluationOptions()
    out = {bone: [] for bone in bones}
    for index in range(count):
        pose = unreal.AnimPoseExtensions.get_anim_pose_at_frame(anim, index, options)
        for bone in bones:
            t = unreal.AnimPoseExtensions.get_bone_pose(pose, bone, space)
            out[bone].append(((t.translation.x, t.translation.y, t.translation.z),
                              (t.rotation.x, t.rotation.y, t.rotation.z, t.rotation.w)))
    return out


def _subtree(parents, root):
    out = {root}
    changed = True
    while changed:
        changed = False
        for bone, parent in parents.items():
            if parent in out and bone not in out:
                out.add(bone)
                changed = True
    return out


class Reference:
    """The bake's poses, measured once per clip."""

    def __init__(self, baked, parents):
        self.baked = baked
        self.count = unreal.AnimationLibrary.get_num_keys(baked)
        pose0 = unreal.AnimPoseExtensions.get_anim_pose_at_frame(baked, 0, unreal.AnimPoseEvaluationOptions())
        self.bones = [str(b) for b in unreal.AnimPoseExtensions.get_bone_names(pose0)]
        self.parents = parents
        self.world = _poses(baked, self.bones, self.count, unreal.AnimPoseSpaces.WORLD)
        self.local = _poses(baked, self.bones, self.count, unreal.AnimPoseSpaces.LOCAL)


def measure(final, ref, edit, held, span):
    """The numbers of one edit's final clip. ``held``: (first, last) frame
    index of the held edit; ``span``: the same with the ramps."""
    world = _poses(final, ref.bones, ref.count, unreal.AnimPoseSpaces.WORLD)
    moved = {bone: [math.dist(world[bone][i][0], ref.world[bone][i][0]) for i in range(ref.count)]
             for bone in ref.bones}
    if edit["kind"] == "none":
        worst = max(((max(v), b) for b, v in moved.items()), default=(0.0, None))
        return {"untouched_cm": round(worst[0], 4), "worst_bone": worst[1]}

    bone = edit["bone"]
    if edit["kind"] == "rotate":
        local = _poses(final, [bone], ref.count, unreal.AnimPoseSpaces.LOCAL)[bone]
        change = [anim_import._q_angle(local[i][1], ref.local[bone][i][1]) for i in range(ref.count)]
        unit = "deg"
    else:
        change = moved[bone]
        unit = "cm"
    held_values = change[held[0]:held[1] + 1]
    mean = sum(held_values) / max(len(held_values), 1)
    limb = _subtree(ref.parents, edit["limb"])
    leak = max(((max(v), b) for b, v in moved.items() if b not in limb), default=(0.0, None))
    outside = [i for i in range(ref.count) if i < span[0] or i > span[1]]
    spill = max(((max(v[i] for i in outside), b) for b, v in moved.items()), default=(0.0, None)) \
        if outside else (0.0, None)
    steps = [abs(change[i + 1] - change[i]) for i in range(ref.count - 1)]
    note = None
    if abs(mean) < 0.01 * edit["amount"]:
        note = ("no effect in this clip: the control is switched off here (its limb is in the other "
                "IK/FK mode); the Kotsudo rig follows the clip's switches")
    return {
        "note": note,
        "lands": round(mean, 3), "unit": unit, "asked": edit["amount"],
        "lands_pct": round(100.0 * mean / edit["amount"], 1),
        "held_min": round(min(held_values), 3) if held_values else None,
        "leak_cm": round(leak[0], 4), "leak_bone": leak[1],
        "spill_cm": round(spill[0], 4), "spill_bone": spill[1],
        "steepest_step": round(max(steps, default=0.0), 3),
    }


# ---------------------------------------------------------------------------
# One edit through one method
# ---------------------------------------------------------------------------

def _key_edit(layer, spec, amount, frames, held, ease, ramp):
    """Key the edit into ``layer``; returns [(channel, key)] to take out after."""
    channel = _channel(layer, *spec)
    if channel is None:
        return None
    first, last = held
    points = [(frames[first], amount), (frames[last], amount)]
    if ramp:
        if ease[0]:
            points.insert(0, (frames[first] - ease[0], 0.0))
        if ease[1]:
            points.append((frames[last] + ease[1], 0.0))
    added = []
    for frame, value in points:
        key = channel.add_key(unreal.FrameNumber(int(frame)), value, 0.0,
                              unreal.MovieSceneTimeUnit.DISPLAY_RATE, unreal.MovieSceneKeyInterpolation.LINEAR)
        added.append((channel, key))
    return added


def run_method(rig_name, clip, method, ref, edits, held, ease, skeleton, mesh):
    """Every edit through one method's sequence. ``held``: (first, last)
    frame index of the held edit. Returns {edit id: result}."""
    path = anim_paths.sequence(rig_name, clip, method)
    if not unreal.EditorAssetLibrary.does_asset_exist(path):
        return {"missing": f"no {anim_paths.split(path)[1]} (make it with Kotsudo > Animation > 2)"}
    sequence = unreal.EditorAssetLibrary.load_asset(path)
    binding = sequence.get_bindings()[0]
    _track, base, layers = _tracks(sequence, method, rig_name)
    if base is None or not layers:
        return {"missing": f"{sequence.get_name()} has no Animator layer (rebuild it from the menu)"}
    if _key_count(layers):
        return {"missing": f"{sequence.get_name()}'s Animator layer has keys: the comparison needs it empty"}
    layer = layers[-1]
    start = sequence.get_playback_start()
    frames = [start + i for i in range(ref.count)]
    out = {"cost": {"base_keys": _key_count([base]),
                    "needs": "baked clip" if method == "fk_layer" else "baked clip + .anim.json + Kotsudo rig"}}
    final_path = f"{anim_paths.temp_folder(rig_name)}/A_{rig_name}_{clip}_{anim_paths.METHODS[method][0]}_Compare"
    span = (max(0, held[0] - ease[0]), min(ref.count - 1, held[1] + ease[1]))
    for edit_id, edit in edits.items():
        if edit["kind"] == "none":
            added = []
        else:
            spec = edit.get(method)
            if spec is None:
                out[edit_id] = {"reach": False, "why": WHY_NOT.get((edit_id, method), "not possible")}
                continue
            added = _key_edit(layer, spec, edit["amount"], frames, held, ease, ramp=(method != "window"))
            if added is None:
                out[edit_id] = {"reach": False, "why": f"no channel {spec[0]}.{spec[1]} in the layer"}
                continue
        try:
            started = time.time()
            final, summary = anim_layers.export_exact(sequence, binding, ref.baked, skeleton, mesh, final_path,
                                                      edit_sections=layers)
            result = measure(final, ref, edit, held, span)
            result.update(reach=True, keys=len(added), export_s=round(time.time() - started, 1),
                          bones_rewritten=len(summary["bones_changed"]))
            if edit["kind"] == "none":
                played = anim_layers.export_to_anim_sequence(sequence, binding, skeleton, mesh,
                                                             f"{final_path}_Played", template=ref.baked)
                result["playback_cm"] = anim_fk_layer.compare_with_bake(played, ref.baked)["position_cm"]
                if method == "window":
                    inside = list(range(held[0], held[1] + 1))
                    result["playback_inside_cm"] = anim_fk_layer.compare_with_bake(
                        played, ref.baked, inside)["position_cm"]
            out[edit_id] = result
        finally:
            for channel, key in added:
                try:
                    channel.remove_key(key)
                except Exception as exc:
                    _warn(f"Could not take a test key out of {sequence.get_name()}: {exc}")
            unreal.EditorAssetLibrary.delete_directory(anim_paths.temp_folder(rig_name))
    unreal.EditorAssetLibrary.save_loaded_asset(sequence, False)
    return out


def parents_from_fk_rig(rig_name):
    """{bone: parent} from the generated FK rig's hierarchy."""
    blueprint = unreal.EditorAssetLibrary.load_asset(anim_paths.fk_rig(rig_name))
    if blueprint is None:
        raise RuntimeError(f"No {anim_paths.fk_rig(rig_name)}: run M2 once (Kotsudo > Animation > 2 > M2).")
    hierarchy = blueprint.hierarchy
    parents = {}
    for key in hierarchy.get_bones():
        parent = hierarchy.get_first_parent(key)
        name = str(parent.name) if parent is not None else "None"
        parents[str(key.name)] = None if name == "None" else name
    return parents


def compare_clip(rig_name, clip, skeleton, mesh, edits=None, methods=None):
    """Every edit through every method for one clip. The edit frames are the
    clip's M3 window. Returns the clip's report."""
    edits = edits or DEFAULT_EDITS
    methods = methods or list(anim_paths.METHODS)
    baked = unreal.EditorAssetLibrary.load_asset(anim_paths.baked(rig_name, clip))
    if baked is None:
        raise RuntimeError(f"{clip}: not imported (Kotsudo > Animation > 1).")
    window_path = anim_paths.sequence(rig_name, clip, "window")
    if not unreal.EditorAssetLibrary.does_asset_exist(window_path):
        raise RuntimeError(f"{clip}: no M3 sequence, which gives the edit frames (Kotsudo > Animation > 2 > M3).")
    window_sequence = unreal.EditorAssetLibrary.load_asset(window_path)
    first, last, ease_in, ease_out = window_of(window_sequence, rig_name)
    start = window_sequence.get_playback_start()
    count = unreal.AnimationLibrary.get_num_keys(baked)
    held = (first - start, last - start)
    ref = Reference(baked, parents_from_fk_rig(rig_name))
    report = {"clip": clip, "frames": count, "edit_frames": [first, last], "ease": [ease_in, ease_out],
              "edits": {k: v["label"] for k, v in edits.items()}, "methods": {}}
    for method in methods:
        started = time.time()
        report["methods"][method] = run_method(rig_name, clip, method, ref, edits, held, (ease_in, ease_out),
                                               skeleton, mesh)
        _log(f"{clip} / {anim_paths.METHODS[method][1]}: done in {time.time() - started:.1f} s.")
    return report


# ---------------------------------------------------------------------------
# The summary
# ---------------------------------------------------------------------------

def summary_lines(report):
    """A plain-text table of one clip's report, for the log."""
    lines = [f"{report['clip']} (edit on frames {report['edit_frames'][0]}-{report['edit_frames'][1]}, "
             f"ease {report['ease'][0]}/{report['ease'][1]}):"]
    for method, results in report["methods"].items():
        label = anim_paths.METHODS[method][1]
        if "missing" in results:
            lines.append(f"  {label}: skipped, {results['missing']}")
            continue
        parts = []
        for edit_id in report["edits"]:
            r = results.get(edit_id) or {}
            if not r.get("reach"):
                parts.append(f"{edit_id} -")
            elif "untouched_cm" in r:
                parts.append(f"{edit_id} final {r['untouched_cm']} cm, playback {r.get('playback_cm')} cm")
            elif r.get("note"):
                parts.append(f"{edit_id} no effect (switched off in this clip)")
            else:
                parts.append(f"{edit_id} {r['lands']} {r['unit']} ({r['lands_pct']}%), leak {r['leak_cm']} cm, "
                             f"spill {r['spill_cm']} cm")
        lines.append(f"  {label}: " + "; ".join(parts))
    return lines
