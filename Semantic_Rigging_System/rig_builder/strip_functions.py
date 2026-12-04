"""Shared Control Rig functions for the strip setups (ribbons).

A ribbon joint sits on a point of a B-spline strip: its position, tangent
and width direction are fixed weighted sums of the strip's columns (see
modules/setup_ribbon.py). The maths is the same for every joint of every
ribbon of every rig; only the numbers change. So it is built ONCE per rig
as a function in the rig's function library:

    Kotsudo_StripPin<N>(C0..C<N-1>, H0..H<N-1>, W0.., D0.., Offset,
                        TangentAxis, WidthAxis, Bone)

* C  -- the N column transforms        H -- their rotated half-width vectors
* W  -- basis weights at the joint's U  D -- their derivatives (tangent)
* Offset -- joint rest x pin rest^-1   Bone -- the bone it writes

and each joint is one call node with its own inputs. Fewer nodes to place
(faster builds, smaller asset), one place to read or fix the maths, and the
function is rig-independent: any rig with the same kind of ribbon can use it.
"""

from typing import Any, cast

try:
    import unreal  # type: ignore
except ImportError:
    unreal = cast(Any, None)

from . import graph_utils, setup_math

FUNCTION_PREFIX = "Kotsudo_"
_IDENTITY = setup_math.transform([0.0, 0.0, 0.0, 1.0], [0.0, 0.0, 0.0])

# The functions live in ONE Control Rig asset that every built rig calls
# (public functions), instead of a copy in each rig. False: each rig keeps its
# own copy in its local function library (the earlier behaviour).
SHARED_FUNCTIONS = True
SHARED_LIBRARY_PATH = "/Game/RigBuilder/Kotsudo_Functions"


def _library(rig):
    library = rig.get_local_function_library()
    return library, rig.get_controller(library)


def _host(context):
    """(asset, library, controller) the functions are built in: the shared
    library asset (made on first use), or the rig itself."""
    host = context.__dict__.get("_kotsudo_host")
    if host is not None:
        return host
    asset = context.rig
    if SHARED_FUNCTIONS:
        assets = unreal.EditorAssetLibrary
        if assets.does_asset_exist(SHARED_LIBRARY_PATH):
            asset = assets.load_asset(SHARED_LIBRARY_PATH)
        else:
            asset = unreal.ControlRigBlueprintFactory.create_new_control_rig_asset(SHARED_LIBRARY_PATH)
        if asset is None:
            raise RuntimeError(f"could not open or create the function library {SHARED_LIBRARY_PATH}")
        try:
            context.__dict__["_kotsudo_host_recompile"] = asset.get_auto_vm_recompile()
            asset.set_auto_vm_recompile(False)
        except Exception:
            pass
    library, controller = _library(asset)
    host = (asset, library, controller)
    context.__dict__["_kotsudo_host"] = host
    return host


def _fingerprint(graph):
    """A short hash of a function body: its nodes (type and pin values) and
    links. Same maths, same hash -- whatever rig built it."""
    import hashlib
    lines = []

    def pins(pin, out):
        out.append(f"{pin.get_pin_path()}={pin.get_default_value()}")
        for sub in pin.get_sub_pins() or []:
            pins(sub, out)

    for node in sorted(graph.get_nodes() or [], key=lambda n: str(n.get_name())):
        struct = node.get_script_struct() if hasattr(node, "get_script_struct") else None
        lines.append(f"{node.get_name()}:{type(node).__name__}:{struct.get_name() if struct else ''}")
        if hasattr(node, "get_template_notation"):
            try:
                lines.append(str(node.get_notation()))
            except Exception:
                pass
        for pin in node.get_pins() or []:
            pins(pin, lines)
    for link in graph.get_links() or []:
        lines.append(f"{link.get_source_pin().get_pin_path()}->{link.get_target_pin().get_pin_path()}")
    return hashlib.sha1("\n".join(sorted(lines)).encode("utf-8")).hexdigest()[:6]


def get_function(context, name, build_body):
    """The function ``name`` (Kotsudo_...), built on first use in this build.

    ``build_body(asset, function)`` adds its pins and nodes. Shared: the body
    is built under a temporary name, then named after its fingerprint
    (``<name>_<hash>``). When a function of that name already exists (same
    maths, built by an earlier build of any rig), it is used and the new
    copy deleted. A function another rig calls is never removed or edited:
    Unreal deletes every call to a function removed from its library, in
    every rig."""
    cache = context.__dict__.setdefault("_kotsudo_functions", {})
    if name in cache:
        return cache[name]
    asset, library, controller = _host(context)
    build_name = f"{name}__Build" if SHARED_FUNCTIONS else name
    if library.find_function(build_name) is not None:
        controller.remove_function_from_library(build_name, False, False)
    function = controller.add_function_to_library(build_name, True, unreal.Vector2D(0, 0), False, False)
    if function is None or str(function.get_name()) != build_name:
        raise RuntimeError(f"could not create the function '{build_name}'")
    build_body(asset, function)
    if SHARED_FUNCTIONS:
        final = f"{name}_{_fingerprint(function.get_contained_graph())}"
        existing = library.find_function(final)
        if existing is not None:
            controller.remove_function_from_library(build_name, False, False)
            function = existing
        else:
            if not controller.rename_function(build_name, final, False, False):
                raise RuntimeError(f"could not name the function '{final}'")
            function = library.find_function(final)
            controller.mark_function_as_public(final, True, False, False)
            context.__dict__.setdefault("_kotsudo_new_functions", []).append(final)
    try:
        controller.set_node_category(function, "Kotsudo", False, False)
    except Exception:
        pass
    cache[name] = function
    return function


def finish_library(context, log):
    """Compile and save the shared library when this build added functions
    (before the rig compiles: its calls read the compiled functions)."""
    host = context.__dict__.get("_kotsudo_host")
    if not SHARED_FUNCTIONS or host is None:
        return
    asset = host[0]
    try:
        asset.set_auto_vm_recompile(context.__dict__.get("_kotsudo_host_recompile", True))
    except Exception:
        pass
    added = context.__dict__.get("_kotsudo_new_functions") or []
    used = sorted(str(f.get_name()) for f in (context.__dict__.get("_kotsudo_functions") or {}).values())
    if added:
        unreal.BlueprintEditorLibrary.compile_blueprint(asset)
        if not unreal.EditorAssetLibrary.save_loaded_asset(asset, False):
            log(f"[RigBuilder] Warning: could not save {SHARED_LIBRARY_PATH}; save it by hand.")
    log(f"[RigBuilder] Shared functions ({SHARED_LIBRARY_PATH}): {len(used)} used, {len(added)} new"
        + (f" ({', '.join(added)})" if added else "") + ".")


def remove_functions(rig):
    """Delete the Kotsudo functions of an earlier build. Call it while the
    rig's notifications still run (deleting while paused crashed the editor,
    see Builder._suspend_notifications). Returns the number removed."""
    removed = 0
    try:
        library, controller = _library(rig)
        for function in list(library.get_functions() or []):
            name = str(function.get_name())
            if name.startswith(FUNCTION_PREFIX) and controller.remove_function_from_library(name, False, False):
                removed += 1
    except Exception as exc:
        unreal.log_warning(f"[RigBuilder] Could not clear the Kotsudo functions: {exc}")
    return removed


def strip_pin(context, columns):
    """The Kotsudo_StripPin<columns> function, built on first use."""
    return get_function(context, f"{FUNCTION_PREFIX}StripPin{columns}",
                        lambda asset, function: _build_strip_pin_body(context, asset, function, columns))


def _build_strip_pin_body(context, rig, function, columns):
    contained = function.get_contained_graph()
    inner = rig.get_controller(contained)
    vector = ("FVector", "/Script/CoreUObject.Vector", "(X=0,Y=0,Z=0)")
    exposed = []
    for k in range(columns):
        exposed.append((f"C{k}", "FTransform", "/Script/CoreUObject.Transform", _IDENTITY))
    for k in range(columns):
        exposed.append((f"H{k}",) + vector)
    for k in range(columns):
        exposed.append((f"W{k}", "float", "", "0.0"))
    for k in range(columns):
        exposed.append((f"D{k}", "float", "", "0.0"))
    exposed += [("Offset", "FTransform", "/Script/CoreUObject.Transform", _IDENTITY),
                ("TangentAxis",) + vector, ("WidthAxis",) + vector,
                ("Bone", "FRigElementKey", "/Script/ControlRig.RigElementKey", "")]
    for pin_name, cpp_type, type_path, default in exposed:
        inner.add_exposed_pin(pin_name, unreal.RigVMPinDirection.INPUT, cpp_type, type_path, default, False, False)

    # The body: the same formulas as SetupRibbonModule.pin_frame_pins, with
    # every number an input instead of a constant.
    body = setup_math.Graph(context, "Pin")
    body.controller, body.model = inner, contained
    position = body.vsum([(f"Entry.C{k}.Translation", f"Entry.W{k}") for k in range(columns)])
    tangent = body.vsum([(f"Entry.C{k}.Translation", f"Entry.D{k}") for k in range(columns)])
    width = body.vsum([(f"Entry.H{k}", f"Entry.W{k}") for k in range(columns)])
    aim = body.aim(body.make_transform(position), "Entry.TangentAxis", tangent, "Entry.WidthAxis", width,
                   primary_is_direction=True)
    joint = body.make_absolute("Entry.Offset", aim)
    setter = body.node(("SetTransform",), "SetBone")
    body.feed(setter, ["Item"], "Entry.Bone")
    graph_utils.set_any_pin(inner, contained, setter, ["Space"], "GlobalSpace")
    graph_utils.set_any_pin(inner, contained, setter, ["bInitial", "Initial"], "False")
    body.feed(setter, ["Weight"], 1.0)
    graph_utils.set_any_pin(inner, contained, setter, ["bPropagateToChildren", "PropagateToChildren"], "False")
    body.feed(setter, ["Value", "Transform"], joint)
    graph_utils.connect_exec(inner, contained, "Entry", setter)
    graph_utils.connect_exec(inner, contained, setter, "Return")
    _lay_out(inner, contained)


def _lay_out(controller, model):
    """Columns by dependency depth, so the function reads left to right."""
    nodes = {str(n.get_name()): n for n in model.get_nodes() or []}
    depth = {}

    def depth_of(name, seen=()):
        if name in depth:
            return depth[name]
        sources = {str(link.get_source_pin().get_node().get_name())
                   for link in nodes[name].get_links() or []
                   if str(link.get_target_pin().get_node().get_name()) == name}
        sources -= set(seen) | {name}
        depth[name] = 1 + max((depth_of(s, seen + (name,)) for s in sources if s in nodes), default=-1)
        return depth[name]

    rows = {}
    for name in nodes:
        column = depth_of(name)
        rows.setdefault(column, []).append(name)
    for column, names in rows.items():
        for row, name in enumerate(sorted(names)):
            try:
                controller.set_node_position_by_name(name, unreal.Vector2D(column * 320.0, row * 220.0), False, False)
            except Exception:
                return


def call_strip_pin(graph, function, columns, halves, weights, d_weights, offset, frame, bone):
    """One joint: a call of the strip-pin function on the module's exec chain."""
    context = graph.context
    name = f"{graph.base}_{graph.count:03d}_StripPin"
    graph.count += 1
    node = graph.model.find_node(name) or graph.controller.add_function_reference_node(
        function, unreal.Vector2D(0, 0), name, False, False)
    if node is None:
        raise RuntimeError(f"could not place a call of '{function.get_name()}'")
    name = str(node.get_name())
    graph.nodes.append(name)
    for k, (column, half) in enumerate(zip(columns, halves)):
        graph.feed(name, [f"C{k}"], column)
        graph.feed(name, [f"H{k}"], half)
        graph.feed(name, [f"W{k}"], float(weights[k]))
        graph.feed(name, [f"D{k}"], float(d_weights[k]))
    graph.feed(name, ["Offset"], offset)
    graph.feed(name, ["TangentAxis"], list(frame["tangent_axis"]))
    graph.feed(name, ["WidthAxis"], list(frame["width_axis"]))
    graph_utils.set_key_pin(graph.controller, graph.model, name, ["Bone"], "Bone", bone)
    tail = context.get_exec_tail() or graph_utils.find_forwards_solve_node_name(graph.model)
    graph_utils.connect_exec(graph.controller, graph.model, tail, name)
    context.set_exec_tail(name)
    return name
