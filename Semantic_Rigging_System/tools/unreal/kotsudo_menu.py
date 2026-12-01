"""The pipeline steps for the Kotsudo window, and how the window is opened.

The steps are run from the Kotsudo window (kotsudo_window.py), a dockable
editor tab. This file adds what opens it:

    a "Kotsudo" button in the Level Editor toolbar
    Kotsudo (main menu bar)
      Open the Kotsudo window
      Open the animation plan

``run(step_id, ask=False, **settings)`` runs a step's run_*.py script with the
given settings (the constants at the top of the script); ``ask=True`` shows
the step's options in a dialog first. Results go to the Output Log; errors
also show in a message box. The scripts stay usable on their own (File >
Execute Python Script, or VS Code).

The earlier retake methods (M1 full bake, M2 FK layer, M3 retake window) and
their compare tool are archived in archive/retake_methods.

Set up once: add this file's folder to the editor's Python path and call
``register()`` at startup, e.g. a project ``Content/Python/init_unreal.py``:

    import sys
    sys.path.append(r"E:/Kotsudo/Semantic_Rigging_System/tools/unreal")
    import kotsudo_menu
    kotsudo_menu.register()

and, a few editor frames later, ``kotsudo_window.rebuild_if_open()`` (a tab
restored by the editor layout comes back empty).
"""

import importlib.util
import os
import traceback

import unreal

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MENU_OWNER = "Kotsudo"
DOCS = os.path.join(PROJECT_ROOT, "docs", "animation-export.md")


# ---------------------------------------------------------------------------
# Steps: script, label, tooltip, options (attribute, kind, default, label)
#   kind: "bool", or "clips" (comma-separated names -> list or None)
# ---------------------------------------------------------------------------

STEPS = {
    "build_rig": {
        "script": "run_rig_builder.py",
        "label": "Build Control Rig...",
        "tip": "Rebuild the open Control Rig from the manifest in its Skeletal Mesh (open the Control Rig first).",
        "options": [
            ("RUN_POSE_CHECK", "bool", True, "Run the pose check after the build"),
            ("APPLY_MATERIALS", "bool", True, "Colour the mesh with the Maya materials"),
        ],
    },
    "pose_check": {
        "script": "run_pose_harness.py",
        "label": "Pose check...",
        "tip": "Compare the open Control Rig with the Maya poses file, pose by pose.",
        "options": [],
    },
    "key_copy": {
        "script": "run_anim_keys.py",
        "label": "1. Retake sequences from Maya keys...",
        "tip": "Put each clip's own Maya keys on the Kotsudo Control Rig (from the .anim.json, no FBX), "
               "with an empty Animator layer on top for retakes. Checks every channel and every bone against "
               "Maya. Open the Kotsudo Control Rig first.",
        "options": [
            ("CLIP_NAMES", "clips", "", "Clips (comma separated, empty = all)"),
            ("ADD_ANIMATOR_LAYER", "bool", True, "Add the Animator layer"),
            ("CHECK", "bool", True, "Check against Maya's joints"),
        ],
    },
    "final_export": {
        "script": "run_anim_export.py",
        "label": "2. Bake retakes to Anim Sequences (optional)...",
        "tip": "Turn each retake sequence into a plain Anim Sequence inside the project (Final folder). Only "
               "needed to use a retake outside Sequencer (Animation Blueprint, Montage...). With Maya's baked "
               "clip imported it is Maya's bake plus the Animator layer, exact.",
        "options": [
            ("CLIP_NAMES", "clips", "", "Clips (comma separated, empty = all)"),
            ("CHECK", "bool", True, "Check the result against Maya's joints"),
        ],
    },
    "import_clips": {
        "script": "run_anim_import.py",
        "label": "Import Maya's baked clips (optional)...",
        "tip": "Import every <rig>.<clip>.anim.fbx exported from Maya as an Anim Sequence and check it "
               "against Maya's joints. Not needed for retakes: it gives the final export Maya's exact bake "
               "as its base.",
        "options": [
            ("ALL_CLIPS", "bool", True, "Every clip next to the rig FBX"),
        ],
    },
}

# Options that map onto one script setting in another form.
_DERIVED = {}


# ---------------------------------------------------------------------------
# Options windows
# ---------------------------------------------------------------------------

_OPTION_CLASSES = {}
_OPTION_OBJECTS = {}


def _options_class(step_id):
    """A UObject class with one property per option, shown in the window."""
    if step_id in _OPTION_CLASSES:
        return _OPTION_CLASSES[step_id]
    attributes = {}
    for attribute, kind, _default, label in STEPS[step_id]["options"]:
        prop_type = {"bool": bool, "int": int}.get(kind, str)
        attributes[attribute.lower()] = unreal.uproperty(prop_type, meta={"DisplayName": label})
    name = "KotsudoOptionsV2_" + "".join(part.title() for part in step_id.split("_"))
    cls = unreal.uclass()(type(name, (unreal.Object,), attributes))
    _OPTION_CLASSES[step_id] = cls
    return cls


def _options_object(step_id):
    """The step's options, remembered between runs in this editor session."""
    if step_id not in _OPTION_OBJECTS:
        obj = unreal.new_object(_options_class(step_id))
        for attribute, _kind, default, _label in STEPS[step_id]["options"]:
            obj.set_editor_property(attribute.lower(), default)
        _OPTION_OBJECTS[step_id] = obj
    return _OPTION_OBJECTS[step_id]


def _ask(step_id):
    """Show the options window. Returns {SCRIPT_CONSTANT: value} or None (cancelled)."""
    step = STEPS[step_id]
    if not step["options"]:
        return {}
    obj = _options_object(step_id)
    options = unreal.EditorDialogLibraryObjectDetailsViewOptions()
    for prop, value in (("show_object_name", False), ("allow_search", False)):
        try:
            options.set_editor_property(prop, value)
        except Exception:
            pass
    title = "Kotsudo: " + step["label"].rstrip(".")
    if not unreal.EditorDialog.show_object_details_view(title, obj, options):
        return None
    values = {}
    for attribute, kind, _default, _label in step["options"]:
        value = obj.get_editor_property(attribute.lower())
        if kind == "clips":
            names = [n.strip() for n in str(value).replace(";", ",").split(",") if n.strip()]
            value = names or None
        values[attribute] = value
    if step_id in _DERIVED:
        values.update(_DERIVED[step_id](values))
    return values


# ---------------------------------------------------------------------------
# Running a step
# ---------------------------------------------------------------------------

def _load_script(file_name):
    """A fresh copy of the run_*.py script (so edits on disk are picked up)."""
    path = os.path.join(PROJECT_ROOT, file_name)
    module_name = "kotsudo_" + os.path.splitext(file_name)[0]
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(step_id, ask=True, **overrides):
    """Run one step: options window (if ``ask``), then the script's main()."""
    step = STEPS[step_id]
    values = _ask(step_id) if ask else {}
    if values is None:
        return False
    values.update(overrides)
    try:
        module = _load_script(step["script"])
        for constant, value in values.items():
            setattr(module, constant, value)
        unreal.log(f"[Kotsudo] {step['label'].rstrip('.')}: {values or 'default settings'}")
        module.main()
        return True
    except Exception as exc:
        unreal.log_error(f"[Kotsudo] {step['label'].rstrip('.')} failed:\n{traceback.format_exc()}")
        unreal.EditorDialog.show_message(
            "Kotsudo", f"{step['label'].rstrip('.')} failed:\n\n{exc}\n\nDetails in the Output Log.",
            unreal.AppMsgType.OK)
        return False


def open_docs():
    os.startfile(DOCS)  # noqa: S606 -- opens the plan in the default viewer


# ---------------------------------------------------------------------------
# The menu
# ---------------------------------------------------------------------------

def _entry(menu, section, name, label, tip, command, enabled=True):
    entry = unreal.ToolMenuEntry(name=name, type=unreal.MultiBlockType.MENU_ENTRY)
    entry.set_label(label)
    entry.set_tool_tip(tip)
    if enabled:
        entry.set_string_command(unreal.ToolMenuStringCommandType.PYTHON, "", command)
    else:
        entry.set_string_command(unreal.ToolMenuStringCommandType.PYTHON, "",
                                 "import unreal; unreal.log('[Kotsudo] Not built yet.')")
    menu.add_menu_entry(section, entry)


def open_window():
    """Open the Kotsudo window (a fresh copy of its code)."""
    import importlib
    import kotsudo_window
    importlib.reload(kotsudo_window)
    return kotsudo_window.open_window()


_OPEN = "import kotsudo_menu; kotsudo_menu.open_window()"


def register():
    """Add (or rebuild) the Kotsudo menu and toolbar button."""
    menus = unreal.ToolMenus.get()
    main_menu = menus.find_menu("LevelEditor.MainMenu")
    if main_menu is None:
        unreal.log_warning("[Kotsudo] No main menu to add to.")
        return None
    menus.unregister_owner_by_name(MENU_OWNER)
    kotsudo = main_menu.add_sub_menu(MENU_OWNER, "", "Kotsudo", "Kotsudo", "Maya rig and animation to Control Rig")
    kotsudo.add_section("Kotsudo", "Kotsudo")
    _entry(kotsudo, "Kotsudo", "Kotsudo_window", "Open the Kotsudo window",
           "Build the Control Rig, check it, and make retake sequences from Maya's clips, in one window.", _OPEN)
    _entry(kotsudo, "Kotsudo", "Kotsudo_docs", "Open the animation plan",
           "docs/animation-export.md", "import kotsudo_menu; kotsudo_menu.open_docs()")

    toolbar = menus.extend_menu("LevelEditor.LevelEditorToolBar.User")
    entry = unreal.ToolMenuEntry(name="Kotsudo_toolbar", type=unreal.MultiBlockType.TOOL_BAR_BUTTON)
    entry.set_label("Kotsudo")
    entry.set_tool_tip("Open the Kotsudo window")
    try:
        entry.set_icon("EditorStyle", "ClassIcon.ControlRigBlueprint")
    except Exception:
        pass
    entry.set_string_command(unreal.ToolMenuStringCommandType.PYTHON, "", _OPEN)
    toolbar.add_menu_entry("Kotsudo", entry)
    menus.refresh_all_widgets()
    unreal.log("[Kotsudo] Kotsudo window: toolbar button and Kotsudo > Open the Kotsudo window.")
    return kotsudo
