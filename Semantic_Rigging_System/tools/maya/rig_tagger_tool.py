"""
rig_tagger_tool.py

Explicit-tagging logic for the Semantic Rigging System (JEFF Kotsudo): tag a
joint chain as a module, read the tags back, validate them. The window that
drives it is tagger_window.py (show_rig_tagger_tool opens it).

Version 2 adds:
  - Explicit Start Bone / End Bone chain definition.
  - Automatic hierarchy path resolution between those endpoints.
  - Expandable module-type groups and per-module joint lists.
  - Green / orange / red validation dots.
  - Parent-module attachment discovery and deterministic UE5 build order.
  - Manifest schema-v2 compatibility while still reading legacy v1 tags.

The Maya tags remain the primary semantic source. Structural detection from
export_rig_manifest.py is used only as validation evidence.
"""

try:
    import maya.cmds as cmds
except ImportError:
    cmds = None

import export_rig_manifest as erm
import setup_reader


# ---------------------------------------------------------------------------
# Attribute schema
# ---------------------------------------------------------------------------

ATTR_VERSION = "rigTag_version"
ATTR_MODULE_TYPE = "rigTag_moduleType"
ATTR_MODULE_NAME = "rigTag_moduleName"
ATTR_INDEX = "rigTag_index"
ATTR_ROLE = "rigTag_role"
ATTR_START_BONE = "rigTag_startBone"
ATTR_END_BONE = "rigTag_endBone"
ATTR_IK_CHAIN_ROOT = "rigTag_ikChainRoot"
ATTR_FK_CHAIN_ROOT = "rigTag_fkChainRoot"
ATTR_SKIP_CONSTRAINT_DETECTION = "rigTag_skipConstraintDetection"

SCHEMA_VERSION = 2

MODULE_TYPES = ["FKChain", "IKLimb", "IKFKSwitch", "SplineIK"]

MODULE_COLORS = {
    "FKChain": "#FFA500",
    "IKLimb": "#00B3FF",
    "IKFKSwitch": "#66FF33",
    "SplineIK": "#33CCFF",
}

STATUS_COLORS = {
    "green": "#57D163",
    "orange": "#FFB84D",
    "red": "#FF5A5F",
    "gray": "#8A8A8A",
}

STATUS_LABELS = {
    "green": "Ready",
    "orange": "Review",
    "red": "Error",
    "gray": "Empty",
}

STATUS_RANK = {"gray": -1, "green": 0, "orange": 1, "red": 2}


# ---------------------------------------------------------------------------
# Attribute I/O
# ---------------------------------------------------------------------------

def _ensure_string_attr(node, attr):
    if not cmds.attributeQuery(attr, node=node, exists=True):
        cmds.addAttr(node, longName=attr, dataType="string")


def _ensure_int_attr(node, attr):
    if not cmds.attributeQuery(attr, node=node, exists=True):
        cmds.addAttr(node, longName=attr, attributeType="long")


def _set_string(node, attr, value):
    _ensure_string_attr(node, attr)
    cmds.setAttr("{}.{}".format(node, attr), value, type="string")


def _set_int(node, attr, value):
    _ensure_int_attr(node, attr)
    cmds.setAttr("{}.{}".format(node, attr), int(value))


def _get_string(node, attr, default=""):
    if not cmds.attributeQuery(attr, node=node, exists=True):
        return default
    value = cmds.getAttr("{}.{}".format(node, attr))
    return value if value is not None else default


def _get_int(node, attr, default=None):
    if not cmds.attributeQuery(attr, node=node, exists=True):
        return default
    value = cmds.getAttr("{}.{}".format(node, attr))
    return value if value is not None else default


def _delete_attr(node, attr):
    if cmds.attributeQuery(attr, node=node, exists=True):
        cmds.deleteAttr(node, attribute=attr)


def _role_for_index(index, count):
    if count == 1:
        return "Start"
    if index == 0:
        return "Start"
    if index == count - 1:
        return "End"
    return "Mid"


def _short_name(node):
    return str(node).split("|")[-1]


def _long_name(node):
    matches = cmds.ls(node, long=True, type="joint") or []
    if not matches:
        raise RuntimeError("Joint '{}' does not exist.".format(node))
    if len(matches) > 1:
        raise RuntimeError(
            "Joint name '{}' is ambiguous. Use its full Maya DAG path.".format(node)
        )
    return matches[0]


def _canonical_set(nodes):
    result = set()
    for node in nodes:
        try:
            result.add(_long_name(node))
        except Exception:
            result.add(str(node))
    return result


def is_tagged(joint):
    return cmds.attributeQuery(ATTR_MODULE_NAME, node=joint, exists=True) and bool(
        _get_string(joint, ATTR_MODULE_NAME)
    )


def clear_tag(joint):
    """Remove every rigTag_* attribute from one joint, if present."""
    for attr in (
        ATTR_VERSION,
        ATTR_MODULE_TYPE,
        ATTR_MODULE_NAME,
        ATTR_INDEX,
        ATTR_ROLE,
        ATTR_START_BONE,
        ATTR_END_BONE,
        ATTR_IK_CHAIN_ROOT,
        ATTR_FK_CHAIN_ROOT,
        ATTR_SKIP_CONSTRAINT_DETECTION,
    ):
        _delete_attr(joint, attr)


# ---------------------------------------------------------------------------
# Chain definition
# ---------------------------------------------------------------------------

def joint_chain_between(start_bone, end_bone):
    """Return the inclusive parent-to-child joint path from start to end.

    The end bone must be the start bone itself or one of its descendants.
    This removes the old requirement to manually select every joint in exact
    order and makes the chain endpoints explicit.
    """
    start_long = _long_name(start_bone)
    end_long = _long_name(end_bone)

    reverse_chain = [end_long]
    current = end_long
    visited = set()

    while current != start_long:
        if current in visited:
            raise RuntimeError("Cycle detected while resolving the joint hierarchy.")
        visited.add(current)

        parents = cmds.listRelatives(
            current, parent=True, type="joint", fullPath=True
        ) or []
        if not parents:
            raise ValueError(
                "End bone '{}' is not a descendant of start bone '{}'.".format(
                    _short_name(end_long), _short_name(start_long)
                )
            )
        current = parents[0]
        reverse_chain.append(current)

    reverse_chain.reverse()
    return reverse_chain


def _validate_chain_parenting(chain):
    if not chain:
        return False, "empty chain"
    canonical = [_long_name(joint) for joint in chain]
    for index in range(len(canonical) - 1):
        parents = cmds.listRelatives(
            canonical[index + 1], parent=True, type="joint", fullPath=True
        ) or []
        if not parents or parents[0] != canonical[index]:
            return False, "'{}' is not the direct parent of '{}'".format(
                _short_name(canonical[index]), _short_name(canonical[index + 1])
            )
    return True, "OK"


# ---------------------------------------------------------------------------
# Tagging operations
# ---------------------------------------------------------------------------

def tag_chain(chain, module_type, module_name, ik_chain_root=None, fk_chain_root=None):
    """Tag a complete module chain atomically.

    Version 2 stores explicit start/end bones on the module root. Existing
    joints from the same module name are updated; joints belonging to another
    module are rejected to prevent ambiguous ownership.
    """
    if module_type not in MODULE_TYPES:
        raise ValueError(
            "Unknown module_type '{}'. Must be one of {}.".format(
                module_type, MODULE_TYPES
            )
        )
    if not chain:
        raise ValueError("Cannot tag an empty chain.")
    if not module_name:
        raise ValueError("module_name is required.")

    chain = [_long_name(joint) for joint in chain]
    valid_parenting, parenting_message = _validate_chain_parenting(chain)
    if not valid_parenting:
        raise ValueError(parenting_message)

    new_chain_set = set(chain)
    conflicts = []
    for joint in chain:
        existing_name = _get_string(joint, ATTR_MODULE_NAME)
        if existing_name and existing_name != module_name:
            conflicts.append("{} ({})".format(_short_name(joint), existing_name))
    if conflicts:
        raise ValueError(
            "These joints already belong to another module: {}. Untag or edit "
            "that module first.".format(", ".join(conflicts))
        )

    # Remove stale joints when updating an existing module with a shorter or
    # different endpoint range.
    for joint in cmds.ls(type="joint", long=True) or []:
        if _get_string(joint, ATTR_MODULE_NAME) == module_name and joint not in new_chain_set:
            clear_tag(joint)

    count = len(chain)
    for index, joint in enumerate(chain):
        _set_int(joint, ATTR_VERSION, SCHEMA_VERSION)
        _set_string(joint, ATTR_MODULE_TYPE, module_type)
        _set_string(joint, ATTR_MODULE_NAME, module_name)
        _set_int(joint, ATTR_INDEX, index)
        _set_string(joint, ATTR_ROLE, _role_for_index(index, count))

    root_joint = chain[0]
    _set_string(root_joint, ATTR_START_BONE, _short_name(chain[0]))
    _set_string(root_joint, ATTR_END_BONE, _short_name(chain[-1]))

    if module_type == "IKFKSwitch":
        if ik_chain_root:
            _set_string(root_joint, ATTR_IK_CHAIN_ROOT, _short_name(ik_chain_root))
        if fk_chain_root:
            _set_string(root_joint, ATTR_FK_CHAIN_ROOT, _short_name(fk_chain_root))
    else:
        _delete_attr(root_joint, ATTR_IK_CHAIN_ROOT)
        _delete_attr(root_joint, ATTR_FK_CHAIN_ROOT)

    print("[RigTagger] Tagged '{}' ({}) -- {} joint(s): {}".format(
        module_name,
        module_type,
        count,
        [_short_name(joint) for joint in chain],
    ))


def untag_module(module_name):
    joints = [
        joint for joint in (cmds.ls(type="joint", long=True) or [])
        if _get_string(joint, ATTR_MODULE_NAME) == module_name
    ]
    for joint in joints:
        clear_tag(joint)
    print("[RigTagger] Untagged '{}' ({} joint(s)).".format(module_name, len(joints)))


# ---------------------------------------------------------------------------
# Reading tags
# ---------------------------------------------------------------------------

def scene_modules():
    """The modules the tool shows and exports: Kotsudo tags when the scene has
    any, else the setups of a setup rig."""
    tagged = read_all_tagged_modules()
    if tagged or not setup_reader.is_setup_rig():
        return tagged
    return setup_reader.modules_config()


def read_all_tagged_modules():
    """Read v1/v2 tags into the modules_config shape used by the exporter."""
    groups = {}

    for joint in cmds.ls(type="joint") or []:
        module_name = _get_string(joint, ATTR_MODULE_NAME)
        if not module_name:
            continue

        module_type = _get_string(joint, ATTR_MODULE_TYPE)
        index = _get_int(joint, ATTR_INDEX, default=0)
        role = _get_string(joint, ATTR_ROLE, default="")
        version = _get_int(joint, ATTR_VERSION, default=1)

        entry = groups.setdefault(module_name, {
            "module_types": set(),
            "items": [],
            "start_bone": None,
            "end_bone": None,
            "explicit_endpoints": False,
        })
        entry["module_types"].add(module_type)
        entry["items"].append((index, joint, role, version))

        if index == 0:
            start_bone = _get_string(joint, ATTR_START_BONE) or None
            end_bone = _get_string(joint, ATTR_END_BONE) or None
            entry["start_bone"] = start_bone
            entry["end_bone"] = end_bone
            entry["explicit_endpoints"] = bool(start_bone and end_bone)

            if module_type == "IKFKSwitch":
                entry["ik_chain_root"] = _get_string(joint, ATTR_IK_CHAIN_ROOT) or None
                entry["fk_chain_root"] = _get_string(joint, ATTR_FK_CHAIN_ROOT) or None

    modules_config = []
    for module_name, data in groups.items():
        ordered = sorted(data["items"], key=lambda item: item[0])
        chain = [joint for _, joint, _, _ in ordered]
        indices = [index for index, _, _, _ in ordered]
        roles = [role for _, _, role, _ in ordered]
        versions = [version for _, _, _, version in ordered]
        module_types = sorted(item for item in data["module_types"] if item)
        module_type = module_types[0] if module_types else ""

        start_bone = data.get("start_bone") or (chain[0] if chain else "")
        end_bone = data.get("end_bone") or (chain[-1] if chain else "")
        chain_items = [
            {"bone_name": joint, "role": role}
            for joint, role in zip(chain, roles)
        ]

        module_def = {
            "module_type": module_type,
            "module_name": module_name,
            "chain": chain,
            "chain_items": chain_items,
            "start_bone": start_bone,
            "end_bone": end_bone,
            "_explicit_endpoints": data.get("explicit_endpoints", False),
            "_tag_indices": indices,
            "_tag_versions": versions,
            "_module_types": module_types,
        }

        if module_type == "IKFKSwitch":
            module_def["params"] = {
                "ik_chain_root": data.get("ik_chain_root"),
                "fk_chain_root": data.get("fk_chain_root"),
                "blend_node_type": None,
                "blend_node": None,
                "switch_control": None,
                "switch_attr": None,
                "default_value": 0.0,
            }

        modules_config.append(module_def)

    modules_config.sort(key=lambda module: module.get("module_name", "").lower())
    return modules_config


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _worst_status(statuses):
    statuses = list(statuses or [])
    if not statuses:
        return "green"
    return max(statuses, key=lambda status: STATUS_RANK.get(status, 0))


def validate_module(module_def, graph_analysis=None):
    """Return (green/orange/red, message) for one tagged module."""
    issues = []

    def add(status, message):
        issues.append((status, message))

    chain = list(module_def.get("chain", []) or [])
    module_type = module_def.get("module_type", "")
    module_name = module_def.get("module_name", "")

    if not chain:
        add("red", "module has no joints")
        return "red", "module has no joints"

    if module_def.get("source") == "setup_rig":
        missing = [joint for joint in chain if not cmds.objExists(joint)]
        if missing:
            return "red", "setup drives missing joint(s): {}".format(", ".join(_short_name(j) for j in missing))
        setup_type = module_type[len(setup_reader.MODULE_PREFIX):]
        if setup_type in setup_reader.UNREAL_SUPPORTED_TYPES:
            return "green", "read from the setup ({} joint(s))".format(len(chain))
        return "orange", ("read from the setup ({} joint(s)); exported, but the Unreal builder does not "
                          "rebuild '{}' setups yet".format(len(chain), setup_type))

    module_types = module_def.get("_module_types", [])
    if len(module_types) > 1:
        add("red", "inconsistent module types across tagged joints: {}".format(
            ", ".join(module_types)
        ))
    if module_type not in MODULE_TYPES:
        add("red", "unknown module type '{}'".format(module_type))

    indices = module_def.get("_tag_indices", [])
    expected_indices = list(range(len(chain)))
    if indices and indices != expected_indices:
        add("red", "tag indices are not a continuous 0..{} sequence".format(
            max(len(chain) - 1, 0)
        ))

    versions = module_def.get("_tag_versions", [])
    if versions and min(versions) < SCHEMA_VERSION:
        add("orange", "legacy v1 tag; retag to store explicit endpoints")

    if not module_def.get("_explicit_endpoints", False):
        add("orange", "start/end bones are inferred from legacy chain order")

    start_bone = module_def.get("start_bone")
    end_bone = module_def.get("end_bone")
    if start_bone and _short_name(start_bone) != _short_name(chain[0]):
        add("red", "stored start bone does not match chain index 0")
    if end_bone and _short_name(end_bone) != _short_name(chain[-1]):
        add("red", "stored end bone does not match the last chain joint")

    for joint in chain:
        if not cmds.objExists(joint):
            add("red", "joint '{}' no longer exists".format(joint))

    if not any(status == "red" for status, _ in issues):
        valid_parenting, parenting_message = _validate_chain_parenting(chain)
        if not valid_parenting:
            add("red", parenting_message)

    if not any(status == "red" for status, _ in issues):
        if module_type == "IKLimb":
            handle = erm.find_ik_handle_for_start_joint(chain[0])
            if not handle:
                add("red", "no ikHandle starts at '{}'".format(chain[0]))
            else:
                solver = erm._ik_solver_type(handle).lower()
                if "spline" in solver:
                    add("red", "found Spline IK solver instead of IKLimb")
                elif not solver:
                    add("orange", "IK solver type could not be confirmed")

        elif module_type == "SplineIK":
            handle = erm.find_ik_handle_for_start_joint(chain[0])
            if not handle:
                add("red", "no ikHandle starts at '{}'".format(chain[0]))
            elif "spline" not in erm._ik_solver_type(handle).lower():
                add("red", "ikHandle is not using a Spline IK solver")

        elif module_type == "IKFKSwitch":
            params = module_def.get("params") or {}
            roots = []
            for key in ("ik_chain_root", "fk_chain_root"):
                root = params.get(key)
                roots.append(root)
                if not root:
                    add("red", "missing {}".format(key))
                elif not cmds.objExists(root):
                    add("red", "{} '{}' no longer exists".format(key, root))
            if len(roots) == 2 and roots[0] and roots[0] == roots[1]:
                add("red", "IK and FK chain roots cannot be the same joint")

    if graph_analysis:
        for issue in graph_analysis.get("module_issues", {}).get(module_name, []):
            add(issue.get("severity", "orange"), issue.get("message", "module graph issue"))

    if not issues:
        return "green", "All checks passed"

    status = _worst_status([item[0] for item in issues])
    # De-duplicate while keeping the most useful ordering.
    messages = []
    for _, message in issues:
        if message not in messages:
            messages.append(message)
    return status, "; ".join(messages)


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------

def show_rig_tagger_tool(dock=True):
    """Open the Kotsudo window (tagger_window.py); returns it.

    Maya keeps imported modules for the whole session, and a shelf button that
    reloads only this module would leave the exporter and the window on the
    code Maya started with. So the window always opens on the code on disk:
    the dependencies, this module's own names, then the window.
    """
    import importlib
    import sys
    import kotsudo_launcher
    importlib.reload(kotsudo_launcher)
    kotsudo_launcher.reload_dependencies()
    this = sys.modules[__name__]
    this.erm = sys.modules["export_rig_manifest"]
    this.setup_reader = sys.modules["setup_reader"]
    import tagger_window
    importlib.reload(tagger_window)
    return tagger_window.show(dock=dock)


if __name__ == "__main__":
    show_rig_tagger_tool()
