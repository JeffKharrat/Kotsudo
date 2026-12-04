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


def _library(rig):
    library = rig.get_local_function_library()
    return library, rig.get_controller(library)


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
    """The rig's Kotsudo_StripPin<columns> function, built on first use."""
    cache = context.__dict__.setdefault("_kotsudo_functions", {})
    name = f"{FUNCTION_PREFIX}StripPin{columns}"
    if name in cache:
        return cache[name]
    rig = context.rig
    library, controller = _library(rig)
    if library.find_function(name) is not None:
        controller.remove_function_from_library(name, False, False)
    function = controller.add_function_to_library(name, True, unreal.Vector2D(0, 0), False, False)
    if function is None or str(function.get_name()) != name:
        raise RuntimeError(f"could not create the function '{name}'")
    _build_strip_pin_body(context, rig, function, columns)
    try:
        controller.set_node_category(function, "Kotsudo", False, False)
    except Exception:
        pass
    cache[name] = function
    return function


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
