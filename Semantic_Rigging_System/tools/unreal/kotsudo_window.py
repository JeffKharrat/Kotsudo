"""The Kotsudo window in Unreal: the whole pipeline in one dockable editor tab.

    header          the rig (its Control Rig, its files), one summary light
    1 Rig           build the Control Rig from the manifest, run the pose check,
                    the last verdict and its report
    2 Animation     every clip exported from Maya with its state (sequence built?
                    checked against Maya?); tick clips and build their retake
                    sequences, bake them to Anim Sequences, or import Maya's
                    baked FBX; open a clip's sequence in Sequencer
    status line     what the last action did

Each action runs the same run_*.py script as before (kotsudo_menu.run), with
the window's settings instead of an options dialog.

How it is made: an Editor Utility Widget asset (/Game/RigBuilder/Tools/
EUW_Kotsudo) whose widget tree is a single empty vertical box. Python opens it
as an editor tab and builds everything inside at runtime (text, buttons,
checkboxes); clicks call Python. Nothing to author in the UMG designer, and
the layout lives in this file. Rebuilt every time it opens, and after each
action.
"""

import glob
import json
import os
import re
import sys
import time
import types

import unreal

import kotsudo_menu

PROJECT_ROOT = kotsudo_menu.PROJECT_ROOT
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

ASSET_FOLDER = "/Game/RigBuilder/Tools"
ASSET_NAME = "EUW_Kotsudo"
ASSET_PATH = f"{ASSET_FOLDER}/{ASSET_NAME}"
ROOT_NAME = "KotsudoRoot"
SETTINGS_FILE = os.path.join(unreal.Paths.project_saved_dir(), "Kotsudo", "window.json")

# Survives reloads of this module: the actions the widgets call, the
# handler objects that carry the calls, and the window's settings.
STATE = sys.modules.setdefault("_kotsudo_window_state", types.ModuleType("_kotsudo_window_state"))
if not hasattr(STATE, "actions"):
    STATE.actions = {}            # key -> Python callable
    STATE.handlers = []           # the handler objects of the widgets on screen (kept alive here)
    STATE.page = 0
    STATE.checked = None          # clip names ticked in the Animation tab (None = all)
    STATE.status = ("", "gray")
    STATE.clip_cache = {}

# A widget event can't hold a plain Python function across editor frames (it
# is dropped at the next garbage collection), so each button or checkbox calls
# a small Unreal object by function name; the object looks its action up.
if not hasattr(STATE, "Handler"):
    @unreal.uclass()
    class KotsudoWidgetHandler(unreal.Object):
        key = unreal.uproperty(str)

        @unreal.ufunction()
        def clicked(self):
            STATE.dispatch(self.key)

        @unreal.ufunction(params=[bool])
        def toggled(self, state):
            STATE.dispatch(self.key, bool(state))

    STATE.Handler = KotsudoWidgetHandler


def _dispatch(key, *args):
    action = STATE.actions.get(key)
    if action is None:
        return
    try:
        action(*args)
    except Exception as exc:
        set_status(f"That didn't work: {exc}", "red")
        unreal.log_error(f"[Kotsudo] {key} failed: {exc}")


STATE.dispatch = _dispatch

COLORS = {
    "green": (0.25, 0.75, 0.32), "orange": (1.0, 0.62, 0.18), "red": (0.95, 0.28, 0.3),
    "gray": (0.45, 0.45, 0.45), "text": (0.9, 0.9, 0.9), "muted": (0.55, 0.55, 0.55),
    "accent": (0.1, 0.42, 0.85), "panel": (0.03, 0.03, 0.03), "tab": (0.08, 0.08, 0.08),
}


def _log(message):
    unreal.log(f"[Kotsudo] {message}")


def _color(name, alpha=1.0):
    r, g, b = COLORS[name]
    return unreal.LinearColor(r, g, b, alpha)


def _when(mtime):
    stamp = time.localtime(mtime)
    if time.strftime("%Y-%m-%d", stamp) == time.strftime("%Y-%m-%d"):
        return time.strftime("%H:%M", stamp)
    return time.strftime("%Y-%m-%d %H:%M", stamp)


# ---------------------------------------------------------------------------
# Settings (the chosen Control Rig, the build and clip options)
# ---------------------------------------------------------------------------

DEFAULTS = {"rig_path": "", "seen_open": "", "run_pose_check": True, "apply_materials": True, "add_layer": True,
            "check_clips": True}


def settings():
    if not hasattr(STATE, "settings"):
        STATE.settings = dict(DEFAULTS)
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as handle:
                STATE.settings.update(json.load(handle))
        except Exception:
            pass
    return STATE.settings


def save_settings():
    try:
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        with open(SETTINGS_FILE, "w", encoding="utf-8") as handle:
            json.dump(settings(), handle, indent=1)
    except Exception as exc:
        unreal.log_warning(f"[Kotsudo] Settings not saved: {exc}")


def _set(key, value):
    settings()[key] = value
    save_settings()


# ---------------------------------------------------------------------------
# What the window shows: the rig, its files, its clips
# ---------------------------------------------------------------------------

def _open_rig_path():
    rigs = unreal.ControlRigBlueprint.get_currently_open_rig_blueprints() or []
    return rigs[0].get_path_name().split(".")[0] if rigs else ""


def kotsudo_rigs():
    """Control Rigs whose preview mesh was exported by Kotsudo (a manifest on it)."""
    stamp = time.time()
    cached = getattr(STATE, "rig_list", None)
    if cached and stamp - cached[0] < 30:
        return cached[1]
    from rig_builder.metadata_reader import get_asset_metadata, read_manifest_document
    registry = unreal.AssetRegistryHelpers.get_asset_registry()
    meshes = {}
    for data in registry.get_assets_by_class(unreal.TopLevelAssetPath("/Script/Engine", "SkeletalMesh")):
        package = str(data.package_name)
        if not package.startswith("/Game/"):
            continue
        try:
            mesh = data.get_asset()
            metadata = dict(get_asset_metadata(mesh))
            metadata.update(get_asset_metadata(mesh.get_editor_property("skeleton")))
            if read_manifest_document(metadata) is not None:
                meshes[package] = True
        except Exception:
            continue
    rigs = []
    for data in registry.get_assets_by_class(
            unreal.TopLevelAssetPath("/Script/ControlRigDeveloper", "ControlRigBlueprint")):
        package = str(data.package_name)
        if not package.startswith("/Game/") or "/Rigs/CR_" in package:
            continue
        mesh = data.get_asset().get_preview_mesh()
        if mesh is not None and mesh.get_path_name().split(".")[0] in meshes:
            rigs.append(package)
    rigs.sort(key=lambda package: -(_asset_time(package) or 0.0))       # newest first
    STATE.rig_list = (stamp, rigs)
    return STATE.rig_list[1]


def follow_open_rig():
    """Switch to a Control Rig just opened in the editor. True when it changed.
    Only a newly opened one counts, so a rig picked in the list stays."""
    current = _open_rig_path()
    if current == settings().get("seen_open"):
        return False
    _set("seen_open", current)
    if not current or current == settings().get("rig_path"):
        return False
    _set("rig_path", current)
    STATE.rig_list = None
    STATE.checked = None
    return True


def _signature():
    """What the window shows, cheaply: the rig and its clip files."""
    folder = getattr(STATE, "folder", "")
    files = sorted((p, os.path.getmtime(p)) for p in glob.glob(os.path.join(folder, "*.anim.json"))) if folder else []
    return settings().get("rig_path"), files


def _tick(delta):
    """Once a second: follow the open Control Rig and new clips."""
    STATE.wait = getattr(STATE, "wait", 0.0) + delta
    if STATE.wait < 1.0:
        return
    STATE.wait = 0.0
    try:
        changed = follow_open_rig()
        signature = _signature()
        if changed or signature != getattr(STATE, "signature", signature):
            rebuild()
    except Exception as exc:
        unreal.log_warning(f"[Kotsudo] Window refresh stopped: {exc}")
        unreal.unregister_slate_post_tick_callback(STATE.tick)
        STATE.tick = None


def _start_tick():
    if getattr(STATE, "tick", None) is not None:
        unreal.unregister_slate_post_tick_callback(STATE.tick)
    STATE.tick = unreal.register_slate_post_tick_callback(_tick)


def rig_info():
    """{"path", "blueprint", "mesh", "name", "folder"} of the chosen Control Rig
    (the saved one, else the one open in the editor)."""
    path = settings().get("rig_path") or _open_rig_path()
    if path and not unreal.EditorAssetLibrary.does_asset_exist(path):
        path = _open_rig_path()         # the saved rig was deleted or moved
    info = {"path": path, "blueprint": None, "mesh": None, "name": "", "folder": ""}
    if not path or not unreal.EditorAssetLibrary.does_asset_exist(path):
        return info
    blueprint = unreal.EditorAssetLibrary.load_asset(path)
    info["blueprint"] = blueprint
    mesh = blueprint.get_preview_mesh() if blueprint else None
    if mesh is None:
        return info
    info["mesh"] = mesh
    info["name"] = mesh.get_name()
    try:
        from rig_builder import control_shapes
        skeleton = mesh.get_editor_property("skeleton")
        for directory in control_shapes._search_directories([mesh, skeleton]):
            if directory and os.path.isdir(directory) and glob.glob(os.path.join(directory, "*.fbx")):
                info["folder"] = directory
                break
    except Exception as exc:
        unreal.log_warning(f"[Kotsudo] Could not find the rig's folder: {exc}")
    return info


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def pose_report(info):
    """(verdict, mtime, html path, stale) of the rig's last pose check, or None."""
    folder, name = info["folder"], info["name"]
    if not folder:
        return None
    path = os.path.join(folder, f"{name}.harness_report.json")
    if not os.path.isfile(path):
        found = sorted(glob.glob(os.path.join(folder, "*.harness_report.json")), key=os.path.getmtime)
        if not found:
            return None
        path = found[-1]
    report = _read_json(path) or {}
    fbx = path.replace(".harness_report.json", ".fbx")
    stale = os.path.isfile(fbx) and os.path.getmtime(fbx) > os.path.getmtime(path)
    html = path.replace(".json", ".html")
    return report.get("verdict", "?"), os.path.getmtime(path), html if os.path.isfile(html) else path, stale


def _asset_time(asset_path):
    """When an asset's file was last saved, or None."""
    if not unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        return None
    relative = asset_path[len("/Game/"):] + ".uasset"
    path = os.path.join(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_content_dir()), relative)
    return os.path.getmtime(path) if os.path.isfile(path) else 0.0


def short_verdict(verdict):
    """'T1, 0.006 cm' from an animation check's verdict line."""
    match = re.search(r"\):\s*(.*?) -- worst ([\d.]+) cm", verdict or "")
    return "{}, {:.3f} cm".format(match.group(1), float(match.group(2))) if match else (verdict or "")


def _worst_cm(verdict):
    match = re.search(r"worst ([\d.]+) cm", verdict or "")
    return float(match.group(1)) if match else 0.0


def pose_status(verdict):
    """(status, short text) of a pose-check verdict: green when every module is within T1."""
    match = re.search(r"(\d+)/(\d+) module\(s\) within T1", verdict or "")
    if not match:
        return _verdict_status(verdict), verdict or ""
    within, total = int(match.group(1)), int(match.group(2))
    if within == total:
        return "green", f"all {total} modules within T1"
    return "orange", f"{total - within} of {total} modules above T1"


def _verdict_status(verdict):
    if not verdict:
        return "gray"
    if "above T1" in verdict:
        return "orange"
    return "green" if ("T0" in verdict or "T1" in verdict) else "orange"


def clips(info):
    """[{name, json, frames, keys, sequence, built, check, check_status, final, baked}] next to the rig FBX."""
    from rig_builder import anim_paths
    folder, rig = info["folder"], info["name"]
    if not folder:
        return []
    out = []
    for path in sorted(glob.glob(os.path.join(folder, "*.anim.json"))):
        mtime = os.path.getmtime(path)
        cached = STATE.clip_cache.get(path)
        if not cached or cached[0] != mtime:
            document = _read_json(path) or {}
            timing = document.get("time") or {}
            keys = sum(len(record.get("keys") or [])
                       for control in (document.get("controls") or {}).values()
                       for record in (control.get("channels") or {}).values())
            cached = (mtime, {"clip": document.get("clip"), "rig": document.get("rig_name"),
                              "start": timing.get("start"), "end": timing.get("end"), "keys": keys})
            STATE.clip_cache[path] = cached
        data = cached[1]
        if not data.get("clip") or (data.get("rig") and rig and data["rig"] != rig):
            continue
        name = data["clip"]
        sequence = anim_paths.sequence(rig, name, "keys")
        built = _asset_time(sequence)
        check_path = path.replace(".anim.json", ".keys_check.json")
        check = (_read_json(check_path) or {}).get("verdict") if os.path.isfile(check_path) else None
        check_stale = bool(check) and built is not None and os.path.getmtime(check_path) + 120 < built
        out.append({
            "name": name, "json": path, "keys": data["keys"],
            "frames": "{:g}–{:g}".format(data["start"], data["end"]) if data.get("start") is not None else "?",
            "sequence": sequence, "built": built, "exported": mtime,
            "check": check, "check_status": _verdict_status(check) if not check_stale else "gray",
            "final": _asset_time(anim_paths.final(rig, name, "keys")),
            "baked": _asset_time(anim_paths.baked(rig, name)),
        })
    return out


# ---------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------

class UI:
    """Small helpers to build widgets inside one widget tree."""

    def __init__(self, outer):
        self.outer = outer

    def _new(self, cls):
        return unreal.new_object(cls, outer=self.outer)

    def text(self, value, size=9, color="text", bold=False, wrap=False):
        block = self._new(unreal.TextBlock)
        block.set_text(str(value))
        font = block.get_editor_property("font")
        font.size = size
        if bold:
            font.typeface_font_name = "Bold"
        block.set_editor_property("font", font)
        block.set_color_and_opacity(unreal.SlateColor(_color(color)))
        if wrap:
            block.set_auto_wrap_text(True)
        return block

    def button(self, label, callback, tip="", primary=False, active=None, size=9):
        button = self._new(unreal.Button)
        button.add_child(self.text(label, size=size, bold=primary or bool(active)))
        if primary:
            button.set_background_color(_color("accent"))
        elif active is not None:
            button.set_background_color(_color("accent") if active else _color("tab"))
        if tip:
            button.set_tool_tip_text(tip)

        button.on_clicked.add_function(self._handler(callback), "clicked")
        return button

    def _handler(self, action):
        key = "w{}".format(len(STATE.actions))
        STATE.actions[key] = action
        handler = STATE.Handler()
        handler.set_editor_property("key", key)
        STATE.handlers.append(handler)
        return handler

    def checkbox(self, label, checked, callback, tip=""):
        row = self._new(unreal.HorizontalBox)
        box = self._new(unreal.CheckBox)
        box.set_is_checked(bool(checked))

        box.on_check_state_changed.add_function(self._handler(callback), "toggled")
        if tip:
            box.set_tool_tip_text(tip)
        self.add(row, box)
        if label:
            self.add(row, self.text(label), padding=(4, 1, 10, 0), valign="center")
        return row

    def sized(self, child, width):
        box = self._new(unreal.SizeBox)
        box.set_width_override(width)
        box.add_child(child)
        return box

    def panel(self, child, color="panel", padding=(8, 6, 8, 6)):
        border = self._new(unreal.Border)
        border.set_brush_color(_color(color))
        border.set_padding(unreal.Margin(*padding))
        border.add_child(child)
        return border

    def vbox(self):
        return self._new(unreal.VerticalBox)

    def hbox(self):
        return self._new(unreal.HorizontalBox)

    def add(self, parent, child, padding=(0, 0, 0, 0), fill=False, valign=None, halign=None):
        slot = parent.add_child(child)
        if hasattr(slot, "set_padding"):
            slot.set_padding(unreal.Margin(*padding))
        if fill and hasattr(slot, "set_size"):
            slot.set_size(unreal.SlateChildSize(1.0, unreal.SlateSizeRule.FILL))
        if valign and hasattr(slot, "set_vertical_alignment"):
            slot.set_vertical_alignment(getattr(unreal.VerticalAlignment, "V_ALIGN_" + valign.upper()))
        if halign and hasattr(slot, "set_horizontal_alignment"):
            slot.set_horizontal_alignment(getattr(unreal.HorizontalAlignment, "H_ALIGN_" + halign.upper()))
        return child

    def spacer(self, parent):
        return self.add(parent, self._new(unreal.Spacer), fill=True)


# ---------------------------------------------------------------------------
# The editor tab
# ---------------------------------------------------------------------------

def ensure_asset():
    """The Editor Utility Widget the window lives in (made once)."""
    library = unreal.EditorAssetLibrary
    if library.does_asset_exist(ASSET_PATH):
        blueprint = library.load_asset(ASSET_PATH)
    else:
        library.make_directory(ASSET_FOLDER)
        blueprint = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            ASSET_NAME, ASSET_FOLDER, unreal.EditorUtilityWidgetBlueprint,
            unreal.EditorUtilityWidgetBlueprintFactory())
    if unreal.EditorUtilityLibrary.find_source_widget_by_name(blueprint, ROOT_NAME) is None:
        unreal.EditorUtilityLibrary.add_source_widget(blueprint, unreal.VerticalBox, ROOT_NAME, "None")
        unreal.BlueprintEditorLibrary.compile_blueprint(blueprint)
        library.save_loaded_asset(blueprint, False)
    return blueprint


def _root_of(widget):
    marker = ":{}.".format(widget.get_name())
    for obj in unreal.ObjectIterator(unreal.VerticalBox):
        if obj.get_name() == ROOT_NAME and marker in obj.get_path_name():
            return obj
    return None


def open_window():
    """Open (or bring forward) the Kotsudo tab and build its contents."""
    blueprint = ensure_asset()
    subsystem = unreal.get_editor_subsystem(unreal.EditorUtilitySubsystem)
    widget = subsystem.spawn_and_register_tab(blueprint)
    STATE.widget = widget
    STATE.rig_list = None
    follow_open_rig()
    rebuild()
    _start_tick()
    return widget


def rebuild():
    widget = getattr(STATE, "widget", None)
    root = _root_of(widget) if widget is not None else None
    if root is None:
        return
    root.clear_children()
    STATE.actions = {}
    STATE.handlers = []
    ui = UI(root.get_outer())
    try:
        _build(ui, root)
    except Exception as exc:
        ui.add(root, ui.text(f"The window could not be drawn: {exc}", color="red", wrap=True), padding=(8, 8, 8, 8))
        unreal.log_error(f"[Kotsudo] Window build failed: {exc}")


def rebuild_if_open():
    """At editor start: a Kotsudo tab restored by the layout comes back empty; fill it."""
    tab_id = f"{ASSET_PATH}.{ASSET_NAME}_ActiveTab"
    subsystem = unreal.get_editor_subsystem(unreal.EditorUtilitySubsystem)
    try:
        if unreal.EditorAssetLibrary.does_asset_exist(ASSET_PATH) and subsystem.does_tab_exist(tab_id):
            open_window()
    except Exception as exc:
        unreal.log_warning(f"[Kotsudo] Could not restore the window: {exc}")


def set_status(message, status="gray"):
    STATE.status = (message, status)
    _log(message)
    rebuild()


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

def _build(ui, root):
    info = rig_info()
    STATE.folder = info["folder"]
    STATE.signature = _signature()
    report = pose_report(info) if info["mesh"] else None
    clip_rows = clips(info) if info["mesh"] else []

    # --- header ---------------------------------------------------------
    header = ui.vbox()
    top = ui.hbox()
    ui.add(top, ui.text("Kotsudo", size=13, bold=True), valign="center")
    ui.add(top, ui.text(info["name"] or "no rig chosen", size=13, color="muted"), padding=(10, 0, 0, 0),
           valign="center")
    ui.spacer(top)
    light, light_status = _summary(info, report, clip_rows)
    ui.add(top, ui.text("●  " + light, size=10, color=light_status, bold=True), valign="center")
    ui.add(header, top)
    rig_row = ui.hbox()
    ui.add(rig_row, ui.text("Control Rig  ", color="muted"), valign="center")
    ui.add(rig_row, ui.text(info["path"] or "none: open the rig's Control Rig, then click Use open", wrap=True),
           fill=True, valign="center")
    ui.add(rig_row, ui.button("Use open Control Rig", _use_open_rig,
                              "Work on the Control Rig open in the editor (remembered)."), padding=(6, 0, 0, 0))
    ui.add(rig_row, ui.button("Open", _open_rig_editor, "Open the Control Rig editor."), padding=(4, 0, 0, 0))
    ui.add(header, rig_row, padding=(0, 6, 0, 0))
    others = [r for r in kotsudo_rigs() if r != info["path"]]
    if others:
        row = ui.hbox()
        ui.add(row, ui.text("Other rigs  ", color="muted"), valign="center")
        for path in others[:6]:
            ui.add(row, ui.button(path.split("/")[-1], lambda p=path: _pick_rig(p), path), padding=(0, 0, 4, 0))
        ui.add(header, row, padding=(0, 4, 0, 0))
    if info["folder"]:
        ui.add(header, ui.text("Files  " + info["folder"], color="muted"), padding=(0, 4, 0, 0))
    ui.add(root, ui.panel(header, padding=(10, 8, 10, 8)), padding=(6, 6, 6, 4))

    # --- tabs -----------------------------------------------------------
    tabs = ui.hbox()
    for index, label in enumerate(("1  Rig", "2  Animation")):
        ui.add(tabs, ui.button(label, lambda i=index: _show_page(i), active=STATE.page == index, size=10),
               padding=(0, 0, 4, 0))
    ui.add(root, tabs, padding=(6, 2, 6, 0))

    page = ui.vbox()
    if not info["mesh"]:
        ui.add(page, ui.text("Choose the rig: open its Control Rig in the editor, then click Use open Control Rig. "
                             "Build a new one from a Maya FBX with the Rig tab once it's chosen.",
                             color="muted", wrap=True), padding=(4, 8, 4, 8))
    elif STATE.page == 0:
        _rig_page(ui, page, info, report)
    else:
        _animation_page(ui, page, info, clip_rows)
    ui.add(root, ui.panel(page, color="tab", padding=(10, 8, 10, 8)), padding=(6, 0, 6, 4), fill=True)

    # --- status line ----------------------------------------------------
    message, status = STATE.status
    ui.add(root, ui.text(message or "Ready.", color=status if message else "muted", wrap=True),
           padding=(10, 0, 10, 8))


def _summary(info, report, clip_rows):
    if not info["mesh"]:
        return "No rig", "gray"
    problems = []
    if report is None:
        problems.append("pose check not run")
    elif pose_status(report[0])[0] != "green":
        problems.append("pose check: " + pose_status(report[0])[1])
    elif report[3]:
        problems.append("pose check older than the FBX")
    not_built = sum(1 for c in clip_rows if c["built"] is None)
    off = sum(1 for c in clip_rows if c["check_status"] == "orange")
    if not_built:
        problems.append(f"{not_built} clip(s) not built")
    if off:
        problems.append(f"{off} clip(s) off Maya")
    if not problems:
        return "All up to date", "green"
    return ", ".join(problems), "orange"


def _section(ui, parent, title, note=""):
    row = ui.hbox()
    ui.add(row, ui.text(title, size=11, bold=True), valign="center")
    if note:
        ui.add(row, ui.text(note, color="muted"), padding=(10, 0, 0, 0), valign="center")
    ui.add(parent, row, padding=(0, 10, 0, 4))


def _rig_page(ui, page, info, report):
    s = settings()
    _section(ui, page, "Build the Control Rig", "from the manifest inside the rig's Skeletal Mesh")
    options = ui.hbox()
    ui.add(options, ui.checkbox("Run the pose check after", s["run_pose_check"],
                                lambda v: _set("run_pose_check", v)))
    ui.add(options, ui.checkbox("Colour the mesh with Maya's materials", s["apply_materials"],
                                lambda v: _set("apply_materials", v)))
    ui.spacer(options)
    ui.add(options, ui.button("Build Control Rig", _build_rig, "Rebuild the Control Rig's graph and controls "
                              "from the manifest (a few minutes on a big rig).", primary=True))
    ui.add(page, options)

    _section(ui, page, "Pose check", "the rig against every Maya test pose")
    row = ui.hbox()
    if report:
        verdict, mtime, html, stale = report
        status = pose_status(verdict)[0]
        text = f"{_when(mtime)}:  {verdict}" + ("   (older than the FBX: run it again)" if stale else "")
        ui.add(row, ui.text("●", color=status if not stale else "orange"), padding=(0, 0, 6, 0))
        ui.add(row, ui.text(text, wrap=True), fill=True)
        ui.add(row, ui.button("Open report", lambda: _open_file(html)), padding=(6, 0, 0, 0))
    else:
        ui.add(row, ui.text("Not run yet for this rig.", color="muted"), fill=True)
    ui.add(row, ui.button("Run pose check", _run_pose_check), padding=(6, 0, 0, 0))
    ui.add(page, row)
    ui.spacer(page)
    ui.add(page, ui.text("Steps in order: export from Maya (Kotsudo window in Maya) → Build Control Rig → "
                         "Pose check → Animation tab.", color="muted", wrap=True))


CLIP_COLUMNS = (("Clip", 150), ("Frames", 70), ("Maya keys", 70), ("Retake sequence", 150), ("Check vs Maya", 230))


def _animation_page(ui, page, info, clip_rows):
    s = settings()
    checked = _checked_clips(clip_rows)
    _section(ui, page, "Clips exported from Maya", f"{len(clip_rows)} next to the rig FBX")
    if not clip_rows:
        ui.add(page, ui.text("No clip yet. Export one from Maya (Kotsudo window, tab 4 Animation); it lands next "
                             "to the rig FBX.", color="muted", wrap=True))
        return
    head = ui.hbox()
    ui.add(head, ui.checkbox("", len(checked) == len(clip_rows), lambda v: _check_all(clip_rows, v),
                             "Tick or untick every clip."), padding=(0, 0, 2, 0))
    for title, width in CLIP_COLUMNS:
        ui.add(head, ui.sized(ui.text(title, color="muted", bold=True), width))
    ui.add(page, head, padding=(4, 0, 0, 2))

    scroll = ui._new(unreal.ScrollBox)
    for clip in clip_rows:
        row = ui.hbox()
        name = clip["name"]
        ui.add(row, ui.checkbox("", name in checked, lambda v, n=name: _check_clip(clip_rows, n, v)),
               padding=(0, 0, 2, 0), valign="center")
        ui.add(row, ui.sized(ui.text(name), CLIP_COLUMNS[0][1]), valign="center")
        ui.add(row, ui.sized(ui.text(clip["frames"]), CLIP_COLUMNS[1][1]), valign="center")
        ui.add(row, ui.sized(ui.text(clip["keys"]), CLIP_COLUMNS[2][1]), valign="center")
        if clip["built"] is None:
            built, color = "not built", "muted"
        elif clip["built"] and clip["built"] + 60 < clip["exported"]:
            built, color = f"built {_when(clip['built'])}: clip re-exported since", "orange"
        else:
            built, color = f"built {_when(clip['built'])}" if clip["built"] else "built", "text"
        ui.add(row, ui.sized(ui.text(built, color=color), CLIP_COLUMNS[3][1]), valign="center")
        check = short_verdict(clip["check"]) if clip["check"] else "not checked"
        if clip["check"] and clip["check_status"] == "gray":
            check += " (older build)"
        ui.add(row, ui.sized(ui.text(check, color=clip["check_status"] if clip["check"] else "muted"),
                             CLIP_COLUMNS[4][1]), valign="center")
        if clip["built"] is not None:
            ui.add(row, ui.button("Open", lambda c=clip: _open_sequence(c["sequence"]),
                                  "Open the retake sequence in Sequencer: make the Animator layer active and key "
                                  "it."), valign="center")
        scroll.add_child(row)
    ui.add(page, scroll, fill=True)

    _section(ui, page, "Retake sequences", "Maya's keys on the Control Rig, an Animator layer on top")
    options = ui.hbox()
    ui.add(options, ui.checkbox("Add the Animator layer", s["add_layer"], lambda v: _set("add_layer", v)))
    ui.add(options, ui.checkbox("Check against Maya's joints", s["check_clips"], lambda v: _set("check_clips", v)))
    ui.spacer(options)
    count = len(checked)
    ui.add(options, ui.button(f"Build {count} retake sequence(s)", lambda: _build_sequences(checked),
                              "Put each ticked clip's Maya keys on the Control Rig (no FBX needed).",
                              primary=True))
    ui.add(page, options)
    more = ui.hbox()
    ui.add(more, ui.button(f"Bake {count} to Anim Sequences", lambda: _bake_final(checked),
                           "Optional: turn each ticked clip's retake sequence into a plain Anim Sequence (Final "
                           "folder), for Animation Blueprints and Montages."))
    ui.add(more, ui.button("Import Maya's baked FBX", lambda: _import_baked(),
                           "Optional: import every clip's baked FBX. Gives the bake step Maya's exact pose on bones "
                           "the Animator layer doesn't touch."), padding=(6, 0, 0, 0))
    ui.spacer(more)
    ui.add(page, more, padding=(0, 6, 0, 0))


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def _show_page(index):
    STATE.page = index
    rebuild()


def _pick_rig(path):
    _set("rig_path", path)
    STATE.checked = None
    set_status(f"Working on {path}.", "green")


def _use_open_rig():
    path = _open_rig_path()
    if not path:
        set_status("No Control Rig is open: open the rig's Control Rig first.", "orange")
        return
    _set("rig_path", path)
    set_status(f"Working on {path}.", "green")


def _open_rig_editor():
    info = rig_info()
    if info["blueprint"] is None:
        set_status("No Control Rig chosen yet.", "orange")
        return
    unreal.get_editor_subsystem(unreal.AssetEditorSubsystem).open_editor_for_assets([info["blueprint"]])


def _open_file(path):
    try:
        os.startfile(path)  # noqa: S606 -- opens a report in the default viewer
    except Exception as exc:
        set_status(f"Could not open {path}: {exc}", "red")


def _open_sequence(path):
    sequence = unreal.EditorAssetLibrary.load_asset(path)
    if sequence is None:
        set_status(f"{path} not found: build it first.", "orange")
        return
    unreal.LevelSequenceEditorBlueprintLibrary.open_level_sequence(sequence)
    set_status(f"Opened {path.split('/')[-1]}: make the Animator layer active and key it.", "gray")


def _checked_clips(clip_rows):
    names = [c["name"] for c in clip_rows]
    if STATE.checked is None:
        return names
    return [n for n in names if n in STATE.checked]


def _check_clip(clip_rows, name, value):
    checked = set(_checked_clips(clip_rows))
    (checked.add if value else checked.discard)(name)
    STATE.checked = checked
    rebuild()


def _check_all(clip_rows, value):
    STATE.checked = {c["name"] for c in clip_rows} if value else set()
    rebuild()


def _run(step_id, **overrides):
    info = rig_info()
    if info["blueprint"] is None:
        set_status("Choose the rig first (Use open Control Rig).", "orange")
        return False
    started = time.time()
    ok = kotsudo_menu.run(step_id, ask=False, CONTROL_RIG_PATH=info["path"], **overrides)
    return ok, time.time() - started


def _build_rig():
    s = settings()
    result = _run("build_rig", RUN_POSE_CHECK=s["run_pose_check"], APPLY_MATERIALS=s["apply_materials"])
    if result:
        ok, seconds = result
        info = rig_info()
        report = pose_report(info)
        verdict = f" Pose check: {report[0]}" if (report and s["run_pose_check"] and ok) else ""
        set_status((f"Control Rig built in {seconds:.0f} s.{verdict}" if ok else
                    "The build failed: see the Output Log."), "green" if ok else "red")


def _run_pose_check():
    result = _run("pose_check")
    if result:
        ok, seconds = result
        report = pose_report(rig_info())
        set_status(f"Pose check done in {seconds:.0f} s: {report[0]}" if ok and report else
                   "The pose check failed: see the Output Log.",
                   pose_status(report[0])[0] if ok and report else "red")


def _build_sequences(names):
    if not names:
        set_status("Tick at least one clip.", "orange")
        return
    s = settings()
    result = _run("key_copy", CLIP_NAMES=list(names), ADD_ANIMATOR_LAYER=s["add_layer"], CHECK=s["check_clips"])
    if result:
        ok, seconds = result
        rows = {c["name"]: c for c in clips(rig_info())}
        verdicts = [rows[n]["check"] for n in names if rows.get(n, {}).get("check")]
        worst = max(verdicts, key=_worst_cm) if verdicts else None
        tail = (" Farthest from Maya: {} ({}).".format(short_verdict(worst), re.search(r"\((\w+)", worst).group(1))
                if worst and s["check_clips"] else "")
        layer = " The Animator layer is added over the next few frames." if s["add_layer"] else ""
        set_status((f"{len(names)} retake sequence(s) built in {seconds:.0f} s.{tail}{layer}" if ok else
                    "Building the sequences failed: see the Output Log."),
                   "red" if not ok else _verdict_status(worst) if worst else "green")


def _bake_final(names):
    if not names:
        set_status("Tick at least one clip.", "orange")
        return
    result = _run("final_export", CLIP_NAMES=list(names), CHECK=True)
    if result:
        ok, seconds = result
        set_status(f"{len(names)} clip(s) baked to Anim Sequences in {seconds:.0f} s (Final folder)." if ok else
                   "Baking failed: see the Output Log.", "green" if ok else "red")


def _import_baked():
    result = _run("import_clips", ALL_CLIPS=True)
    if result:
        ok, seconds = result
        set_status(f"Maya's baked clips imported in {seconds:.0f} s." if ok else
                   "The import failed: see the Output Log.", "green" if ok else "red")
