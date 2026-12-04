"""The Kotsudo window in Maya: tag a rig, check it, export it, export clips.

A dockable panel (it docks beside the Channel Box like any Maya panel):

    rig header      rig name, export folder, one health light, last export / Unreal check
    1 Modules       the rig's modules in build order | the selected module's details,
                    or the form that tags a new module from the viewport selection
    2 Blendshapes   which blendshapes go to Unreal, and the slider driving each target
    3 Check and export
                    everything that needs a look before export, then the export itself
    4 Animation     export a clip; the clips already exported, with re-export
    status line     what just happened (instead of pop-ups)

Module and blendshape checks are live; the full pre-export check (controllers,
what Unreal would get wrong) takes seconds on a big rig, so it runs on demand
and at every export.

The tagging, reading and export logic lives in rig_tagger_tool.py,
export_rig_manifest.py and export_animation.py; this file is only the window.
"""

import json
import os
import time

try:
    import maya.cmds as cmds
    import maya.OpenMayaUI as omui
except ImportError:
    cmds = None
    omui = None

try:
    from PySide6 import QtWidgets, QtCore, QtGui
    from shiboken6 import wrapInstance
except ImportError:
    from PySide2 import QtWidgets, QtCore, QtGui
    from shiboken2 import wrapInstance

def _has_maya_ui():
    try:
        return omui is not None and omui.MQtUtil.mainWindow() is not None
    except Exception:
        return False


try:
    if not _has_maya_ui():      # mayapy: Maya's mixin needs the main window
        raise ImportError
    from maya.app.general.mayaMixin import MayaQWidgetDockableMixin
except Exception:
    class MayaQWidgetDockableMixin(object):
        """Stand-in outside an interactive Maya (mayapy): a plain window."""

        def show(self, *args, **kwargs):
            QtWidgets.QWidget.show(self)

import export_rig_manifest as erm
import export_animation as ea
import rig_source
import rig_tagger_tool as rt

USER_ROLE = QtCore.Qt.UserRole
STATUS_COLORS = rt.STATUS_COLORS
STATUS_RANK = {"gray": 0, "green": 0, "orange": 1, "red": 2}
SEVERITY_WORDS = {"red": "Error", "orange": "Review", "gray": "Note", "green": "Ready"}

# Tag types offered in the new-module form: (type, label, tooltip).
TAG_TYPES = (
    ("FKChain", "FK chain", "One FK control per joint."),
    ("IKLimb", "IK limb", "An ikHandle on the chain (two-bone or more)."),
    ("IKFKSwitch", "IK/FK switch", "A bind chain blended between an FK chain and an IK chain."),
    ("SplineIK", "Spline IK", "An ikHandle with the spline solver (spines, tails)."),
)

WORKSPACE_CONTROL = "kotsudoToolWindowWorkspaceControl"


def _maya_main_window():
    if not omui:
        return None
    ptr = omui.MQtUtil.mainWindow()
    return wrapInstance(int(ptr), QtWidgets.QWidget) if ptr is not None else None


def _dot(status, size=10):
    """A round status icon."""
    pixmap = QtGui.QPixmap(size + 4, size + 4)
    pixmap.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
    painter.setPen(QtCore.Qt.NoPen)
    painter.setBrush(QtGui.QColor(STATUS_COLORS.get(status, STATUS_COLORS["gray"])))
    painter.drawEllipse(2, 2, size, size)
    painter.end()
    return QtGui.QIcon(pixmap)


def _worst(statuses):
    statuses = [s for s in statuses if s]
    return max(statuses, key=lambda s: STATUS_RANK.get(s, 0)) if statuses else "green"


def _long(node):
    found = cmds.ls(node, long=True) or []
    return found[0] if found else node


def _short(node):
    return rt._short_name(node)


def _when(mtime):
    """'14:02' today, else '2026-11-30 14:02'."""
    stamp = time.localtime(mtime)
    if time.strftime("%Y-%m-%d", stamp) == time.strftime("%Y-%m-%d"):
        return time.strftime("%H:%M", stamp)
    return time.strftime("%Y-%m-%d %H:%M", stamp)


def _heading(text):
    label = QtWidgets.QLabel(text)
    label.setStyleSheet("font-weight: bold; font-size: 13px;")
    return label


def _muted(text=""):
    label = QtWidgets.QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: #9a9a9a;")
    return label


def _tree(headers, root_decorated=False):
    tree = QtWidgets.QTreeWidget()
    tree.setColumnCount(len(headers))
    tree.setHeaderLabels(headers)
    tree.setAlternatingRowColors(True)
    tree.setUniformRowHeights(True)
    tree.setRootIsDecorated(root_decorated)
    tree.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    return tree


def _primary(button):
    button.setStyleSheet("QPushButton { font-weight: bold; padding: 6px 14px; }")
    button.setDefault(True)
    return button


class KotsudoWindow(MayaQWidgetDockableMixin, QtWidgets.QWidget):

    OBJECT_NAME = "kotsudoToolWindow"
    # Export fields are remembered between sessions (Maya option variables).
    _OPTION_VARS = {"rig_name": "kotsudoRigName", "filename": "kotsudoFilename", "export_dir": "kotsudoExportDir"}

    def __init__(self, parent=None):
        super(KotsudoWindow, self).__init__(parent=parent)
        self.setObjectName(self.OBJECT_NAME)
        self.setWindowTitle("Kotsudo")
        self.setMinimumSize(560, 520)
        self.resize(900, 780)

        self._modules = []
        self._graph = {}
        self._module_status = {}       # module name -> (status, message)
        self._joint_module = {}        # long joint name -> module name
        self._analysis = None          # erm.scene_analysis(), refreshed automatically
        self._analysis_time = None
        self._report = None            # the last Unreal pose-check report next to the export
        self._bs_issues = []           # (status, subject, message) of exported blendshape targets
        self._refreshing_blendshapes = False
        self._script_jobs = []
        self._form_name_edited = False
        self._form_editing = None
        self._clip_cache = {}

        self._selection_timer = QtCore.QTimer(self)
        self._selection_timer.setSingleShot(True)
        self._selection_timer.setInterval(120)
        self._selection_timer.timeout.connect(self._on_selection_settled)

        self._build_ui()
        self.refresh_all()
        self._start_script_jobs()

    # ==================================================================
    # Layout
    # ==================================================================

    def _build_ui(self):
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 6)
        outer.setSpacing(6)
        outer.addWidget(self._build_header())

        self._tabs = QtWidgets.QTabWidget()
        self._tabs.setDocumentMode(True)
        self._tabs.addTab(self._build_modules_page(), "1  Modules")
        self._tabs.addTab(self._build_blendshape_page(), "2  Blendshapes")
        self._export_page = self._build_export_page()
        self._tabs.addTab(self._export_page, "3  Check and export")
        self._tabs.addTab(self._build_animation_page(), "4  Animation")
        self._tabs.currentChanged.connect(self._on_tab_changed)
        outer.addWidget(self._tabs, 1)

        self._status = QtWidgets.QLabel("")
        self._status.setWordWrap(True)
        self._status.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self._status.setStyleSheet("color: #9a9a9a; padding: 2px 2px;")
        outer.addWidget(self._status)

    def _build_header(self):
        bar = QtWidgets.QFrame()
        bar.setFrameShape(QtWidgets.QFrame.StyledPanel)
        row = QtWidgets.QHBoxLayout(bar)
        row.setContentsMargins(10, 6, 8, 6)
        row.setSpacing(10)
        self._header_rig = QtWidgets.QLabel("")
        self._header_rig.setStyleSheet("font-weight: bold; font-size: 14px;")
        row.addWidget(self._header_rig)
        self._header_folder = QtWidgets.QLabel("")
        self._header_folder.setStyleSheet("color: #9a9a9a;")
        row.addWidget(self._header_folder, 1)
        self._header_export = QtWidgets.QLabel("")
        self._header_export.setStyleSheet("color: #9a9a9a;")
        row.addWidget(self._header_export)
        self._health = QtWidgets.QPushButton("")
        self._health.setFlat(True)
        self._health.setCursor(QtCore.Qt.PointingHandCursor)
        self._health.setToolTip("Everything that needs a look before export. Click to open the list.")
        self._health.clicked.connect(lambda: self._tabs.setCurrentWidget(self._export_page))
        row.addWidget(self._health)
        return bar

    # ------------------------------------------------------------------
    # 1 Modules: list | details or form
    # ------------------------------------------------------------------

    def _build_modules_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        layout.addWidget(splitter, 1)

        left = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 4, 0)
        self._module_filter = QtWidgets.QLineEdit()
        self._module_filter.setPlaceholderText("Filter modules")
        self._module_filter.setClearButtonEnabled(True)
        self._module_filter.textChanged.connect(self._apply_module_filter)
        left_layout.addWidget(self._module_filter)
        self._module_tree = _tree(["#", "Module", "Type"])
        self._module_tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self._module_tree.customContextMenuRequested.connect(self._module_menu)
        self._module_tree.currentItemChanged.connect(lambda *_: self._show_module_details())
        self._module_tree.itemDoubleClicked.connect(lambda *_: self._select_chain())
        self._module_tree.setToolTip("Double-click selects the chain in Maya. Right-click for more.")
        left_layout.addWidget(self._module_tree, 1)
        self._modules_hint = _muted("")
        left_layout.addWidget(self._modules_hint)
        new_btn = QtWidgets.QPushButton("New module from selection")
        new_btn.setToolTip("Select the chain's first and last joint in the viewport (or the whole chain), "
                           "then pick its type.")
        new_btn.clicked.connect(lambda: self._open_new_module_form())
        self._new_module_btn = new_btn
        left_layout.addWidget(new_btn)
        splitter.addWidget(left)

        self._module_pages = QtWidgets.QStackedWidget()
        self._module_pages.addWidget(self._build_empty_page())       # 0
        self._module_pages.addWidget(self._build_details_page())     # 1
        self._module_pages.addWidget(self._build_form_page())        # 2
        splitter.addWidget(self._module_pages)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 5)
        return page

    def _build_empty_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.addStretch(1)
        self._empty_title = _heading("Pick a module")
        self._empty_title.setAlignment(QtCore.Qt.AlignCenter)
        layout.addWidget(self._empty_title)
        self._empty_text = _muted("")
        self._empty_text.setAlignment(QtCore.Qt.AlignCenter)
        layout.addWidget(self._empty_text)
        layout.addStretch(2)
        return page

    def _build_details_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(8, 0, 0, 0)
        self._detail_title = _heading("")
        self._detail_title.setStyleSheet("font-weight: bold; font-size: 15px;")
        layout.addWidget(self._detail_title)
        self._detail_subtitle = _muted("")
        layout.addWidget(self._detail_subtitle)
        self._detail_status = QtWidgets.QLabel("")
        self._detail_status.setWordWrap(True)
        layout.addWidget(self._detail_status)

        self._detail_form = QtWidgets.QFormLayout()
        self._detail_form.setLabelAlignment(QtCore.Qt.AlignLeft)
        self._detail_fields = {}
        for key, label in (("chain", "Chain"), ("attach", "Attaches to"), ("order", "Build order"),
                           ("fk_root", "FK root"), ("ik_root", "IK root"), ("unreal", "Unreal check")):
            value = QtWidgets.QLabel("")
            value.setWordWrap(True)
            value.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            self._detail_fields[key] = (QtWidgets.QLabel(label), value)
            self._detail_form.addRow(*self._detail_fields[key])
        layout.addLayout(self._detail_form)

        self._detail_tree = _tree(["Item", "Role", "Details"], root_decorated=True)
        self._detail_tree.itemDoubleClicked.connect(self._select_detail_item)
        self._detail_tree.setToolTip("Double-click a joint or controller to select it in Maya.")
        layout.addWidget(self._detail_tree, 1)

        buttons = QtWidgets.QHBoxLayout()
        select_btn = QtWidgets.QPushButton("Select chain")
        select_btn.clicked.connect(self._select_chain)
        self._edit_btn = QtWidgets.QPushButton("Edit")
        self._edit_btn.clicked.connect(self._edit_current_module)
        self._untag_btn = QtWidgets.QPushButton("Untag")
        self._untag_btn.clicked.connect(self._untag_current_module)
        buttons.addWidget(select_btn)
        buttons.addWidget(self._edit_btn)
        buttons.addStretch(1)
        buttons.addWidget(self._untag_btn)
        layout.addLayout(buttons)
        return page

    def _build_form_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(8, 0, 0, 0)
        self._form_title = _heading("New module")
        layout.addWidget(self._form_title)
        self._form_follow = QtWidgets.QCheckBox("Fill from the viewport selection")
        self._form_follow.setChecked(True)
        self._form_follow.setToolTip("Select the first and last joint (or the whole chain); the fields follow.")
        self._form_follow.toggled.connect(lambda on: on and self._fill_form_from_selection())
        layout.addWidget(self._form_follow)

        form = QtWidgets.QFormLayout()
        self._module_name_field = QtWidgets.QLineEdit()
        self._module_name_field.setPlaceholderText("L_arm")
        self._module_name_field.textEdited.connect(self._on_form_name_edited)
        form.addRow("Name", self._module_name_field)
        self._start_bone_field = self._pick_row(form, "First joint", "Use the selected joint as the first joint",
                                                lambda: self._pick_into(self._start_bone_field))
        self._end_bone_field = self._pick_row(form, "Last joint", "Use the selected joint as the last joint",
                                              lambda: self._pick_into(self._end_bone_field))
        layout.addLayout(form)
        self._chain_preview = QtWidgets.QLabel("")
        self._chain_preview.setWordWrap(True)
        layout.addWidget(self._chain_preview)

        layout.addWidget(_heading("Type"))
        type_row = QtWidgets.QHBoxLayout()
        self._type_group = QtWidgets.QButtonGroup(self)
        self._type_buttons = {}
        for module_type, label, tip in TAG_TYPES:
            button = QtWidgets.QPushButton(label)
            button.setCheckable(True)
            button.setToolTip(tip)
            color = rt.MODULE_COLORS.get(module_type, "#888888")
            button.setStyleSheet(
                "QPushButton { padding: 6px; border-left: 4px solid %s; }"
                "QPushButton:checked { background-color: %s; color: #111111; font-weight: bold; }" % (color, color))
            self._type_group.addButton(button)
            self._type_buttons[module_type] = button
            type_row.addWidget(button)
        self._type_group.buttonToggled.connect(lambda *_: self._update_form())
        layout.addLayout(type_row)

        self._switch_box = QtWidgets.QWidget()
        switch_form = QtWidgets.QFormLayout(self._switch_box)
        switch_form.setContentsMargins(0, 4, 0, 0)
        self._fk_root_field = self._pick_row(switch_form, "FK chain root", "Use the selected joint as the FK root",
                                             lambda: self._pick_into(self._fk_root_field))
        self._ik_root_field = self._pick_row(switch_form, "IK chain root", "Use the selected joint as the IK root",
                                             lambda: self._pick_into(self._ik_root_field))
        layout.addWidget(self._switch_box)
        self._form_problem = QtWidgets.QLabel("")
        self._form_problem.setWordWrap(True)
        layout.addWidget(self._form_problem)
        layout.addStretch(1)

        buttons = QtWidgets.QHBoxLayout()
        cancel = QtWidgets.QPushButton("Cancel")
        cancel.clicked.connect(self._close_form)
        self._tag_btn = _primary(QtWidgets.QPushButton("Tag module"))
        self._tag_btn.clicked.connect(self._tag_from_form)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self._tag_btn)
        layout.addLayout(buttons)
        for field in (self._start_bone_field, self._end_bone_field, self._fk_root_field, self._ik_root_field):
            field.textChanged.connect(self._update_form)
        return page

    def _pick_row(self, form, label, tip, callback):
        row = QtWidgets.QHBoxLayout()
        field = QtWidgets.QLineEdit()
        button = QtWidgets.QPushButton("Pick")
        button.setToolTip(tip)
        button.clicked.connect(callback)
        row.addWidget(field, 1)
        row.addWidget(button)
        form.addRow(label, row)
        return field

    # ------------------------------------------------------------------
    # 2 Blendshapes
    # ------------------------------------------------------------------

    def _build_blendshape_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(_muted(
            "Tick a blendshape to send it to Unreal; untick a target to leave it out. Each target's slider is "
            "found for you. Double-click a target to select its slider control; right-click for more."))
        self._bs_tree = _tree(["Blendshape / Target", "Slider", "Maths", "Validation", "Unreal"], root_decorated=True)
        self._bs_tree.itemChanged.connect(self._on_blendshape_item_changed)
        self._bs_tree.itemDoubleClicked.connect(self._select_blendshape_driver)
        self._bs_tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self._bs_tree.customContextMenuRequested.connect(self._blendshape_menu)
        layout.addWidget(self._bs_tree, 1)
        row = QtWidgets.QHBoxLayout()
        self._bs_summary = _muted("")
        row.addWidget(self._bs_summary, 1)
        selected_btn = QtWidgets.QPushButton("Add selected mesh")
        selected_btn.setToolTip("Register the blendshapes of the meshes selected in Maya.")
        selected_btn.clicked.connect(lambda: self._register_selected_blendshapes(True))
        all_btn = QtWidgets.QPushButton("Add all")
        all_btn.clicked.connect(self._register_all_blendshapes)
        row.addWidget(selected_btn)
        row.addWidget(all_btn)
        layout.addLayout(row)
        return page

    # ------------------------------------------------------------------
    # 3 Check and export
    # ------------------------------------------------------------------

    def _build_export_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(_heading("Before export"))
        self._checks_summary = _muted("")
        top.addWidget(self._checks_summary, 1)
        self._recheck_btn = QtWidgets.QPushButton("Run full check")
        self._recheck_btn.setToolTip("Finds every module's controllers and what Unreal would get wrong. Takes a "
                                     "few seconds on a big rig; it also runs at each export. Module and "
                                     "blendshape checks are always up to date.")
        self._recheck_btn.clicked.connect(lambda: self._analyze_scene())
        top.addWidget(self._recheck_btn)
        layout.addLayout(top)
        self._checks_tree = _tree(["", "Area", "Subject", "Details"])
        self._checks_tree.itemDoubleClicked.connect(self._select_check_subject)
        self._checks_tree.setToolTip("Double-click a row to select its subject in Maya.")
        layout.addWidget(self._checks_tree, 1)

        layout.addWidget(_heading("Export the rig"))
        form = QtWidgets.QFormLayout()
        self._rig_name_field = QtWidgets.QLineEdit(self._remembered("rig_name", "MultiModule"))
        form.addRow("Rig name", self._rig_name_field)
        self._filename_field = QtWidgets.QLineEdit(self._remembered("filename", ""))
        self._filename_field.setPlaceholderText("same as the rig name")
        form.addRow("File name", self._filename_field)
        folder_row = QtWidgets.QHBoxLayout()
        self._export_dir_field = QtWidgets.QLineEdit(self._remembered("export_dir", getattr(erm, "EXPORT_DIR", "")))
        browse = QtWidgets.QPushButton("Browse")
        browse.clicked.connect(self._browse_export_dir)
        folder_row.addWidget(self._export_dir_field, 1)
        folder_row.addWidget(browse)
        form.addRow("Folder", folder_row)
        for field in (self._rig_name_field, self._filename_field, self._export_dir_field):
            field.editingFinished.connect(self._on_export_field_edited)
        layout.addLayout(form)

        row = QtWidgets.QHBoxLayout()
        self._export_target = _muted("")
        row.addWidget(self._export_target, 1)
        export_btn = _primary(QtWidgets.QPushButton("Export rig"))
        export_btn.clicked.connect(self._export)
        row.addWidget(export_btn)
        layout.addLayout(row)

        report_row = QtWidgets.QHBoxLayout()
        self._report_label = _muted("")
        report_row.addWidget(self._report_label, 1)
        self._report_button = QtWidgets.QPushButton("Open Unreal report")
        self._report_button.clicked.connect(self._open_report)
        report_row.addWidget(self._report_button)
        layout.addLayout(report_row)
        self._export_result = QtWidgets.QLabel("")
        self._export_result.setWordWrap(True)
        self._export_result.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(self._export_result)
        return page

    # ------------------------------------------------------------------
    # 4 Animation
    # ------------------------------------------------------------------

    def _build_animation_page(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(_muted(
            "Export a clip for Unreal: the animator's keys and every frame, in a sidecar next to the rig FBX. "
            "Unreal puts the keys on the Control Rig (Kotsudo window, Animation). The rig is exported once, from "
            "its own file; any scene holding that rig can then export clips for it."))

        form = QtWidgets.QFormLayout()
        name = cmds.optionVar(query="kotsudoClipName") if cmds.optionVar(exists="kotsudoClipName") else "clip"
        self._clip_name_field = QtWidgets.QLineEdit(name)
        self._clip_name_field.editingFinished.connect(self._update_clip_target)
        form.addRow("Clip name", self._clip_name_field)
        self._clip_rig = QtWidgets.QComboBox()
        self._clip_rig.setToolTip("The exported rig this clip plays on. The scene must hold the same rig "
                                  "(opened, imported or referenced); the rig is not exported again.")
        self._clip_rig.activated.connect(self._on_clip_rig_chosen)
        form.addRow("For rig", self._clip_rig)
        range_row = QtWidgets.QHBoxLayout()
        self._clip_start = QtWidgets.QSpinBox()
        self._clip_end = QtWidgets.QSpinBox()
        for spin in (self._clip_start, self._clip_end):
            spin.setRange(-100000, 100000)
        range_row.addWidget(self._clip_start)
        range_row.addWidget(QtWidgets.QLabel("to"))
        range_row.addWidget(self._clip_end)
        timeline_btn = QtWidgets.QPushButton("From timeline")
        timeline_btn.clicked.connect(self._use_timeline_range)
        range_row.addWidget(timeline_btn)
        range_row.addStretch(1)
        form.addRow("Frames", range_row)
        self._clip_bake_check = QtWidgets.QCheckBox("Also bake an FBX (optional: Unreal can compare with it)")
        self._clip_bake_check.setChecked(True)
        form.addRow("", self._clip_bake_check)
        layout.addLayout(form)
        row = QtWidgets.QHBoxLayout()
        self._clip_target_label = _muted("")
        row.addWidget(self._clip_target_label, 1)
        export_btn = _primary(QtWidgets.QPushButton("Export clip"))
        export_btn.clicked.connect(self._export_clip)
        row.addWidget(export_btn)
        layout.addLayout(row)

        layout.addWidget(_heading("Clips exported for this rig"))
        self._clip_tree = _tree(["Clip", "Frames", "Exported", "Keys", "Status"])
        self._clip_tree.itemDoubleClicked.connect(lambda *_: self._load_clip_into_form())
        self._clip_tree.setToolTip("Double-click to load a clip's name and frames into the fields above.")
        layout.addWidget(self._clip_tree, 1)
        clip_buttons = QtWidgets.QHBoxLayout()
        self._clips_hint = _muted("")
        clip_buttons.addWidget(self._clips_hint, 1)
        reexport_btn = QtWidgets.QPushButton("Re-export selected")
        reexport_btn.setToolTip("Export the selected clip again with its name and frames.")
        reexport_btn.clicked.connect(self._reexport_clip)
        clip_buttons.addWidget(reexport_btn)
        layout.addLayout(clip_buttons)

        layout.addWidget(_heading("Keys in this scene"))
        self._anim_tree = _tree(["Control", "Keyed channels", "Keys", "Notes"])
        self._anim_tree.itemDoubleClicked.connect(self._select_anim_control)
        layout.addWidget(self._anim_tree, 1)
        self._anim_summary = _muted("")
        layout.addWidget(self._anim_summary)
        self._use_timeline_range()
        return page

    # ==================================================================
    # Status line, header, health
    # ==================================================================

    def _say(self, message, level="info"):
        """Show ``message`` in the status line (and the Script Editor)."""
        color = {"error": STATUS_COLORS["red"], "warn": STATUS_COLORS["orange"],
                 "ok": STATUS_COLORS["green"]}.get(level, "#9a9a9a")
        self._status.setStyleSheet("color: %s; padding: 2px 2px;" % color)
        self._status.setText(message)
        print("[Kotsudo] {}".format(message))

    def _warn(self, message):
        self._say(message, "warn")

    def _issues(self):
        """Every (status, area, subject, message, select) that needs a look."""
        issues = []
        for module in self._modules:
            name = module["module_name"]
            status, message = self._module_status.get(name, ("green", ""))
            if status in ("red", "orange"):
                issues.append((status, "Module", name, message, module.get("chain") or []))
        for issue in self._graph.get("global_issues", []) or []:
            status = issue.get("severity", "orange")
            status = status if status in STATUS_COLORS else "orange"
            issues.append((status, "Module graph", "", issue.get("message", ""), []))
        for status, subject, message in self._bs_issues:
            issues.append((status, "Blendshapes", subject, message, []))
        for check in (self._analysis or {}).get("checks") or []:
            if check["category"] == "Blendshapes":
                continue        # listed from the Blendshapes tab
            subject = check.get("subject", "")
            issues.append((check["status"], check["category"], subject, check["message"],
                           [subject.split(".")[0]] if subject else []))
        issues.sort(key=lambda i: -STATUS_RANK.get(i[0], 0))
        return issues

    def _update_health(self):
        issues = self._issues()
        red = sum(1 for i in issues if i[0] == "red")
        orange = sum(1 for i in issues if i[0] == "orange")
        if red:
            text, color = "{} error(s)".format(red) + (", {} to review".format(orange) if orange else ""), "red"
        elif orange:
            text, color = "{} to review".format(orange), "orange"
        elif self._modules and self._analysis is not None:
            text, color = "Ready to export", "green"
        elif self._modules:
            text, color = "No issue so far (full check not run)", "green"
        else:
            text, color = "No modules yet", "gray"
        self._health.setText("  " + text)
        self._health.setIcon(_dot(color))
        self._health.setStyleSheet("QPushButton { color: %s; font-weight: bold; border: none; }" % STATUS_COLORS[color])
        index = self._tabs.indexOf(self._export_page)
        self._tabs.setTabText(index, "3  Check and export" + (" ({})".format(red + orange) if red + orange else ""))
        self._fill_checks(issues)

    def _update_header(self):
        self._header_rig.setText(self._rig_name() or "Untitled rig")
        folder = self._export_dir_field.text().strip()
        self._header_folder.setText(self._compact_path(folder) if folder else "no export folder yet")
        self._header_folder.setToolTip(folder)
        fbx = self._fbx_path()
        parts = []
        if fbx and os.path.isfile(fbx):
            parts.append("Exported " + _when(os.path.getmtime(fbx)))
        else:
            parts.append("Not exported yet")
        if self._report:
            parts.append("Unreal: " + self._report.get("verdict", "").split(";")[0])
        self._header_export.setText("  ·  ".join(parts))
        self._export_target.setText("Writes {} (+ manifest and test poses)".format(fbx) if fbx else
                                    "Set a rig name and a folder.")

    @staticmethod
    def _compact_path(path):
        parts = os.path.normpath(path).split(os.sep)
        return os.sep.join(parts[-2:]) if len(parts) > 2 else path

    # ==================================================================
    # Refresh
    # ==================================================================

    def refresh_all(self):
        self.refresh_module_list()
        self.refresh_blendshapes()
        self._update_clip_target()

    def refresh_module_list(self):
        self._report = self._load_report()
        current = self._current_module_name()
        self._modules = rt.scene_modules()
        self._graph = erm.analyze_module_graph(self._modules)
        self._module_status = {m["module_name"]: rt.validate_module(m, self._graph) for m in self._modules}
        self._joint_module = {}
        for module in self._modules:
            for joint in module.get("chain") or []:
                self._joint_module[_long(joint)] = module["module_name"]

        build_index = self._graph.get("build_index", {})
        ordered = sorted(self._modules, key=lambda m: (build_index.get(m["module_name"], 10 ** 9),
                                                       m["module_name"].lower()))
        self._module_tree.blockSignals(True)
        self._module_tree.clear()
        for module in ordered:
            name = module["module_name"]
            index = build_index.get(name)
            status, message = self._module_status[name]
            module_type = module.get("module_type", "")
            item = QtWidgets.QTreeWidgetItem(["" if index is None else "{:02d}".format(index + 1), name,
                                              module_type.replace(rt.setup_reader.MODULE_PREFIX, "")])
            item.setIcon(1, _dot(status))
            item.setToolTip(1, "{}: {}".format(rt.STATUS_LABELS.get(status, status), message))
            item.setData(0, USER_ROLE, module)
            self._module_tree.addTopLevelItem(item)
            if name == current:
                self._module_tree.setCurrentItem(item)
        self._module_tree.blockSignals(False)
        for column in range(3):
            self._module_tree.resizeColumnToContents(column)
        self._apply_module_filter()

        setup = any(m.get("source") == "setup_rig" for m in self._modules)
        self._new_module_btn.setVisible(not setup)
        self._modules_hint.setText(
            "{} modules read from the rig's setups (nothing to tag).".format(len(self._modules)) if setup else
            "{} module(s) tagged.".format(len(self._modules)) if self._modules else
            "No module tagged yet.")
        if self._module_pages.currentIndex() != 2:
            self._show_module_details()
        self._update_header()
        self._update_health()

    def _apply_module_filter(self):
        text = self._module_filter.text().strip().lower()
        for i in range(self._module_tree.topLevelItemCount()):
            item = self._module_tree.topLevelItem(i)
            item.setHidden(bool(text) and text not in (item.text(1) + " " + item.text(2)).lower())

    # ==================================================================
    # 1 Modules: details
    # ==================================================================

    def _current_module_def(self):
        item = self._module_tree.currentItem()
        return item.data(0, USER_ROLE) if item else None

    def _current_module_name(self):
        module = self._current_module_def()
        return module.get("module_name") if module else None

    def _show_module_details(self):
        module = self._current_module_def()
        if not module:
            setup = any(m.get("source") == "setup_rig" for m in self._modules)
            self._empty_title.setText("Pick a module" if self._modules else "Tag your first module")
            self._empty_text.setText(
                "Its chain, parent, controllers and Unreal result show here." if self._modules or setup else
                "Select a chain's first and last joint in the viewport, then click New module from selection.")
            self._module_pages.setCurrentIndex(0)
            return
        name = module["module_name"]
        status, message = self._module_status.get(name, ("green", ""))
        chain = module.get("chain") or []
        module_type = module.get("module_type", "")
        self._detail_title.setText(name)
        self._detail_subtitle.setText("{} · {} joint(s)".format(
            module_type.replace(rt.setup_reader.MODULE_PREFIX, "setup "), len(chain)))
        self._detail_status.setText("{}: {}".format(rt.STATUS_LABELS.get(status, status), message))
        self._detail_status.setStyleSheet("color: %s;" % STATUS_COLORS.get(status, STATUS_COLORS["gray"]))

        connection = self._graph.get("connections", {}).get(name)
        index = self._graph.get("build_index", {}).get(name)
        params = module.get("params") or {}
        pose_text, pose_status, pose_tip = self._pose_check_for(name)
        values = {
            "chain": "  →  ".join(_short(j) for j in chain),
            "attach": "{} at {}".format(connection.get("parent_module", "?"), _short(connection.get("parent_bone", "?")))
            if connection else "root of the rig",
            "order": "built {} of {}".format(index + 1, len(self._modules)) if index is not None else "",
            "fk_root": _short(params.get("fk_chain_root") or "") if module_type == "IKFKSwitch" else None,
            "ik_root": _short(params.get("ik_chain_root") or "") if module_type == "IKFKSwitch" else None,
            "unreal": pose_text or ("no Unreal check yet" if not self._report else ""),
        }
        for key, (label, field) in self._detail_fields.items():
            value = values.get(key)
            label.setVisible(value is not None)
            field.setVisible(value is not None)
            field.setText(value or "")
        self._detail_fields["unreal"][1].setStyleSheet("color: %s;" % STATUS_COLORS[pose_status] if pose_text else "")
        self._detail_fields["unreal"][1].setToolTip(pose_tip)

        tree = self._detail_tree
        tree.clear()
        joints = QtWidgets.QTreeWidgetItem(["Joints ({})".format(len(chain)), "", ""])
        tree.addTopLevelItem(joints)
        items = module.get("chain_items") or []
        for i, joint in enumerate(chain):
            role = items[i].get("role", "") if i < len(items) else ""
            row = QtWidgets.QTreeWidgetItem(["{:02d}  {}".format(i, _short(joint)), role, ""])
            row.setData(0, USER_ROLE, joint)
            row.setToolTip(0, joint)
            joints.addChild(row)
        self._add_controller_rows(name)
        self._add_setup_rows(name)
        tree.expandAll()
        for column in range(2):
            tree.resizeColumnToContents(column)

        tagged = module.get("source") != "setup_rig"
        self._edit_btn.setVisible(tagged)
        self._untag_btn.setVisible(tagged)
        self._module_pages.setCurrentIndex(1)

    def _add_controller_rows(self, module_name):
        controllers = ((self._analysis or {}).get("controllers") or {}).get(module_name)
        if controllers is None:
            if self._analysis is None:
                self._detail_tree.addTopLevelItem(QtWidgets.QTreeWidgetItem(
                    ["Controllers", "", "shown after a full check (tab 3)"]))
            return
        group = QtWidgets.QTreeWidgetItem(["Controllers ({})".format(len(controllers)), "",
                                           "" if controllers else "no controller found"])
        self._detail_tree.addTopLevelItem(group)
        for controller in controllers:
            details = "pivot: {}; {}".format(controller["pivot"] or "?", controller["follows"])
            if controller["channels"]:
                details += "; sliders: {}".format(", ".join(controller["channels"]))
            details += "; drives {}; shape: {}".format(controller["driven_bone"], controller["shape"])
            row = QtWidgets.QTreeWidgetItem([controller["name"], controller["role"], details])
            row.setData(0, USER_ROLE, controller["name"])
            row.setToolTip(2, details)
            group.addChild(row)

    def _add_setup_rows(self, module_name):
        rows = ((self._analysis or {}).get("setup") or {}).get(module_name)
        if not rows:
            return
        group = QtWidgets.QTreeWidgetItem(["Setup ({})".format(len(rows)), "", ""])
        group.setIcon(0, _dot(_worst(r[2] for r in rows if r[2] != "gray")))
        self._detail_tree.addTopLevelItem(group)
        for label, value, status in rows:
            row = QtWidgets.QTreeWidgetItem([label, "", value])
            row.setIcon(0, _dot(status))
            row.setToolTip(2, value)
            if status in ("orange", "red"):
                row.setForeground(2, QtGui.QColor(STATUS_COLORS[status]))
            group.addChild(row)

    def _select_detail_item(self, item, column=0):
        node = item.data(0, USER_ROLE)
        if node and cmds.objExists(node):
            cmds.select(node, replace=True)

    def _select_chain(self):
        module = self._current_module_def()
        if not module:
            self._say("Pick a module in the list first.", "warn")
            return
        chain = [j for j in module.get("chain", []) if cmds.objExists(j)]
        cmds.select(chain, replace=True)
        self._say("Selected {} joint(s) of {}.".format(len(chain), module["module_name"]))

    def _module_menu(self, point):
        item = self._module_tree.itemAt(point)
        if item is None:
            return
        self._module_tree.setCurrentItem(item)
        module = item.data(0, USER_ROLE)
        menu = QtWidgets.QMenu(self)
        menu.addAction("Select chain", self._select_chain)
        if module.get("source") != "setup_rig":
            menu.addAction("Edit", self._edit_current_module)
            menu.addSeparator()
            menu.addAction("Untag", self._untag_current_module)
        menu.addSeparator()
        menu.addAction("Copy name", lambda: QtWidgets.QApplication.clipboard().setText(module["module_name"]))
        menu.exec_(self._module_tree.viewport().mapToGlobal(point))

    def _untag_current_module(self):
        module = self._current_module_def()
        if not module:
            return
        name = module["module_name"]
        answer = QtWidgets.QMessageBox.question(
            self, "Untag module", "Remove the tags of '{}' from its {} joint(s)? The joints stay.".format(
                name, len(module.get("chain") or [])))
        if answer != QtWidgets.QMessageBox.Yes:
            return
        rt.untag_module(name)
        self._module_tree.setCurrentItem(None)
        self._after_rig_change()
        self._say("Untagged {}.".format(name), "ok")

    # ==================================================================
    # 1 Modules: the new-module form
    # ==================================================================

    def _open_new_module_form(self, module=None):
        self._form_editing = module["module_name"] if module else None
        self._form_title.setText("Edit {}".format(module["module_name"]) if module else "New module")
        self._form_name_edited = bool(module)
        for field in (self._module_name_field, self._start_bone_field, self._end_bone_field,
                      self._fk_root_field, self._ik_root_field):
            field.blockSignals(True)
            field.clear()
            field.blockSignals(False)
        self._type_group.setExclusive(False)
        for button in self._type_buttons.values():
            button.setChecked(False)
        self._type_group.setExclusive(True)
        if module:
            chain = module.get("chain") or []
            self._module_name_field.setText(module["module_name"])
            self._start_bone_field.setText(chain[0] if chain else "")
            self._end_bone_field.setText(chain[-1] if chain else "")
            params = module.get("params") or {}
            self._fk_root_field.setText(params.get("fk_chain_root") or "")
            self._ik_root_field.setText(params.get("ik_chain_root") or "")
            button = self._type_buttons.get(module.get("module_type"))
            if button:
                button.setChecked(True)
            self._form_follow.setChecked(False)
        else:
            self._form_follow.setChecked(True)
            self._fill_form_from_selection()
        self._module_pages.setCurrentIndex(2)
        self._update_form()

    def _edit_current_module(self):
        module = self._current_module_def()
        if module and module.get("source") != "setup_rig":
            self._open_new_module_form(module)

    def _close_form(self):
        self._module_pages.setCurrentIndex(1)
        self._show_module_details()

    def _on_form_name_edited(self, _text):
        self._form_name_edited = True

    def _selected_joints(self):
        selected = cmds.ls(orderedSelection=True, type="joint", long=True) or []
        return selected or (cmds.ls(selection=True, type="joint", long=True) or [])

    def _pick_into(self, field):
        joints = self._selected_joints()
        if not joints:
            self._say("Select a joint in the viewport first.", "warn")
            return
        self._form_follow.setChecked(False)     # a manual pick wins over following
        field.setText(joints[0])

    def _fill_form_from_selection(self):
        joints = self._selected_joints()
        if not joints:
            return
        self._start_bone_field.setText(joints[0])
        self._end_bone_field.setText(joints[-1] if len(joints) > 1 else "")

    def _form_chain(self):
        start = self._start_bone_field.text().strip()
        end = self._end_bone_field.text().strip()
        if not start:
            return None, "Select the chain's first joint in the viewport (or Pick it)."
        if not end:
            return None, "Now add the last joint to the selection (shift + click)."
        try:
            return rt.joint_chain_between(start, end), None
        except Exception as exc:
            return None, str(exc)

    def _checked_type(self):
        for module_type, button in self._type_buttons.items():
            if button.isChecked():
                return module_type
        return None

    def _update_form(self):
        chain, problem = self._form_chain()
        if chain:
            self._chain_preview.setText("{} joint(s):  {}".format(len(chain), "  →  ".join(_short(j) for j in chain)))
            self._chain_preview.setStyleSheet("color: %s;" % STATUS_COLORS["green"])
            if not self._form_name_edited:
                self._module_name_field.setText(_short(chain[0]))
            tagged = sorted({self._joint_module.get(_long(j)) for j in chain} - {None, getattr(self, "_form_editing", None)})
            if tagged:
                problem = "Some of these joints already belong to {}.".format(", ".join(tagged))
        else:
            self._chain_preview.setText(problem or "")
            self._chain_preview.setStyleSheet("color: #9a9a9a;")
            problem = None
        module_type = self._checked_type()
        self._switch_box.setVisible(module_type == "IKFKSwitch")
        missing = []
        if not chain:
            missing.append("a chain")
        if not module_type:
            missing.append("a type")
        if module_type == "IKFKSwitch":
            if not self._fk_root_field.text().strip():
                missing.append("the FK chain root")
            if not self._ik_root_field.text().strip():
                missing.append("the IK chain root")
        if problem:
            self._form_problem.setText(problem)
            self._form_problem.setStyleSheet("color: %s;" % STATUS_COLORS["orange"])
        elif missing:
            self._form_problem.setText("Still needed: {}.".format(", ".join(missing)))
            self._form_problem.setStyleSheet("color: #9a9a9a;")
        else:
            self._form_problem.setText("Ready to tag.")
            self._form_problem.setStyleSheet("color: %s;" % STATUS_COLORS["green"])
        self._tag_btn.setText("Save changes" if getattr(self, "_form_editing", None) else "Tag module")

    def _tag_from_form(self):
        chain, problem = self._form_chain()
        module_type = self._checked_type()
        if not chain:
            self._say(problem, "warn")
            return
        if not module_type:
            self._say("Pick the module's type.", "warn")
            return
        name = self._module_name_field.text().strip() or "{}_{}".format(module_type, _short(chain[0]))
        fk_root = self._fk_root_field.text().strip() or None
        ik_root = self._ik_root_field.text().strip() or None
        if module_type == "IKFKSwitch" and not (fk_root and ik_root):
            self._say("An IK/FK switch needs its FK and IK chain roots.", "warn")
            return
        try:
            editing = getattr(self, "_form_editing", None)
            if editing:
                rt.untag_module(editing)
            rt.tag_chain(chain, module_type, name, ik_chain_root=ik_root, fk_chain_root=fk_root)
        except Exception as exc:
            self._say("Could not tag: {}".format(exc), "error")
            return
        self._after_rig_change(select=name)
        self._say("Tagged {} as {} ({} joints).".format(name, module_type, len(chain)), "ok")

    def _after_rig_change(self, select=None):
        self._analysis = None
        self.refresh_module_list()
        if select:
            for i in range(self._module_tree.topLevelItemCount()):
                item = self._module_tree.topLevelItem(i)
                if item.text(1) == select:
                    self._module_tree.setCurrentItem(item)
        self._module_pages.setCurrentIndex(1 if self._current_module_def() else 0)
        self._show_module_details()

    # ==================================================================
    # Viewport selection, scene changes
    # ==================================================================

    def _start_script_jobs(self):
        for event, callback in (("SelectionChanged", lambda: self._selection_timer.start()),
                                ("SceneOpened", self._on_scene_opened),
                                ("NewSceneOpened", self._on_scene_opened)):
            try:
                self._script_jobs.append(cmds.scriptJob(event=[event, callback]))
            except Exception:
                pass

    def _stop_script_jobs(self):
        for job in self._script_jobs:
            try:
                if cmds.scriptJob(exists=job):
                    cmds.scriptJob(kill=job, force=True)
            except Exception:
                pass
        self._script_jobs = []

    def _on_scene_opened(self):
        self._analysis = None
        self._clip_cache = {}
        self._analysis_time = None
        self.refresh_all()

    def _on_selection_settled(self):
        if self._module_pages.currentIndex() == 2:
            if self._form_follow.isChecked():
                self._fill_form_from_selection()
            return
        # Viewport -> list: highlight the module of the selected joint.
        joints = cmds.ls(selection=True, type="joint", long=True) or []
        module = self._joint_module.get(joints[0]) if joints else None
        if not module:
            return
        for i in range(self._module_tree.topLevelItemCount()):
            item = self._module_tree.topLevelItem(i)
            if item.text(1) == module:
                if self._module_tree.currentItem() is not item:
                    self._module_tree.setCurrentItem(item)
                    self._module_tree.scrollToItem(item)
                break

    def closeEvent(self, event):
        self._stop_script_jobs()
        super(KotsudoWindow, self).closeEvent(event)

    def dockCloseEventTriggered(self):
        self._stop_script_jobs()

    # ==================================================================
    # 2 Blendshapes
    # ==================================================================

    def refresh_blendshapes(self):
        if not hasattr(self, "_bs_tree"):
            return
        self._refreshing_blendshapes = True
        self._bs_issues = []
        try:
            self._bs_tree.clear()
            inventory = erm.blendshape_inventory()
            counts = {"green": 0, "orange": 0, "red": 0, "gray": 0}
            exported = 0
            for item in inventory:
                registered = item["registered"]
                statuses = [t["status"] for t in item["targets"] if t["included"]]
                node_status = _worst([s for s in statuses if s != "gray"]) if registered else "gray"
                node_item = QtWidgets.QTreeWidgetItem([
                    "{}   ({})".format(item["blendshape"], item["mesh"] or "no mesh"),
                    "", "{} target(s)".format(len(item["targets"])),
                    "Sent to Unreal" if registered else "Not sent (tick to add)",
                ])
                node_item.setFlags(node_item.flags() | QtCore.Qt.ItemIsUserCheckable)
                node_item.setCheckState(0, QtCore.Qt.Checked if registered else QtCore.Qt.Unchecked)
                node_item.setIcon(0, _dot(node_status))
                node_item.setData(0, USER_ROLE, {"kind": "blendshape", "item": item})
                font = node_item.font(0)
                font.setBold(True)
                node_item.setFont(0, font)
                self._bs_tree.addTopLevelItem(node_item)
                for target in item["targets"]:
                    driver = target.get("driver") or {}
                    active = registered and target["included"]
                    status = target["status"] if active else "gray"
                    message = target["message"] if active else (
                        "excluded" if registered else "blendshape not registered") + " - " + target["message"]
                    child = QtWidgets.QTreeWidgetItem([
                        target["target"],
                        "{}.{}".format(driver["control"], driver["attr"]) if driver else "-",
                        target["maths"] if driver else "",
                        message,
                    ])
                    child.setFlags(child.flags() | QtCore.Qt.ItemIsUserCheckable)
                    child.setCheckState(0, QtCore.Qt.Checked if target["included"] else QtCore.Qt.Unchecked)
                    if not registered:
                        child.setDisabled(True)
                    child.setIcon(0, _dot(status))
                    unreal_text, unreal_status = self._morph_check_for(target["morph"])
                    child.setText(4, unreal_text)
                    child.setForeground(4, QtGui.QColor(STATUS_COLORS[unreal_status]))
                    child.setForeground(3, QtGui.QColor(STATUS_COLORS[status]))
                    child.setToolTip(3, message)
                    child.setData(0, USER_ROLE, {"kind": "target", "item": item, "target": target})
                    node_item.addChild(child)
                    if active:
                        counts[target["status"]] += 1
                        exported += 1
                        if target["status"] in ("red", "orange"):
                            self._bs_issues.append((target["status"], "{}.{}".format(item["blendshape"],
                                                                                     target["target"]),
                                                    target["message"]))
                node_item.setExpanded(registered)
            for column in range(3):
                self._bs_tree.resizeColumnToContents(column)
            if not inventory:
                self._bs_summary.setText("No blendShape node in this scene.")
            else:
                self._bs_summary.setText(
                    "{} of {} blendshape node(s) sent; {} target(s): {} ready, {} to review, {} error(s), "
                    "{} without a slider.".format(
                        sum(1 for i in inventory if i["registered"]), len(inventory), exported,
                        counts["green"], counts["orange"], counts["red"], counts["gray"]))
        except Exception as exc:
            self._bs_summary.setText("Could not read the blendshapes: {}".format(exc))
        finally:
            self._refreshing_blendshapes = False
        if hasattr(self, "_health"):
            self._update_health()

    def _on_blendshape_item_changed(self, tree_item, column):
        if self._refreshing_blendshapes or column != 0:
            return
        data = tree_item.data(0, USER_ROLE) or {}
        checked = tree_item.checkState(0) == QtCore.Qt.Checked
        try:
            if data.get("kind") == "blendshape":
                erm.set_blendshape_registered(data["item"]["blendshape"], checked)
            elif data.get("kind") == "target":
                erm.set_blendshape_target_included(data["item"]["blendshape"], data["target"]["target"], checked)
        except Exception as exc:
            self._say("Could not update the registration: {}".format(exc), "error")
        QtCore.QTimer.singleShot(0, self.refresh_blendshapes)

    def _blendshape_menu(self, point):
        item = self._bs_tree.itemAt(point)
        if item is None:
            return
        self._bs_tree.setCurrentItem(item)
        data = item.data(0, USER_ROLE) or {}
        menu = QtWidgets.QMenu(self)
        menu.addAction("Select mesh", self._select_blendshape_mesh)
        if data.get("kind") == "target":
            menu.addAction("Select slider control", self._select_blendshape_driver)
        menu.exec_(self._bs_tree.viewport().mapToGlobal(point))

    def _current_blendshape_data(self):
        tree_item = self._bs_tree.currentItem()
        return (tree_item.data(0, USER_ROLE) or {}) if tree_item else {}

    def _register_selected_blendshapes(self, registered):
        nodes = erm.blendshapes_of(cmds.ls(selection=True, long=True) or [])
        data = self._current_blendshape_data()
        if not nodes and data:
            nodes = [data["item"]["blendshape"]]
        if not nodes:
            self._say("Select a mesh (or blendShape node) in Maya, or a row in the list.", "warn")
            return
        for node in nodes:
            erm.set_blendshape_registered(node, registered)
        self.refresh_blendshapes()
        self._say("{} {} blendshape node(s).".format("Added" if registered else "Removed", len(nodes)), "ok")

    def _register_all_blendshapes(self):
        inventory = erm.blendshape_inventory()
        for item in inventory:
            erm.set_blendshape_registered(item["blendshape"], True)
        self.refresh_blendshapes()
        self._say("All {} blendshape node(s) will be sent to Unreal.".format(len(inventory)), "ok")

    def _select_blendshape_mesh(self, *args):
        mesh = self._current_blendshape_data().get("item", {}).get("mesh")
        if not mesh or not cmds.objExists(mesh):
            self._say("Pick a blendshape row first.", "warn")
            return
        cmds.select(mesh, replace=True)

    def _select_blendshape_driver(self, *args):
        driver = (self._current_blendshape_data().get("target") or {}).get("driver")
        if not driver:
            self._say("This target has no slider.", "warn")
            return
        if cmds.objExists(driver["control"]):
            cmds.select(driver["control"], replace=True)

    # ==================================================================
    # 3 Check and export
    # ==================================================================

    def _analyze_scene(self, *args, quiet=False):
        """Run the pre-export analysis; returns it (None on failure)."""
        if rig_source.rig_in_scene()["namespace"]:
            if not quiet:
                self._say("The rig is referenced here: check it in its own file.", "warn")
            return None
        started = time.time()
        if not quiet:
            self._say("Running the full check…")
            QtWidgets.QApplication.processEvents()
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            self._analysis = erm.scene_analysis(self._rig_name() or "rig", self._modules or rt.scene_modules())
            self._analysis_time = time.time()
        except Exception as exc:
            self._analysis = None
            if not quiet:
                self._say("The checks failed: {}".format(exc), "error")
            return None
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self._update_health()
        if self._module_pages.currentIndex() == 1:
            self._show_module_details()
        if not quiet:
            self._say("Full check done in {:.0f} s.".format(time.time() - started), "ok")
        return self._analysis

    def _fill_checks(self, issues):
        self._checks_tree.clear()
        for status, area, subject, message, select in issues:
            item = QtWidgets.QTreeWidgetItem([SEVERITY_WORDS.get(status, status), area, subject, message])
            item.setIcon(0, _dot(status))
            item.setForeground(3, QtGui.QColor(STATUS_COLORS.get(status, STATUS_COLORS["gray"])))
            item.setToolTip(3, message)
            item.setData(0, USER_ROLE, select)
            self._checks_tree.addTopLevelItem(item)
        for column in range(3):
            self._checks_tree.resizeColumnToContents(column)
        red = sum(1 for i in issues if i[0] == "red")
        orange = sum(1 for i in issues if i[0] == "orange")
        notes = sum(1 for i in issues if i[0] == "gray")
        when = (" Full check {}.".format(_when(self._analysis_time)) if self._analysis is not None else
                " Full check not run since the last change.")
        self._recheck_btn.setText("Run full check" if self._analysis is None else "Check again")
        if not issues:
            self._checks_summary.setText("Nothing to fix." + when)
        else:
            self._checks_summary.setText("{} error(s), {} to review, {} note(s).{}".format(red, orange, notes, when))

    def _select_check_subject(self, item, column=0):
        nodes = [n for n in (item.data(0, USER_ROLE) or []) if n and cmds.objExists(n)]
        if nodes:
            cmds.select(nodes, replace=True)

    def _remembered(self, key, default):
        name = self._OPTION_VARS[key]
        return cmds.optionVar(query=name) if cmds.optionVar(exists=name) else default

    def _save_export_fields(self):
        for key, field in (("rig_name", self._rig_name_field), ("filename", self._filename_field),
                           ("export_dir", self._export_dir_field)):
            cmds.optionVar(stringValue=(self._OPTION_VARS[key], field.text().strip()))

    def _on_export_field_edited(self):
        self._save_export_fields()
        self._clip_cache = {}
        self.refresh_module_list()          # the Unreal report lives next to the export
        self.refresh_blendshapes()
        self._update_clip_target()

    def _rig_name(self):
        return self._rig_name_field.text().strip()

    def _file_base(self):
        return self._filename_field.text().strip() or self._rig_name()

    def _fbx_path(self):
        folder, base = self._export_dir_field.text().strip(), self._file_base()
        return os.path.join(folder, base + ".fbx") if folder and base else None

    def _browse_export_dir(self):
        current = self._export_dir_field.text() or os.path.expanduser("~")
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose the export folder", current)
        if chosen:
            self._export_dir_field.setText(chosen)
            self._on_export_field_edited()

    def _export(self):
        modules = rt.scene_modules()
        if not modules:
            self._say("Tag at least one module first (Modules tab).", "warn")
            return
        export_dir, filename, rig_name = self._export_dir_field.text().strip(), self._file_base(), self._rig_name()
        if not export_dir or not rig_name:
            self._say("Set a rig name and a folder.", "warn")
            return
        self._modules = modules
        source = rig_source.rig_in_scene()
        if source["file"]:
            self._export_reference(source["file"], export_dir, filename, rig_name)
            return
        self._analyze_scene(quiet=True)
        errors = [i for i in self._issues() if i[0] == "red"]
        if errors:
            listed = "\n".join("• {} {}: {}".format(a, s, m) for _, a, s, m, _ in errors[:15])
            more = "\n… and {} more".format(len(errors) - 15) if len(errors) > 15 else ""
            answer = QtWidgets.QMessageBox.warning(
                self, "Export with errors?",
                "{} error(s) would make Unreal skip or get parts wrong:\n\n{}{}\n\nExport anyway?".format(
                    len(errors), listed, more),
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                self._tabs.setCurrentWidget(self._export_page)
                return
        self._save_export_fields()
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            fbx_path = erm.export(export_dir, filename, rig_name, modules)
        except Exception as exc:
            self._say("Export failed: {}".format(exc), "error")
            return
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self.refresh_module_list()
        self._update_clip_target()
        reviews = sum(1 for i in self._issues() if i[0] == "orange")
        self._export_result.setText(self._export_summary_text(0).replace("\n", "   ·   "))
        self._say("Exported {}{}.".format(fbx_path, " ({} item(s) to review)".format(reviews) if reviews else ""),
                  "ok")

    def _export_reference(self, rig_file, export_dir, filename, rig_name):
        """The rig is referenced: export its own file, in a background Maya."""
        self._say("Exporting {} in the background (the saved file, not this scene)…".format(
            os.path.basename(rig_file)))
        self.setEnabled(False)
        try:
            fbx_path, summary = rig_source.export_referenced_rig(
                rig_file, export_dir, filename, rig_name, pump=QtWidgets.QApplication.processEvents)
        except Exception as exc:
            self._say("Export failed: {}".format(exc), "error")
            return
        finally:
            self.setEnabled(True)
        self._save_export_fields()
        erm.LAST_EXPORT_SUMMARY.clear()
        erm.LAST_EXPORT_SUMMARY.update(summary)
        self.refresh_module_list()
        self._update_clip_target()
        self._export_result.setText(self._export_summary_text(0).replace("\n", "   ·   "))
        self._say("Exported {} from {}.".format(fbx_path, os.path.basename(rig_file)), "ok")

    def _export_summary_text(self, blendshape_count):
        summary = getattr(erm, "LAST_EXPORT_SUMMARY", {}) or {}
        lines = ["Modules: {}".format(summary.get("modules", "?")),
                 "Blendshape targets: {}".format(summary.get("blendshapes", blendshape_count))]
        expected = summary.get("shapes_expected", 0)
        if expected:
            line = "Controller shapes: {}/{} exported".format(summary.get("shapes_exported", 0), expected)
            failed = summary.get("shapes_failed") or []
            if failed:
                line += " ({} failed: Unreal uses default shapes for them)".format(len(failed))
            lines.append(line)
        poses = summary.get("poses")
        if poses:
            line = "Test poses for the Unreal pose check: {} ({} IK/FK switch(es))".format(
                poses["count"], poses["switches"])
            if poses["still"]:
                line += "; {} probe(s) move nothing in Maya".format(poses["still"])
            lines.append(line)
        elif summary:
            lines.append("Test poses: NOT written (see the Script Editor); the Unreal pose check will be skipped")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # The Unreal pose-check report next to the export
    # ------------------------------------------------------------------

    def _report_path(self):
        folder, base = self._export_dir_field.text().strip(), self._file_base()
        return os.path.join(folder, "{}.harness_report.json".format(base)) if folder and base else None

    def _load_report(self):
        path = self._report_path() if hasattr(self, "_export_dir_field") else None
        if not path or not os.path.isfile(path):
            self._update_report_label(None, path)
            return None
        try:
            with open(path) as handle:
                report = json.load(handle)
            report["_path"] = path
            report["_mtime"] = os.path.getmtime(path)
            fbx = path.replace(".harness_report.json", ".fbx")
            report["_stale"] = os.path.isfile(fbx) and os.path.getmtime(fbx) > report["_mtime"]
        except Exception:
            report = None
        self._update_report_label(report, path)
        return report

    def _update_report_label(self, report, path):
        if not hasattr(self, "_report_label"):
            return
        if not report:
            self._report_label.setText("Unreal pose check: no report yet ({}).".format(
                os.path.basename(path) if path else "set the export fields"))
            self._report_button.setEnabled(False)
            return
        text = "Unreal pose check ({}): {}".format(_when(report["_mtime"]), report.get("verdict", ""))
        if report.get("_stale"):
            text += "  (older than the last export: rebuild in Unreal to update it)"
        self._report_label.setText(text)
        self._report_button.setEnabled(True)

    def _open_report(self):
        if not self._report:
            return
        html = self._report["_path"].replace(".json", ".html")
        target = html if os.path.isfile(html) else self._report["_path"]
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(target))

    def _pose_check_for(self, module_name):
        """(text, status colour, tooltip) for a module from the last report."""
        if not self._report:
            return "", "gray", ""
        data = (self._report.get("by_module") or {}).get(module_name)
        if not data:
            return "not in report", "gray", "This module was not in the last Unreal pose check."
        tier = data.get("tier", "?")
        p = (data.get("position_cm") or {}).get("max", 0.0)
        r = (data.get("rotation_deg") or {}).get("max", 0.0)
        status = {"T0": "green", "T1": "green"}.get(tier, "red")
        tip = "Max error {:.3f} cm / {:.3f} deg over every pose (T1 = 0.1 cm / 0.5 deg).".format(p, r)
        straight = (self._report.get("straight_limb") or {}).get(module_name)
        if straight:
            tip += " Near-straight limb: raw {} cm on {}, {} cm unexplained.".format(
                straight["max_raw_cm"], straight["joint"], straight["max_unexplained_cm"])
        return "{}  ({:.3f} cm / {:.2f} deg)".format(tier, p, r), status, tip

    def _morph_check_for(self, morph):
        if not self._report:
            return "", "gray"
        data = ((self._report.get("blendshapes") or {}).get("targets") or {}).get(morph)
        if data is None:
            missing = morph in ((self._report.get("blendshapes") or {}).get("missing_curves") or [])
            return ("no curve in Unreal", "red") if missing else ("not in report", "gray")
        error = data.get("max_error")
        tolerance = (self._report.get("blendshapes") or {}).get("tolerance", 0.001)
        if error is None:
            return "not checked", "gray"
        return "max error {:.4f}".format(error), "green" if error <= tolerance else "red"

    # ==================================================================
    # 4 Animation
    # ==================================================================

    def _use_timeline_range(self):
        start, end = ea.playback_range()
        self._clip_start.setValue(int(round(start)))
        self._clip_end.setValue(int(round(end)))

    def _refresh_clip_rigs(self):
        """The rigs already exported, newest choice kept."""
        rigs = rig_source.find_rigs(self._export_dir_field.text().strip(), ea.default_export_dir())
        wanted = self._clip_rig.currentData() or (
            cmds.optionVar(query="kotsudoClipRig") if cmds.optionVar(exists="kotsudoClipRig") else None)
        paths = [path for path, _ in rigs]
        if wanted not in paths:
            manifest = self._own_manifest()
            base = ea.rig_base_name(manifest) if manifest else None
            same = [p for p in paths if os.path.splitext(os.path.basename(p))[0] == base]
            wanted = (same or paths or [None])[0]
        self._clip_rig.clear()
        for path, _ in rigs:
            self._clip_rig.addItem("{}   ({})".format(os.path.basename(path),
                                                      self._compact_path(os.path.dirname(path))), path)
        if wanted:
            self._clip_rig.setCurrentIndex(paths.index(wanted))

    def _on_clip_rig_chosen(self, *_):
        cmds.optionVar(stringValue=("kotsudoClipRig", self._clip_rig.currentData() or ""))
        self.refresh_animation()

    def _own_manifest(self):
        try:
            return ea.manifest_from_scene()
        except Exception:
            return None

    def _clip_export_dir(self):
        rig = self._clip_rig.currentData() if hasattr(self, "_clip_rig") else None
        if rig:
            return os.path.dirname(rig)         # clips live next to their rig
        text = self._export_dir_field.text().strip() if hasattr(self, "_export_dir_field") else ""
        return text or ea.default_export_dir()

    def _scene_manifest(self):
        rig = self._clip_rig.currentData() if hasattr(self, "_clip_rig") else None
        if rig and os.path.isfile(rig):
            manifest = rig_source.load_manifest(rig)
            if manifest:
                # The file name decides the clip's name, whatever the manifest was first called.
                return dict(manifest, poses_file=os.path.splitext(os.path.basename(rig))[0] + ".poses.json")
        return self._own_manifest()

    def _update_clip_target(self, manifest=None):
        if not hasattr(self, "_clip_target_label"):
            return
        manifest = manifest or self._scene_manifest()
        if manifest is None:
            self._clip_target_label.setText("Export the rig first (tab 3): the clip uses its manifest.")
            return
        clip = ea.sanitize_clip_name(self._clip_name_field.text())
        self._clip_target_label.setText("Writes {}.{}.anim.json{} in {}".format(
            ea.rig_base_name(manifest), clip, " and .fbx" if self._clip_bake_check.isChecked() else "",
            self._compact_path(self._clip_export_dir())))

    def _clip_records(self, base):
        """[(clip, json path, info)] of the clips exported for ``base``, newest first."""
        folder = self._clip_export_dir()
        out = []
        if not os.path.isdir(folder):
            return out
        prefix, suffix = base + ".", ".anim.json"
        for name in os.listdir(folder):
            if not (name.startswith(prefix) and name.endswith(suffix)):
                continue
            path = os.path.join(folder, name)
            mtime = os.path.getmtime(path)
            cached = self._clip_cache.get(path)
            if not cached or cached[0] != mtime:
                info = {}
                try:
                    with open(path) as handle:
                        document = json.load(handle)
                    timing = document.get("time") or {}
                    keys = sum(len(record.get("keys") or [])
                               for control in (document.get("controls") or {}).values()
                               for record in (control.get("channels") or {}).values())
                    info = {"start": timing.get("start"), "end": timing.get("end"), "fps": timing.get("fps"),
                            "keys": keys}
                except Exception as exc:
                    info = {"error": str(exc)}
                cached = (mtime, info)
                self._clip_cache[path] = cached
            out.append((name[len(prefix):-len(suffix)], path, cached[1], mtime))
        out.sort(key=lambda r: -r[3])
        return out

    def refresh_clips(self, manifest=None):
        self._clip_tree.clear()
        manifest = manifest or self._scene_manifest()
        # The clips are named after the rig FBX: the scene's manifest says which, else the export fields.
        base = ea.rig_base_name(manifest) if manifest else self._file_base()
        if not base:
            self._clips_hint.setText("")
            return
        rig_fbx = os.path.join(self._clip_export_dir(), base + ".fbx")
        rig_time = os.path.getmtime(rig_fbx) if os.path.isfile(rig_fbx) else None
        records = self._clip_records(base)
        for clip, path, info, mtime in records:
            if info.get("error"):
                frames, status, color = "?", "unreadable", "red"
            else:
                frames = "{:g}–{:g}".format(info["start"], info["end"]) if info.get("start") is not None else "?"
                if rig_time and rig_time > mtime:
                    status, color = "rig exported since: re-export", "orange"
                else:
                    status, color = "up to date", "green"
            item = QtWidgets.QTreeWidgetItem([clip, frames, _when(mtime), str(info.get("keys", "")), status])
            item.setIcon(0, _dot(color))
            item.setForeground(4, QtGui.QColor(STATUS_COLORS[color]))
            item.setData(0, USER_ROLE, (clip, info))
            item.setToolTip(0, path)
            self._clip_tree.addTopLevelItem(item)
        for column in range(4):
            self._clip_tree.resizeColumnToContents(column)
        self._clips_hint.setText("{} clip(s) in {}".format(len(records), self._compact_path(self._clip_export_dir()))
                                 if records else "No clip exported for {} yet.".format(base))

    def _load_clip_into_form(self):
        item = self._clip_tree.currentItem()
        if not item:
            self._say("Pick a clip in the list first.", "warn")
            return None
        clip, info = item.data(0, USER_ROLE)
        self._clip_name_field.setText(clip)
        if info.get("start") is not None:
            self._clip_start.setValue(int(round(info["start"])))
            self._clip_end.setValue(int(round(info["end"])))
        self._update_clip_target()
        return clip

    def _reexport_clip(self):
        if self._load_clip_into_form():
            self._export_clip()

    def refresh_animation(self):
        """The exported clips, and the controls whose channels are keyed or moved by something else."""
        if not hasattr(self, "_anim_tree"):
            return
        self._anim_tree.clear()
        self._refresh_clip_rigs()
        manifest = self._scene_manifest()
        self._update_clip_target(manifest)
        self.refresh_clips(manifest)
        if manifest is None:
            self._anim_summary.setText("Export the rig first (tab 3): the scan reads the rig's controls from it.")
            return
        try:
            import export_test_poses as etp
            rig_source.bind_manifest(manifest)
            controls = etp.manifest_controls(manifest)
            scan = ea.scan_animation(manifest, controls)
        except Exception as exc:
            self._anim_summary.setText(str(exc))
            return
        finally:
            erm.set_rig_namespace("")
        keyed_controls = keyed_channels = total_keys = 0
        for name, plan in sorted(scan["channels"].items()):
            keyed, keys, notes = [], 0, []
            for attribute, _, record in plan:
                if record["source"] == "keys":
                    keyed.append(attribute)
                    keys += int(cmds.keyframe(record["curve"], query=True, keyframeCount=True) or 0)
                elif record["source"] not in ("static", "driven_keys"):
                    notes.append("{}: {}".format(attribute, record["source"]))
            parents = scan["parents_animated"].get(name)
            if parents:
                notes.append("moved by " + ", ".join(erm._short_node_name(p) for p in parents))
            if not keyed and not notes:
                continue
            item = QtWidgets.QTreeWidgetItem([name, ", ".join(keyed), str(keys) if keys else "", "; ".join(notes)])
            item.setData(0, USER_ROLE, controls.get(name))
            self._anim_tree.addTopLevelItem(item)
            if keyed:
                keyed_controls += 1
                keyed_channels += len(keyed)
                total_keys += keys
        for column in range(4):
            self._anim_tree.resizeColumnToContents(column)
        text = "{} keyed control(s), {} channel(s), {} key(s) on {} control(s) in the manifest.".format(
            keyed_controls, keyed_channels, total_keys, len(controls))
        if scan["animated_parents"]:
            text += " Animated parents not rebuilt in Unreal: {} (their motion travels in the " \
                    "per-frame samples).".format(", ".join(erm._short_node_name(p) for p in scan["animated_parents"]))
        if not keyed_controls:
            text = "No keys on the rig's controls. " + text
        self._anim_summary.setText(text)

    def _select_anim_control(self, *args):
        item = self._anim_tree.currentItem()
        node = item.data(0, USER_ROLE) if item else None
        if node and cmds.objExists(node):
            cmds.select(node, replace=True)

    def _run_clip_export(self):
        """Export the clip from the tab's fields; returns export_animation's summary."""
        clip = ea.sanitize_clip_name(self._clip_name_field.text())
        cmds.optionVar(stringValue=("kotsudoClipName", clip))
        return ea.export_clip(self._scene_manifest() or ea.manifest_from_scene(), self._clip_export_dir(), clip,
                              float(self._clip_start.value()), float(self._clip_end.value()),
                              bake_fbx=self._clip_bake_check.isChecked())

    def _export_clip(self):
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            summary = self._run_clip_export()
        except Exception as exc:
            self._say("Clip export failed: {}".format(exc), "error")
            return
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self.refresh_animation()
        notes = summary.get("notes") or []
        self._say("Exported clip {}: frames {:g}–{:g}, {} key(s) on {} control(s){}.".format(
            os.path.basename(summary["json"]), summary["range"][0], summary["range"][1], summary["keys"],
            summary["keyed_controls"], "; {} note(s) in the Script Editor".format(len(notes)) if notes else ""),
            "warn" if notes else "ok")
        for note in notes:
            print("[Kotsudo]   {}".format(note))

    @staticmethod
    def _clip_summary_text(summary):
        lines = ["Frames {:g}-{:g} ({} at {:g} fps)".format(summary["range"][0], summary["range"][1],
                                                         summary["frames"], summary["fps"]),
                 "Keyed: {} channel(s) on {} control(s), {} key(s)".format(
                     summary["keyed_channels"], summary["keyed_controls"], summary["keys"]),
                 "Sidecar: {}".format(summary["json"])]
        if summary.get("fbx"):
            lines.append("Baked FBX: {}".format(summary["fbx"]))
        if summary.get("notes"):
            lines.append("")
            lines.append("Notes:")
            lines.extend("  " + note for note in summary["notes"][:12])
        return "\n".join(lines)

    def _on_tab_changed(self, index):
        widget = self._tabs.widget(index)
        if widget is self._export_page:
            self._update_health()
        elif "Blendshapes" in self._tabs.tabText(index):
            self.refresh_blendshapes()
        elif "Animation" in self._tabs.tabText(index):
            self.refresh_animation()


# Kept for scripts and tests written against the old window name.
RigTaggerWindow = KotsudoWindow


def show(dock=True):
    """Open the Kotsudo window (docked when Maya's UI is there); returns it."""
    for widget in QtWidgets.QApplication.allWidgets():
        if widget.objectName() in (KotsudoWindow.OBJECT_NAME, "rigTaggerToolWindow"):
            try:
                widget.close()
                widget.deleteLater()
            except Exception:
                pass
    if cmds is not None:
        try:
            if cmds.workspaceControl(WORKSPACE_CONTROL, query=True, exists=True):
                cmds.deleteUI(WORKSPACE_CONTROL)
        except Exception:
            pass
    dock = dock and _maya_main_window() is not None      # no docking without Maya's UI (mayapy)
    window = KotsudoWindow(parent=None if dock else _maya_main_window())
    if not dock:
        window.setWindowFlags(window.windowFlags() | QtCore.Qt.Window)
    try:
        window.show(dockable=dock, floating=True, width=900, height=780) if dock else window.show()
    except TypeError:
        QtWidgets.QWidget.show(window)
    return window
