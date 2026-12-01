"""Retakes -> Anim Sequences -- run inside Unreal (optional step).

For each retake sequence (Retakes/LS_<rig>_<clip>_Keys, made by key copy,
rig_builder/anim_keys.py), writes Final/A_<rig>_<clip>_Keys_Final in
/Game/RigBuilder/Anims/<rig>/: a plain Anim Sequence, for use outside
Sequencer (Animation Blueprint, Montage...).

* When Maya's baked clip was imported (Clips/A_<rig>_<clip>): Maya's bake
  plus what the Animator layer changes (anim_layers.export_exact). Bones the
  layer doesn't touch keep the bake's own tracks, exactly Maya's.
* Otherwise: the whole sequence as Unreal plays it (base keys + layer).

Then checks it against Maya's joints in the clip's sidecar (report
<base>.<clip>.final_check.json): with an empty Animator layer it should
match; with edits, the edited bones are where it differs.

Open the Control Rig (or set CONTROL_RIG_PATH).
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

from rig_builder import anim_import, anim_keys, anim_layers, anim_paths, manifest_schema  # noqa: E402
from rig_builder.metadata_reader import get_asset_metadata, read_manifest_document  # noqa: E402

CONTROL_RIG_PATH = None     # None = the open Control Rig
CLIP_NAMES = None           # None = every clip that has a retake sequence; else e.g. ["fk_body"]
CHECK = True


def _edit_sections(sequence):
    """The Animator layers' sections: the Control Rig track's sections after the base one."""
    proxies = unreal.ControlRigSequencerLibrary.get_control_rigs(sequence)
    track = proxies[0].track if proxies else None
    return list(track.get_sections())[1:] if track is not None else []


def _mesh():
    if CONTROL_RIG_PATH:
        rig = unreal.EditorAssetLibrary.load_asset(CONTROL_RIG_PATH)
    else:
        rigs = unreal.ControlRigBlueprint.get_currently_open_rig_blueprints()
        rig = rigs[0] if rigs else None
    if rig is not None and rig.get_preview_mesh() is not None:
        return rig.get_preview_mesh()
    for asset in unreal.EditorUtilityLibrary.get_selected_assets() or []:
        if isinstance(asset, unreal.SkeletalMesh):
            return asset
    raise RuntimeError("Open the Control Rig (or set CONTROL_RIG_PATH, or select the Skeletal Mesh).")


def main():
    unreal.load_module("ControlRigDeveloper")
    unreal.load_module("ControlRigEditor")
    mesh = _mesh()
    skeleton = mesh.get_editor_property("skeleton")
    rig_name = mesh.get_name()
    metadata = {}
    metadata.update(get_asset_metadata(mesh))
    metadata.update(get_asset_metadata(skeleton))
    manifest = read_manifest_document(metadata)
    if manifest is not None:
        manifest, _notes = manifest_schema.migrate(manifest)
    sidecars = {}
    for clip_path in anim_import.find_all_clips([mesh, skeleton]):
        document = anim_import.load_clip(clip_path)
        if (document.get("rig_name") or rig_name) == rig_name:
            sidecars[document.get("clip")] = (clip_path, document)

    verdicts = []
    # Exports must not run while Sequencer shows another sequence: the bake
    # then plays the open one's state (frozen pose, 2026-11-24).
    unreal.LevelSequenceEditorBlueprintLibrary.close_level_sequence()
    for clip, method, sequence_path in anim_paths.retake_sequences(rig_name, (anim_keys.METHOD,)):
        if CLIP_NAMES and clip not in CLIP_NAMES:
            continue
        sequence = unreal.EditorAssetLibrary.load_asset(sequence_path)
        bindings = list(sequence.get_bindings())
        if not bindings:
            unreal.log_warning(f"[AnimExport] {sequence_path} has no binding, skipped.")
            continue
        final_path = anim_paths.final(rig_name, clip, method)
        baked_path = anim_paths.baked(rig_name, clip)
        summary = None
        if unreal.EditorAssetLibrary.does_asset_exist(baked_path):
            baked = unreal.EditorAssetLibrary.load_asset(baked_path)
            final, summary = anim_layers.export_exact(sequence, bindings[0], baked, skeleton, mesh, final_path,
                                                      edit_sections=_edit_sections(sequence))
            how = "Maya's bake + the Animator layer"
        else:
            final = anim_layers.export_to_anim_sequence(sequence, bindings[0], skeleton, mesh, final_path)
            how = "the sequence as Unreal plays it"
        unreal.log(f"[AnimExport] {clip}: {final.get_path_name()} ({how}).")
        if CHECK and clip in sidecars:
            clip_path, document = sidecars[clip]
            report_path = clip_path.replace(".anim.json", ".final_check.json")
            report = anim_import.check_anim_sequence(final, document, manifest, report_path,
                                                     label=f"{clip}, final export ({how})")
            if summary is not None:
                report["edits"] = summary
                with open(report_path, "w", encoding="utf-8") as handle:
                    json.dump(report, handle, indent=1)
            verdicts.append(report["verdict"])
    if not verdicts and CHECK:
        unreal.log_warning("[AnimExport] Nothing exported: build the retake sequences first "
                           "(Kotsudo > Animation > 1. Retake sequences from Maya keys).")
    for verdict in verdicts:
        unreal.log(f"[AnimExport] {verdict}")


if __name__ == "__main__":
    main()
