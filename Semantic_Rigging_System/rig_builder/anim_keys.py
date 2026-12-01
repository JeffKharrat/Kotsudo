"""Key copy: Maya's own keys on the Kotsudo Control Rig (the retake method).

The clip's sidecar (``<base>.<clip>.anim.json``) holds every animator
control's Maya keys: frame, value, and the in and out slopes Maya evaluates.
They are written onto the Control Rig's channels as keys, one Maya key for
one Unreal key, with the same tangents, so Sequencer shows the animator's own
curves. No FBX is needed.

How a Maya channel becomes an Unreal channel
---------------------------------------------
A Maya control's channels are relative to its parent (its offset group); a
Control Rig control's value is relative to its offset. The rig builder gives
each control the same rest frame as Maya, turned by whole quarter turns
(axis conventions differ), so each Maya channel lands on exactly one Unreal
channel, at most with its sign flipped (e.g. Maya rotateY -> Unreal
Rotation.Y, negated).

That map is not assumed: it is measured on the rig, per control
(``plan_control``). Each Maya channel is moved alone by a known amount at
rest (5 cm, 20 degrees), the move is turned into an Unreal control target
by the pose-check rule (pose_harness._posed_control), and the control's own
value is read back. A clean map (one Unreal channel answers, by +-1, nothing
else moves) is checked once more with all six channels moved together, which
also proves the rotation order matches. Then the keys are copied: value and
slopes times the sign.

A control without a clean map (a rotation order that differs once the axes
are swapped, or a rest frame a fraction of a degree off a quarter turn) gets
its exact value on every frame instead, computed the same way frame by frame.
So do channels with no keys in Maya (anim layers, weighted tangents): their
per-frame values from the sidecar.

Animation channels (ikFk, space, sliders) are plain numbers: keys copied as
they are.

Units: Maya slopes are value per frame; Sequencer's tangents are value per
tick (MovieSceneCurveChannelImpl.cpp), so slope x fps / tick rate.

Checked twice: every channel evaluated by Sequencer on every frame against
the value Maya had (exact copy, to 0.001), then the whole sequence baked by
Unreal and every bone compared with Maya's joints (anim_import).
"""

import math

import unreal

from . import anim_import, anim_layers, anim_paths, pose_harness

METHOD = "keys"
TRANSFORM_CHANNELS = ("translateX", "translateY", "translateZ", "rotateX", "rotateY", "rotateZ")
SCALE_CHANNELS = ("scaleX", "scaleY", "scaleZ")
# The control value's six numbers, in the order read_value returns them.
UE_CHANNELS = ("Location.X", "Location.Y", "Location.Z", "Rotation.X", "Rotation.Y", "Rotation.Z")
UE_SCALE = ("Scale.X", "Scale.Y", "Scale.Z")
PROBE = (5.0, 5.0, 5.0, 20.0, 20.0, 20.0)          # cm, cm, cm, deg, deg, deg
TOGETHER = (1.0, 2.0, 3.0, 20.0, 30.0, 40.0)        # all six at once: proves the order
MAP_TOLERANCE = 1e-3       # per probe unit: other channels moving, or the factor off +-1
TOGETHER_TOLERANCE = 1e-2  # cm / deg, all six channels moved together
VALUE_TOLERANCE = 1e-3     # the per-channel check after keying
_ROTATE_ORDERS = ("xyz", "yzx", "zxy", "xzy", "yxz", "zyx")   # Maya rotateOrder enum
_E = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def _log(message):
    unreal.log(f"[AnimKeys] {message}")


def _warn(message):
    unreal.log_warning(f"[AnimKeys] {message}")


# ---------------------------------------------------------------------------
# A Maya channel move -> the Unreal control value
# ---------------------------------------------------------------------------

def _axis_angle(axis, degrees):
    s = math.sin(math.radians(degrees) / 2.0)
    return (axis[0] * s, axis[1] * s, axis[2] * s, math.cos(math.radians(degrees) / 2.0))


def _rotate(q, v):
    return pose_harness._q_mul(pose_harness._q_mul(q, (v[0], v[1], v[2], 0.0)), pose_harness._q_inv(q))[:3]


def maya_posed(rest, rotate_order, values):
    """The Maya control's world state (Unreal axes, as the sidecar stores it)
    for its six channel ``values`` (translate X Y Z cm, rotate X Y Z deg),
    with its parents at rest.

    The sidecar's rest quaternion has Unreal axes X = Maya X, Y = Maya Z,
    Z = Maya Y (export_rig_manifest._world_axes_unreal). The right- to
    left-handed mirror flips the sense of every rotation."""
    q_rest = tuple(float(c) for c in rest["q"])
    x, y, z = (_rotate(q_rest, e) for e in _E)
    maya_axes = {"x": x, "y": z, "z": y}
    position = [float(rest["t"][i]) + values[0] * x[i] + values[1] * z[i] + values[2] * y[i] for i in range(3)]
    world = (0.0, 0.0, 0.0, 1.0)
    order = _ROTATE_ORDERS[int(rotate_order or 0)] if 0 <= int(rotate_order or 0) < 6 else "xyz"
    for letter in order:  # Maya applies the first letter first, about the parent's axes
        angle = values[3 + "xyz".index(letter)]
        if angle:
            world = pose_harness._q_mul(_axis_angle(maya_axes[letter], -angle), world)
    return {"t": position, "q": pose_harness._q_mul(world, q_rest)}


class Converter:
    """Turns Maya channel values into Control Rig values on a rig instance,
    one control at a time, its parents at rest."""

    def __init__(self, rig_blueprint, document):
        self.instance = pose_harness.RigInstance(rig_blueprint)
        self.hierarchy = self.instance.hierarchy
        self.rest = document.get("control_rest") or {}
        self.instance.reset()

    def key(self, name):
        return self.instance.key("CONTROL", name)

    def reset(self):
        self.instance.reset()

    def read_value(self, key):
        value = self.hierarchy.get_control_value(key, unreal.RigControlValueType.CURRENT)
        euler = unreal.RigHierarchy.get_euler_transform_from_control_value(value)
        return [euler.location.x, euler.location.y, euler.location.z,
                euler.rotation.roll, euler.rotation.pitch, euler.rotation.yaw]

    def value(self, key, name, rotate_order, values):
        """The control's six Unreal numbers for six Maya channel values.
        Moves only this control: call reset() before the next control."""
        ue_rest = self.instance.global_transform(key, True)
        target = pose_harness._posed_control(ue_rest, self.rest.get(name), maya_posed(self.rest[name], rotate_order, values))
        self.instance.set_global(key, target)
        return self.read_value(key)


# ---------------------------------------------------------------------------
# The channel map of one control
# ---------------------------------------------------------------------------

def plan_control(converter, name, rotate_order):
    """How the control's Maya channels become Unreal channels.

    Returns {"mode": "copy" | "frames", "map": {maya index: (ue index, sign)
    or None (moves nothing in Unreal)}, "base": [six rest values],
    "reason": str}. "copy": keys can be copied (sign only); "frames": the
    control needs its value computed on every frame."""
    key = converter.key(name)
    converter.reset()
    base = converter.value(key, name, rotate_order, [0.0] * 6)
    mapping, used, reasons = {}, set(), []
    for i, amount in enumerate(PROBE):
        values = [0.0] * 6
        values[i] = amount
        moved = [(after - before) / amount for after, before in zip(converter.value(key, name, rotate_order, values), base)]
        big = [j for j, m in enumerate(moved) if abs(m) > 0.5]
        if not big:
            if all(abs(m) <= MAP_TOLERANCE for m in moved):
                mapping[i] = None
            else:
                reasons.append(f"{TRANSFORM_CHANNELS[i]} moves several channels a little")
            continue
        j = big[0]
        stray = max([abs(m) for k, m in enumerate(moved) if k != j] or [0.0])
        if len(big) > 1 or stray > MAP_TOLERANCE or abs(abs(moved[j]) - 1.0) > MAP_TOLERANCE or j in used:
            reasons.append(f"{TRANSFORM_CHANNELS[i]} -> {', '.join(UE_CHANNELS[k] for k in big)} "
                           f"(stray {stray:.4f}/unit)")
            continue
        used.add(j)
        mapping[i] = (j, 1.0 if moved[j] > 0 else -1.0)
    if not reasons:
        together = [TOGETHER[i] if mapping.get(i) else 0.0 for i in range(6)]
        expected = list(base)
        for i, target in mapping.items():
            if target:
                expected[target[0]] += target[1] * together[i]
        actual = converter.value(key, name, rotate_order, together)
        off = max(abs(a - e) for a, e in zip(actual, expected))
        if off > TOGETHER_TOLERANCE:
            reasons.append(f"rotation order differs once the axes are swapped ({off:.3f} off)")
    converter.reset()
    return {"mode": "frames" if reasons else "copy", "map": mapping, "base": base, "reason": "; ".join(reasons)}


# ---------------------------------------------------------------------------
# Writing keys
# ---------------------------------------------------------------------------

def _series(record, count, default=0.0):
    values = (record or {}).get("values")
    if values and len(values) == count:
        return [float(v) for v in values]
    if values:
        return [float(values[0])] * count
    return [float(default)] * count


def _copyable(record):
    """True when a channel's Maya keys can be written as they are."""
    if not record or record.get("source") != "keys" or record.get("weighted"):
        return False
    keys = record.get("keys") or []
    return bool(keys) and all(k[3] != "stepnext" for k in keys)


_EXTRAPOLATION = {"constant": "RCCE_CONSTANT", "linear": "RCCE_LINEAR", "cycle": "RCCE_CYCLE",
                  "cycleRelative": "RCCE_CYCLE_WITH_OFFSET", "oscillate": "RCCE_OSCILLATE"}


class KeyWriter:
    """Writes series and Maya keys into a section's channels."""

    def __init__(self, section, sequence, frames):
        self.channels = {str(c.channel_name): c for c in section.get_all_channels()}
        self.frames = frames
        display = sequence.get_display_rate()
        tick = sequence.get_tick_resolution()
        fps = display.numerator / float(display.denominator)
        ticks = tick.numerator / float(tick.denominator)
        self.tangent_scale = fps / ticks        # value/frame -> value/tick
        self.stats = {"channels": 0, "copied": 0, "maya_keys": 0, "per_frame": 0, "keys": 0, "not_found": []}
        self.expected = {}                       # channel -> value on every frame (for the check)

    def _channel(self, name):
        channel = self.channels.get(name)
        if channel is None:
            self.stats["not_found"].append(name)
            return None
        for existing in list(channel.get_keys()):
            channel.remove_key(existing)
        self.stats["channels"] += 1
        return channel

    def series(self, name, values):
        """One key per frame, linear (one key if it never changes)."""
        channel = self._channel(name)
        if channel is None:
            return
        self.expected[name] = list(values)
        linear = unreal.MovieSceneKeyInterpolation.LINEAR
        display = unreal.MovieSceneTimeUnit.DISPLAY_RATE
        if max(values) - min(values) <= anim_layers.CONSTANT_TOLERANCE:
            channel.add_key(unreal.FrameNumber(int(round(self.frames[0]))), float(values[0]), 0.0, display, linear)
            self.stats["keys"] += 1
            return
        for frame, value in zip(self.frames, values):
            channel.add_key(unreal.FrameNumber(int(round(frame))), float(value), 0.0, display, linear)
        self.stats["keys"] += len(values)
        self.stats["per_frame"] += 1

    def maya_keys(self, name, record, sign=1.0, offset=0.0):
        """Maya's keys, value x sign + offset, slopes x sign, same tangents."""
        channel = self._channel(name)
        if channel is None:
            return
        self.expected[name] = [offset + sign * v for v in _series(record, len(self.frames))]
        display = unreal.MovieSceneTimeUnit.DISPLAY_RATE
        cubic = unreal.MovieSceneKeyInterpolation.USER
        keys = record["keys"]
        previous_step = False
        for frame, value, _in_type, out_type, in_slope, out_slope, *_weights in keys:
            whole = math.floor(frame + 1e-9)
            key = channel.add_key(unreal.FrameNumber(int(whole)), float(offset + sign * value),
                                  float(frame - whole), display, cubic)
            arrive = 0.0 if previous_step else sign * in_slope * self.tangent_scale
            leave = sign * out_slope * self.tangent_scale
            same = abs(arrive - leave) <= 1e-9 * max(1.0, abs(arrive))
            key.set_tangent_mode(unreal.RichCurveTangentMode.RCTM_USER if same else unreal.RichCurveTangentMode.RCTM_BREAK)
            key.set_arrive_tangent(arrive)
            key.set_leave_tangent(leave)
            if out_type == "step":
                key.set_interpolation_mode(unreal.RichCurveInterpMode.RCIM_CONSTANT)
            else:
                key.set_interpolation_mode(unreal.RichCurveInterpMode.RCIM_CUBIC)
            previous_step = out_type == "step"
        for which, mode in zip(("pre", "post"), record.get("infinity") or ()):
            setter = getattr(channel, f"set_{which}_infinity_extrapolation", None)
            value = getattr(unreal.RichCurveExtrapolation, _EXTRAPOLATION.get(mode, "RCCE_CONSTANT"), None)
            if setter is not None and value is not None:
                try:
                    setter(value)
                except Exception:
                    pass
        self.stats["keys"] += len(keys)
        self.stats["maya_keys"] += len(keys)
        self.stats["copied"] += 1

    def channel(self, name, record, sign=1.0, offset=0.0, default=0.0):
        """Maya's keys when they can be copied, else the per-frame values."""
        if _copyable(record):
            self.maya_keys(name, record, sign, offset)
        else:
            self.series(name, [offset + sign * v for v in _series(record, len(self.frames), default)])


def write_clip(section, sequence, document, converter):
    """Key every animator control of the clip into ``section``.
    Returns (stats, plans)."""
    frames = document["time"]["frames"]
    count = len(frames)
    writer = KeyWriter(section, sequence, frames)
    plans, missing = {}, []
    for name, control in (document.get("controls") or {}).items():
        key = converter.key(name)
        if key is None or name not in converter.rest:
            missing.append(name)
            continue
        channels = control.get("channels") or {}
        order = control.get("rotate_order") or 0
        plan = plan_control(converter, name, order)
        plans[name] = plan
        records = [channels.get(attribute) for attribute in TRANSFORM_CHANNELS]

        if plan["mode"] == "copy":
            mapped = set()
            for i, target in plan["map"].items():
                if target is None:
                    if records[i] and max(_series(records[i], count)) - min(_series(records[i], count)) > anim_layers.CONSTANT_TOLERANCE:
                        _warn(f"{name}.{TRANSFORM_CHANNELS[i]} is animated in Maya but moves nothing on the "
                              "Unreal control: not carried over.")
                    continue
                j, sign = target
                mapped.add(j)
                writer.channel(f"{name}.{UE_CHANNELS[j]}", records[i], sign, plan["base"][j])
            for j in range(6):
                if j not in mapped:
                    writer.series(f"{name}.{UE_CHANNELS[j]}", [plan["base"][j]] * count)
        else:
            series = [_series(record, count) for record in records]
            ue = [[] for _ in range(6)]
            converter.reset()
            key = converter.key(name)
            last = (0.0, 0.0, 0.0)
            for index in range(count):
                values = converter.value(key, name, order, [series[i][index] for i in range(6)])
                rotator = anim_layers.continuous_rotator(values[3], values[4], values[5], last)
                last = rotator
                for j, v in enumerate(values[:3] + list(rotator)):
                    ue[j].append(v)
            converter.reset()
            for j in range(6):
                writer.series(f"{name}.{UE_CHANNELS[j]}", ue[j])

        # Scale: one Maya axis to one Unreal axis, as the translation maps.
        for i, attribute in enumerate(SCALE_CHANNELS):
            record = channels.get(attribute)
            if record is None:
                continue
            target = plan["map"].get(i) if plan["mode"] == "copy" else None
            j = target[0] if target else i
            writer.channel(f"{name}.{UE_SCALE[j]}", record, 1.0, 0.0, default=1.0)

        # Animation channels: plain numbers, as they are.
        for attribute, record in channels.items():
            if attribute in TRANSFORM_CHANNELS or attribute in SCALE_CHANNELS:
                continue
            element = converter.instance.channel_key(converter.key(name), attribute)
            if element is None:
                missing.append(f"{name}.{attribute}")
                continue
            writer.channel(str(element.name), record)
    writer.stats["missing"] = missing
    return writer, plans


def check_channels(sequence, writer):
    """Every keyed channel evaluated by Sequencer on every frame against the
    value it should have. Returns {"worst": value, "channel": name, "bad": [...]}."""
    frames = writer.frames
    start = int(round(frames[0]))
    rate = sequence.get_display_rate()
    span = sequence.make_range(start, len(frames))
    worst, worst_name, bad = 0.0, None, []
    for name, expected in writer.expected.items():
        channel = writer.channels.get(name)
        try:
            values = list(channel.evaluate_keys(span, rate))
        except Exception as exc:
            _warn(f"Could not evaluate {name}: {exc}")
            continue
        off = max((abs(a - b) for a, b in zip(values, expected)), default=0.0)
        if off > worst:
            worst, worst_name = off, name
        if off > VALUE_TOLERANCE:
            bad.append((name, round(off, 4)))
    return {"worst": worst, "channel": worst_name, "bad": bad}


# ---------------------------------------------------------------------------
# One clip
# ---------------------------------------------------------------------------

def build_clip(rig_blueprint, rig_class, mesh, skeleton, document, manifest=None, report_path=None,
               add_layer=True, check=True, template=None):
    """The clip as Maya's keys on the Control Rig, plus an Animator layer.
    Returns {"sequence", "stats", "plans", "channel_check", "report", "layer_job"}.
    ``template``: an Anim Sequence at the clip's frame rate for the bone
    check (the imported baked clip, if there is one)."""
    clip = document.get("clip") or "clip"
    rig_name = document.get("rig_name") or "rig"
    frames = document["time"]["frames"]
    if any(abs(f - round(f)) > 1e-6 for f in frames):
        raise RuntimeError("Sub-frame samples are not supported yet (export the clip with step 1).")

    converter = Converter(rig_blueprint, document)
    sequence, binding, track = anim_layers.create_sequence(
        anim_paths.sequence(rig_name, clip, METHOD), mesh, rig_class, document, actor_label=f"{rig_name}_Anim")
    sections = track.get_sections()
    if not sections:
        raise RuntimeError("The Control Rig track has no section.")
    writer, plans = write_clip(sections[0], sequence, document, converter)
    stats = writer.stats
    per_frame = sorted(name for name, plan in plans.items() if plan["mode"] == "frames")
    _log(f"Clip '{clip}': {len(plans)} control(s); {len(plans) - len(per_frame)} take Maya's keys as they are, "
         f"{len(per_frame)} need a value per frame. {stats['copied']} channel(s) copied with "
         f"{stats['maya_keys']} Maya key(s), {stats['per_frame']} keyed per frame, {stats['keys']} key(s) in all.")
    for name in per_frame:
        _log(f"  per frame: {name} ({plans[name]['reason']})")
    if stats["missing"]:
        _warn(f"{len(stats['missing'])} control(s)/channel(s) of the clip are not in the rig: "
              f"{', '.join(stats['missing'][:8])}")
    if stats["not_found"]:
        _warn(f"{len(stats['not_found'])} channel(s) not on the track: {stats['not_found'][:8]}")

    channel_check = check_channels(sequence, writer)
    if channel_check["bad"]:
        _warn(f"{len(channel_check['bad'])} channel(s) off what Maya had: {channel_check['bad'][:6]}")
    else:
        _log(f"Every channel matches Maya's value on every frame (worst {channel_check['worst']:.6f}).")

    layer_job = (sequence, list(plans)) if add_layer else None
    unreal.EditorAssetLibrary.save_loaded_asset(sequence, False)

    report = None
    if check:
        temp = f"{anim_paths.temp_folder(rig_name)}/A_{rig_name}_{clip}_Keys_Check"
        anim = anim_layers.export_to_anim_sequence(sequence, binding, skeleton, mesh, temp, template=template)
        report = anim_import.check_anim_sequence(anim, document, manifest, report_path,
                                                 label=f"{clip}: Maya keys on the Control Rig")
        unreal.EditorAssetLibrary.delete_directory(anim_paths.temp_folder(rig_name))
    return {"sequence": sequence, "binding": binding, "stats": stats, "plans": plans,
            "channel_check": channel_check, "report": report, "layer_job": layer_job}
