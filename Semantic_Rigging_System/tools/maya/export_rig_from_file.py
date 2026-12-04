"""Background export of a rig scene (rig_source.export_referenced_rig).

    mayapy export_rig_from_file.py <rig scene> <out dir> <file name> <rig name> <result.json>

The scene is opened, exported and never saved.
"""
import json
import os
import sys
import traceback

import maya.standalone

maya.standalone.initialize(name="python")
import maya.cmds as cmds  # noqa: E402


def main():
    scene, out_dir, filename, rig_name, result_path = sys.argv[1:6]
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (here, os.path.dirname(os.path.dirname(here))):
        sys.path.insert(0, path)
    try:
        import export_rig_manifest as erm
        import rig_tagger_tool as rt
        cmds.loadPlugin("fbxmaya", quiet=True)
        try:
            cmds.file(scene, open=True, force=True, ignoreVersion=True, executeScriptNodes=False)
        except Exception as exc:        # missing plug-ins or scripts: the rig may still be whole
            print("open: {}".format(exc))
        modules = rt.scene_modules()
        if not modules:
            raise RuntimeError("No module found in {}.".format(scene))
        fbx = erm.export(out_dir, filename, rig_name, modules)
        result = {"fbx": fbx, "summary": dict(erm.LAST_EXPORT_SUMMARY)}
    except BaseException as exc:
        traceback.print_exc()
        result = {"error": "{}: {}".format(type(exc).__name__, exc)}
    with open(result_path, "w") as stream:
        json.dump(result, stream)


main()
sys.stdout.flush()
os._exit(0)
