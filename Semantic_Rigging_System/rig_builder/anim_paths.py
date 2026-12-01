"""Where the animation steps put their assets: one folder per rig, one
sub-folder per kind, so it is clear what each asset is for.

    /Game/RigBuilder/Anims/<rig>/
        Clips/     A_<rig>_<clip>                  optional: Maya's baked clips (FBX), to compare
                                                   with and as the exact final export's base
        Retakes/   LS_<rig>_<clip>_Keys            Maya's keys on the Kotsudo Control Rig, with an
                                                   Animator layer (open in Sequencer, key the layer)
        Final/     A_<rig>_<clip>_Keys_Final       optional: a retake turned into an Anim Sequence

The checks' temporary bakes go to ``Temp`` and are deleted right after.
"""

import unreal

ROOT = "/Game/RigBuilder/Anims"

# method id: (name suffix, label). The three earlier methods (FullBake, FK,
# Window) are archived in archive/retake_methods.
METHODS = {
    "keys": ("Keys", "key copy"),
}


def folder(rig, kind):
    return f"{ROOT}/{rig}/{kind}"


def baked(rig, clip):
    return f"{folder(rig, 'Clips')}/A_{rig}_{clip}"


def sequence(rig, clip, method):
    return f"{folder(rig, 'Retakes')}/LS_{rig}_{clip}_{METHODS[method][0]}"


def final(rig, clip, method):
    return f"{folder(rig, 'Final')}/A_{rig}_{clip}_{METHODS[method][0]}_Final"


def temp_folder(rig):
    return folder(rig, "Temp")


def split(path):
    """(folder, asset name) of ``/Game/.../Name``."""
    head, _, name = path.rpartition("/")
    return head, name


def clip_of_sequence(rig, path):
    """(clip, method) of a retake sequence path, or None."""
    name = split(path)[1].split(".")[0]
    prefix = f"LS_{rig}_"
    if not name.startswith(prefix):
        return None
    rest = name[len(prefix):]
    for method, (suffix, _label) in METHODS.items():
        if rest.endswith("_" + suffix):
            return rest[: -len(suffix) - 1], method
    return None


def baked_clips(rig):
    """{clip: Anim Sequence path} of the rig's imported clips."""
    out = {}
    prefix = f"A_{rig}_"
    for path in unreal.EditorAssetLibrary.list_assets(folder(rig, "Clips"), False):
        name = path.split(".")[-1]
        if name.startswith(prefix):
            out[name[len(prefix):]] = path.split(".")[0]
    return out


def retake_sequences(rig, methods=None):
    """[(clip, method, path)] of the rig's retake sequences."""
    out = []
    for path in unreal.EditorAssetLibrary.list_assets(folder(rig, "Retakes"), False):
        path = path.split(".")[0]
        found = clip_of_sequence(rig, path)
        if found and (methods is None or found[1] in methods):
            out.append((found[0], found[1], path))
    return sorted(out)
