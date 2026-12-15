# Project brief

*Last updated: 2026-12-15*

## Goal

Carry an animator-facing rig from Maya to Unreal Engine 5.6 as a working
Control Rig, built automatically from a description of what the rig does, and
measure how close the rebuilt rig is to the original.

## Principles

- **Describe, don't copy.** The Maya side writes what the rig does (modules,
  controls, spaces, sliders, shapes) into a manifest stored in the FBX; the
  Unreal side rebuilds it with Control Rig's own nodes.
- **Measure, don't parse.** Values that are hard to read from the Maya graph
  are measured from the rig's behaviour, and every build is checked by posing
  both rigs the same way (the pose check).
- **Two ways in.** A rig is either tagged by hand in the Kotsudo window
  (FK chain, IK limb, IK/FK switch, spline IK), or, for a matrix rig whose
  setups describe themselves, read directly (rig base, FK chain, IK/FK limb,
  ribbon, spline).
- **Never break the build.** A feature Unreal cannot reproduce is logged with
  its reason and falls back; the rest of the rig still builds.

## Parts

| Part | Where |
|---|---|
| Maya window, exporter, setup reader, test poses, clip export | `tools/maya/` |
| Unreal builder: orchestration (`builder.py`), shared state (`context.py`), graph helpers (`graph_utils.py`), modules (`modules/`) | `rig_builder/` |
| Pose check and animation import | `rig_builder/pose_harness.py`, `anim_import.py`, `anim_keys.py` |
| Shared Control Rig functions | `rig_builder/strip_functions.py`, `space_functions.py`, `driven_groups.py` |
| Unreal window | `tools/unreal/` |

## Scope today

- Test character: Murakami (V06 classic rig, V010 and V11 matrix rigs).
- Next: rigs not built for Kotsudo (research step R2 in the root
  [ROADMAP.md](../../ROADMAP.md)).
