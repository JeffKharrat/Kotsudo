"""Where the rig of the open scene lives, and how to export it from any scene.

* ``zeroed()``: the scene's keyed controls at their defaults while a rig is
  exported (an animation scene otherwise gives Unreal a posed rest).
* ``rig_in_scene()``: the rig's namespace and, when it is a reference, its file.
* ``export_referenced_rig()``: export that file itself, in a background Maya
  (no namespace, no animation).
* ``find_rigs()`` / ``load_manifest()``: rigs already exported. A clip is
  exported for one of them, from any scene holding the same rig.
"""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time

import maya.cmds as cmds

import export_rig_manifest as erm
import setup_reader

MANIFEST_SUFFIX = ".manifest.json"
_TIME_CURVES = ("animCurveTL", "animCurveTA", "animCurveTU", "animCurveTT")


# ---------------------------------------------------------------------------
# Rest pose
# ---------------------------------------------------------------------------

def animated_plugs():
    """[(source plug, transform plug)] fed by time keys, also through anim layers."""
    found = {}
    for curve in cmds.ls(type=_TIME_CURVES) or []:
        inputs = cmds.listConnections(curve + ".input", source=True, destination=False) or []
        if any(cmds.nodeType(n) != "time" for n in inputs):
            continue            # driven by the rig, not by the animator
        pending, seen = [curve], set()
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            links = cmds.listConnections(node, source=False, destination=True, plugs=True, connections=True) or []
            for source, target in zip(links[::2], links[1::2]):
                target_node = target.split(".")[0]
                kind = cmds.nodeType(target_node)
                if kind == "unitConversion" or kind.startswith("animBlendNode"):
                    pending.append(target_node)
                elif cmds.objectType(target_node, isAType="transform"):
                    found[target] = source
    return [(source, target) for target, source in sorted(found.items())]


@contextlib.contextmanager
def zeroed():
    """Every keyed channel at its default; keys reconnected afterwards."""
    auto_key = cmds.autoKeyframe(query=True, state=True)
    cmds.autoKeyframe(state=False)
    changed = []
    try:
        for source, target in animated_plugs():
            node, attribute = target.split(".", 1)
            default = cmds.attributeQuery(attribute, node=node, listDefault=True)
            if not default:
                continue
            cmds.disconnectAttr(source, target)
            changed.append((source, target))
            cmds.setAttr(target, default[0])
        if changed:
            print("[RigManifest] {} keyed channel(s) set to their defaults for the export.".format(len(changed)))
        yield len(changed)
    finally:
        for source, target in changed:
            cmds.connectAttr(source, target, force=True)
        cmds.autoKeyframe(state=auto_key)


def unkeyed_poses(controls):
    """["control.channel = value"] left off their default without a key, in a
    scene that has animation (in a rig file they may be meant)."""
    keyed = {cmds.ls(t.split(".")[0], long=True)[0] + "." + t.split(".", 1)[1] for _, t in animated_plugs()}
    if not keyed:
        return []
    found = []
    for name, node in sorted(controls.items()):
        for channel in ("translateX", "translateY", "translateZ", "rotateX", "rotateY", "rotateZ"):
            plug = "{}.{}".format(node, channel)
            if plug in keyed or not cmds.getAttr(plug, settable=True):
                continue
            value = cmds.getAttr(plug)
            if abs(value) > 1e-3:
                found.append("{}.{} = {:.2f}".format(name, channel, value))
    return found


# ---------------------------------------------------------------------------
# The rig in the open scene
# ---------------------------------------------------------------------------

def _namespace(node):
    short = node.split("|")[-1]
    return short.rsplit(":", 1)[0] + ":" if ":" in short else ""


def rig_in_scene():
    """{"namespace", "file"} of the rig in the scene; ``file`` is the rig's
    own scene when it is referenced, else None."""
    import rig_tagger_tool as rt
    nodes = setup_reader.setup_nodes() or [
        j for j in cmds.ls(type="joint", long=True) or [] if rt._get_string(j, rt.ATTR_MODULE_NAME)]
    if not nodes:
        return {"namespace": "", "file": None}
    node = nodes[0]
    source = None
    if cmds.referenceQuery(node, isNodeReferenced=True):
        source = cmds.referenceQuery(node, filename=True, withoutCopyNumber=True)
    return {"namespace": _namespace(node), "file": source}


def _mayapy():
    name = "mayapy.exe" if os.name == "nt" else "mayapy"
    location = os.environ.get("MAYA_LOCATION") or os.path.dirname(os.path.dirname(sys.executable))
    path = os.path.join(location, "bin", name)
    if not os.path.isfile(path):
        raise RuntimeError("mayapy not found ({}).".format(path))
    return path


def export_referenced_rig(rig_file, export_dir, filename, rig_name, pump=None):
    """Export ``rig_file`` (a Maya scene, opened but never saved) in a background
    Maya. ``pump()`` is called while waiting. Returns (fbx path, summary)."""
    handle, result_path = tempfile.mkstemp(suffix=".json", prefix="kotsudo_")
    os.close(handle)
    log_path = result_path.replace(".json", ".log")
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "export_rig_from_file.py")
    try:
        with open(log_path, "w") as log:
            process = subprocess.Popen([_mayapy(), script, rig_file, export_dir, filename, rig_name, result_path],
                                       stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            while process.poll() is None:
                if pump:
                    pump()
                time.sleep(0.1)
        try:
            with open(result_path) as stream:
                result = json.load(stream)
        except ValueError:
            with open(log_path, errors="replace") as stream:
                tail = stream.read()[-1500:]
            raise RuntimeError("The background Maya stopped without a result:\n{}".format(tail))
        if result.get("error"):
            raise RuntimeError(result["error"])
        return result["fbx"], result["summary"]
    finally:
        for path in (result_path, log_path):
            if os.path.exists(path):
                os.remove(path)


# ---------------------------------------------------------------------------
# Rigs already exported
# ---------------------------------------------------------------------------

_MANIFESTS = {}     # fbx path -> (mtime, manifest or None)


def load_manifest(fbx_path):
    """The manifest of an exported rig: its .manifest.json, else the text
    stored inside the FBX (exports made before that file existed). Or None."""
    path = os.path.normpath(fbx_path)
    mtime = os.path.getmtime(path)
    cached = _MANIFESTS.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    manifest = None
    sidecar = os.path.splitext(path)[0] + MANIFEST_SUFFIX
    if os.path.isfile(sidecar):
        with open(sidecar) as stream:
            manifest = json.load(stream)
    else:
        with open(path, "rb") as stream:
            data = stream.read()
        start = data.find(b'{"schema":"kotsudo.rig"')
        if start >= 0:
            try:
                manifest = json.JSONDecoder().raw_decode(data[start:].decode("utf-8", "replace"))[0]
            except ValueError:
                manifest = None
    _MANIFESTS[path] = (mtime, manifest)
    return manifest


def find_rigs(*folders):
    """[(fbx path, manifest)] of the rigs exported in ``folders`` and two levels below."""
    found, seen = [], set()
    for folder in folders:
        if not folder or not os.path.isdir(folder):
            continue
        places = []
        for place, children, _ in os.walk(folder):
            children[:] = sorted(d for d in children if not d.endswith("_shapes"))
            if os.path.relpath(place, folder).count(os.sep) >= 1:
                children[:] = []
            places.append(place)
        for place in places:
            for name in sorted(os.listdir(place)):
                path = os.path.normpath(os.path.join(place, name))
                if not name.lower().endswith(".fbx") or name.lower().endswith(".anim.fbx") or path.lower() in seen:
                    continue
                seen.add(path.lower())
                manifest = load_manifest(path)
                if manifest:
                    found.append((path, manifest))
    return found


def bind_manifest(manifest):
    """Point the exporters at this manifest's rig in the scene (its namespace).
    Raises when the scene doesn't hold that rig."""
    import export_test_poses as etp
    erm.set_rig_namespace("")
    scene = rig_in_scene()
    erm.set_rig_namespace(scene["namespace"])
    controls = etp.manifest_controls(manifest)
    bones = {b for m in manifest.get("modules") or [] for b in m.get("chain") or []}
    present = {erm._short_node_name(j) for j in erm._exported_joints()}
    missing = sorted(bones - present)
    if not controls or missing:
        raise RuntimeError("This scene's rig is not '{}': {}.".format(
            manifest.get("rig_name"), "missing joints " + ", ".join(missing[:6]) if missing else "no control found"))
    expected = {etp._record_name(r) for r in etp._records(manifest)}
    return {"namespace": scene["namespace"], "controls": len(controls), "records": len(expected)}
