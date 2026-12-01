"""R3: compare the three retake methods on the same edits -- run inside Unreal.

For each clip that has its three retake sequences (Kotsudo > Animation > 2,
M1, M2 and M3), keys the same edits into each sequence's Animator layer,
bakes the final clip, measures it against the bake and takes the keys out
again (docs/animation-export.md, section 17):

    E1 head +10 deg        E2 left arm swung 45 deg (FK)
    E3 left hand 10 cm (IK) E4 empty layer

The edits cover the clip's M3 window (held on it, ramped over the ease), so
build M3 with the window you want to test. The Animator layers must be empty.

Writes <rig>.retake_compare.json next to the clips' .anim.json and logs a
summary table.
"""

import importlib
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
for name in [m for m in list(sys.modules) if m == "rig_builder" or m.startswith("rig_builder.")]:
    del sys.modules[name]
importlib.invalidate_caches()

import unreal  # noqa: E402

from rig_builder import anim_compare, anim_import, anim_layers, anim_paths  # noqa: E402

CONTROL_RIG_PATH = None     # None = the open Control Rig (only its preview mesh is used)
CLIP_NAMES = None           # None = every clip with an M3 sequence; else e.g. ["fk_body"]
EDITS = None                # None = anim_compare.DEFAULT_EDITS (V010's control names)


def _mesh():
    if CONTROL_RIG_PATH:
        rig = unreal.EditorAssetLibrary.load_asset(CONTROL_RIG_PATH)
    else:
        rigs = unreal.ControlRigBlueprint.get_currently_open_rig_blueprints()
        rig = rigs[0] if rigs else None
    if rig is None or rig.get_preview_mesh() is None:
        raise RuntimeError("Open the Kotsudo Control Rig (or set CONTROL_RIG_PATH).")
    return rig.get_preview_mesh()


def main():
    unreal.load_module("ControlRigDeveloper")
    unreal.load_module("ControlRigEditor")
    mesh = _mesh()
    skeleton = mesh.get_editor_property("skeleton")
    rig_name = mesh.get_name()
    clips = sorted({clip for clip, method, _p in anim_paths.retake_sequences(rig_name, ["window"])})
    if CLIP_NAMES:
        clips = [c for c in clips if c in CLIP_NAMES]
    if not clips:
        raise RuntimeError("No clip with an M3 sequence: the M3 window gives the edit frames "
                           "(Kotsudo > Animation > 2 > M3).")
    anim_layers.close_sequencer_if_showing({p for _c, _m, p in anim_paths.retake_sequences(rig_name)})
    unreal.LevelSequenceEditorBlueprintLibrary.close_level_sequence()

    reports = []
    for clip in clips:
        report = anim_compare.compare_clip(rig_name, clip, skeleton, mesh, edits=EDITS)
        reports.append(report)
        for line in anim_compare.summary_lines(report):
            unreal.log(f"[RetakeCompare] {line}")

    sidecars = anim_import.find_all_clips([mesh, skeleton])
    folder = os.path.dirname(sidecars[0]) if sidecars else os.path.join(PROJECT_ROOT, "FBXs", rig_name)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{rig_name}.retake_compare.json")
    # Keep the other clips of an earlier run; replace the ones run now.
    kept = []
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as handle:
                kept = [r for r in json.load(handle).get("clips", []) if r.get("clip") not in clips]
        except (OSError, ValueError):
            kept = []
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"rig": rig_name, "clips": sorted(kept + reports, key=lambda r: r["clip"])}, handle, indent=2)
    unreal.log(f"[RetakeCompare] Report written to {path}.")
    return reports


if __name__ == "__main__":
    main()
