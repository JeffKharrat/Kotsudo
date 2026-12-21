# Handoff

The last verified state and the next step. Update it at the end of a work
session. Priorities live in the root [ROADMAP.md](../../ROADMAP.md).

*Last updated: 2026-12-21*

## Last verified state

- Branch `feature/matrix-rig-support` (not yet merged into `main`).
- **Murakami V11** (matrix rig, 31 modules) builds in Unreal 5.6 in about
  265 s, with every module calling the shared function library
  `/Game/RigBuilder/Kotsudo_Functions` (7 functions).
- **Pose check:** 31/31 modules within T1. The four near-straight limbs and
  their ribbons are scored on the error their reach does not explain
  (`pose_harness.explain_straight`).
- **Animation:** retake by key copy, with an Animator layer; the retake check
  is within T1 (0.026 cm). Exporting a retake gives the level actor its mesh
  back.
- **Offline tests pass:** blendshapes, driven groups, materials.
- **Cleanup on 2026-12-15:** old scripts and the switched-off shape-mesh
  builder removed; no rig was rebuilt in Unreal after it (the change should
  make no difference).

## R2 quick test (2026-12-16 to 2026-12-21)

Two outside constraint rigs, BigDawg and Stitch, were run through the
pipeline as a quick test. It was done fast and has flaws, so its numbers
are not R2 results. It led to five general fixes in detection and space
switching (commits 3bd4b89 to a173ed1). Both rigs are now set aside.

## Next step

R2 is still open: two rigs not built for Kotsudo (one matrix rig, one classic
constraint rig), tagged and checked by hand, built in Unreal and scored.

## Small things waiting

- Rebuild the MurakamiV11 asset so it calls the shared library too
  (the log should say "7 used, 0 new").
- Delete the scratch assets left in Unreal: `/Game/Scratch_Lib`,
  `/Game/Scratch_Sp`, `/Game/Scratch_Fn` and `EUW_KotsudoProbe`.
- On the next build, check four things: the character is coloured; the petal
  sliders on `Head_Settings_Ctrl` work; the blendshape sliders change the face;
  and the pose report arrives.

## How to run things

- **Maya:** the Kotsudo shelf button (`tools/maya/kotsudo_launcher.py`) opens
  the Kotsudo window: tag, check, export the rig and its clips.
- **Unreal:** the Kotsudo toolbar button opens the Kotsudo window; each step
  runs a `run_*.py` script (`run_rig_builder.py` builds and then runs the pose
  check).
- **From a terminal:** the Unreal project has Python remote execution on, so a
  script can run a build or a check in the open editor (see
  [performance.md](performance.md), "Running Unreal from the command line").

## Where to look

- Feature by feature: [explainer/kotsudo-explained.html](explainer/kotsudo-explained.html).
- Engineering notes: [pose-check.md](pose-check.md),
  [animation-export.md](animation-export.md),
  [setup-rig-v010-support.md](setup-rig-v010-support.md),
  [controller-export.md](controller-export.md), [performance.md](performance.md).
