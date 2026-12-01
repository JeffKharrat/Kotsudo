"""Maya clip -> Maya's keys on the Kotsudo Control Rig + Animator layer -- run inside Unreal.

The retake method (rig_builder/anim_keys.py). For each clip exported from
Maya (Animation tab of the tagger tool), makes
/Game/RigBuilder/Anims/<rig>/Retakes/LS_<rig>_<clip>_Keys: the rig's mesh with
a Control Rig track whose base layer holds the animator's own Maya keys
(locked) and an empty additive "Animator" layer on top. Only the .anim.json
is needed. Then checks every channel against Maya's values, bakes the
sequence with Unreal's own evaluation and compares every bone with Maya's
joints (report <base>.<clip>.keys_check.json).

Open the Control Rig (or set CONTROL_RIG_PATH). See docs/animation-export.md.
"""

import importlib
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
from rig_builder.builder import RigBuilder  # noqa: E402
from rig_builder.metadata_reader import get_asset_metadata, read_manifest_document  # noqa: E402

CONTROL_RIG_PATH = None     # None = the open Control Rig
CLIP_NAMES = None           # None = every clip of this rig; else e.g. ["fk_body", "spine"]
CLIP_PATH = None            # or a full path to one <base>.<clip>.anim.json
ADD_ANIMATOR_LAYER = True
CHECK = True                # bake the sequence and compare with Maya's joints


def _rig_class(rig_blueprint):
    for getter in ("generated_class", "get_generated_class"):
        method = getattr(rig_blueprint, getter, None)
        if method is not None:
            try:
                cls = method()
                if cls is not None:
                    return cls
            except Exception:
                pass
    path = rig_blueprint.get_path_name()
    return unreal.load_class(None, f"{path}_C")


def main():
    unreal.load_module("ControlRigDeveloper")
    unreal.load_module("ControlRigEditor")
    if CONTROL_RIG_PATH:
        rig = unreal.EditorAssetLibrary.load_asset(CONTROL_RIG_PATH)
    else:
        rigs = unreal.ControlRigBlueprint.get_currently_open_rig_blueprints()
        rig = rigs[0] if rigs else None
    if rig is None:
        raise RuntimeError("Open the Control Rig (or set CONTROL_RIG_PATH).")

    builder = RigBuilder(source_asset_path=None, rig=rig)
    source = builder.load_source_asset()
    skeleton = builder.resolve_skeleton(source)
    mesh = source if isinstance(source, unreal.SkeletalMesh) else rig.get_preview_mesh()
    if mesh is None:
        raise RuntimeError("The rig has no preview Skeletal Mesh to put in the sequence.")
    metadata = {}
    metadata.update(get_asset_metadata(mesh))
    metadata.update(get_asset_metadata(skeleton))
    manifest = read_manifest_document(metadata)
    if manifest is not None:
        manifest, _notes = manifest_schema.migrate(manifest)

    if CLIP_PATH:
        clip_paths = [CLIP_PATH]
    else:
        clip_paths = anim_import.find_all_clips([mesh, skeleton])
    skeleton_bones = set(builder.get_bone_names(skeleton))
    clips = []
    for clip_path in clip_paths:
        document = anim_import.load_clip(clip_path)
        if CLIP_NAMES and document.get("clip") not in CLIP_NAMES:
            continue
        joints = set(document.get("joints") or {})
        if len(joints - skeleton_bones) * 2 > len(joints):
            unreal.log_warning(f"[AnimKeys] {os.path.basename(clip_path)}: made for another skeleton, skipped.")
            continue
        clips.append((clip_path, document))
    # Sequencer is closed at most once, here, if it shows a sequence about to
    # be rebuilt; it is never opened and closed again within this call.
    anim_layers.close_sequencer_if_showing(
        {anim_paths.sequence(d.get("rig_name") or "rig", d.get("clip"), anim_keys.METHOD) for _, d in clips})
    results, layer_jobs = [], []
    for clip_path, document in clips:
        # Maya's baked clip, if it was imported (optional): the bone check's
        # frame-rate template.
        baked_path = anim_paths.baked(document.get("rig_name") or "rig", document.get("clip"))
        baked = (unreal.EditorAssetLibrary.load_asset(baked_path)
                 if unreal.EditorAssetLibrary.does_asset_exist(baked_path) else None)
        report_path = clip_path.replace(".anim.json", ".keys_check.json")
        result = anim_keys.build_clip(rig, _rig_class(rig), mesh, skeleton, document, manifest, report_path,
                                      add_layer=ADD_ANIMATOR_LAYER, check=CHECK, template=baked)
        if result["report"]:
            results.append(result["report"]["verdict"])
        if result.get("layer_job"):
            layer_jobs.append(result["layer_job"])
    for verdict in results:
        unreal.log(f"[AnimKeys] {verdict}")
    if layer_jobs:
        # After this script returns, one sequence every few editor frames.
        unreal.log(f"[AnimKeys] Adding the animator layer to {len(layer_jobs)} sequence(s) over the next "
                   "frames; wait for the 'Animator layer added' line before animating.")
        anim_layers.add_layers_later(layer_jobs)


if __name__ == "__main__":
    main()
