# Kotsudo roadmap

The one roadmap for the project (research and engineering). The day-to-day
state and next step are in
[Semantic_Rigging_System/docs/handoff.md](Semantic_Rigging_System/docs/handoff.md).

*Last updated: 2026-12-15*

## Research question

Can an animator-facing rig be carried from Maya to Unreal as a description of
what it does (structure read from the rig, values measured from its
behaviour), and how close is the rebuilt rig, by a fair measure? In short:
when is a rebuilt rig still the same rig? The answer is measured per observer
(the animator, the viewer, the pipeline, the engine) against declared
tolerance tiers.

## Done

| When | What |
|---|---|
| Jul 2026 | Manifest inside the FBX; tagged modules: FK chain, IK limb, IK/FK switch, spline IK |
| Sep 2026 | Controllers carried over (placement, shapes, switches, constraints); manifest v6; pose check (Maya vs Unreal) |
| Oct 2026 | Constraint spaces, graph layout, blendshapes from sliders, space switching, offset and driven groups, materials (written), explainer page |
| Nov 2026 | Animation clips from Maya; matrix rigs read from their own setups (Murakami V010): limbs, ribbons, splines; first Unreal runs of these features (R1) |
| Dec 2026 | Retakes by key copy with an Animator layer; Kotsudo windows in Maya and Unreal; tube controller shapes; one shared function library (build 504 s to 265 s on V11); fair scoring of straight limbs; Murakami V11 at 31/31 modules within T1 |

## Now: research steps

| Step | Goal | Planned | State |
|---|---|---|---|
| R1 | First Unreal run of the new features | early Nov 2026 | Done |
| R2 | Two rigs not built for Kotsudo, tagged, built and scored | early Dec 2026 | **Open, overdue** (quick test done, set aside) |
| R3 | Metrics: the observer measures and tiers, reported on all rigs | mid Dec 2026 | Waiting on R2 |
| R4 | A small inference test (detail in the research reference doc) | early Jan 2027 | Not started |
| R5 | arXiv paper and SIGGRAPH 2027 Talk abstract | early Feb 2027 | Not started |

R2 matters most: every result so far comes from one character (Murakami)
tagged by hand. A good pair is one matrix rig and one classic constraint rig,
both made by other people. Whatever is hard to tag, or not supported, is a
result in itself.

A quick test on two outside rigs (BigDawg, Stitch, Dec 16 to 21) brought
five general fixes but has flaws; the rigs are set aside and R2 stays open.

## Engineering backlog

Ordered by usefulness for R2 and R3.

1. **Say what the exporter skips.** `export_rig_manifest.py` ignores some
   failed Maya queries without a message; on an unknown rig, each skip should
   be logged and listed in the export summary.
2. **First Unreal run** of the Rotation and Position constraints and of
   materials (written, never seen running).
3. **One logging style** in the builder (today: `print`, `unreal.log` and the
   builder's logger are mixed).
4. **Paths not tied to `E:\Kotsudo`** in the Unreal startup script and the
   Maya launcher.
5. **More offline tests:** ribbon and spline maths, space switches, key copy;
   and one command that runs every offline test.
6. **Merge `feature/matrix-rig-support` into `main`** (main stops at
   3 November 2026).
7. **Speed** (see [performance.md](Semantic_Rigging_System/docs/performance.md)):
   build only the modules that changed; a shared function for the spline
   chord walk (about 1,000 nodes); cache Maya scene reads.
8. **Shared library upkeep:** a tool to list and remove functions no rig calls
   any more (they are never removed automatically, on purpose).

## Later

- Deformers beyond skinning and blendshapes.
- A compiled C++ RigUnit per setup type (ribbon point, spline chord walk),
  once the setup types are stable.
- Facial rigs beyond slider-driven blendshapes.
- Open-source release: examples, a second sample character, licensing review.

## Open questions

- Which tolerance tiers does each observer need (animator, viewer, pipeline)?
- How much of a rig's description can be inferred instead of tagged by hand?
- Where does a baked clip become a better choice than a rebuilt rig?

## Key files

| Area | Files |
|---|---|
| Maya export | `Semantic_Rigging_System/tools/maya/export_rig_manifest.py`, `setup_reader.py`, `tagger_window.py` |
| Unreal build | `Semantic_Rigging_System/rig_builder/builder.py`, `context.py`, `modules/` |
| Pose check | `Semantic_Rigging_System/rig_builder/pose_harness.py`, `tools/maya/export_test_poses.py` |
| Animation | `Semantic_Rigging_System/tools/maya/export_animation.py`, `rig_builder/anim_keys.py` |
| Shared functions | `Semantic_Rigging_System/rig_builder/strip_functions.py` |
| Archived retake methods | `Semantic_Rigging_System/archive/retake_methods/` |
