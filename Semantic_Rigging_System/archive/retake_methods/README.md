# Archived: the three earlier retake methods (M1, M2, M3)

Archived on 2026-12-01, when **key copy** (`rig_builder/anim_keys.py`,
`run_anim_keys.py`, Kotsudo > Animation > 1) became the retake method. They
are kept here for reference and are no longer in the Kotsudo menu.

| Method | What it did | Files |
|---|---|---|
| M1 Full control bake | Put Maya's control positions on the Kotsudo rig on every frame (a key on every control, every frame) | `run_anim_layers.py`, `m1_full_bake.py` (was in `rig_builder/anim_layers.py`) |
| M2 FK layer | A generated FK rig, one ring control per bone, holding the imported FBX bake | `run_anim_fk_layer.py`, `anim_fk_layer.py`, `mesh_thickness.py` (ring sizes) |
| M3 Retake window | The bake everywhere, the Kotsudo rig only on the frames being retaken | `run_anim_window.py`, `anim_window.py` |
| R3 compare | Same test edits through M1, M2, M3, measured | `run_retake_compare.py`, `anim_compare.py` |
| Showcase | The tutorial for screenshots of the three | `retake-showcase.md` |

**Why key copy replaced them:** it needs only the `.anim.json` (no FBX), the
animator gets their own Maya keys and curves instead of a key on every frame,
and it lands closer to Maya (0.006–0.04 cm against M1's 0.3–0.6 cm, the
same IK-arm limit on ikfk_switch for both). Details:
`docs/animation-export.md`, section 18.

**Running one again:** these files are not runnable from this folder (they
import each other as `rig_builder` modules). Check out commit `931ce37`, the
last one where all three ran from the menu, or move the files back to
`rig_builder/` and the project root. Their Unreal assets
(`LS_<rig>_<clip>_FullBake`, `_FK`, `_Window`, `CR_<rig>_FK`, and the
`/Game/RigBuilder/Examples` sequences) were left in the project.
