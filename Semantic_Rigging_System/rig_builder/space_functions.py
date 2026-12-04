"""A shared Control Rig function for enum space switches.

Maya's space switch (the "space" enum on a controller) blends N targets
with weights "1 when space == i, else 0". Built inline, every switched
control places a constraint, and per target a channel getter, an Equals
and a Select: 16 nodes for five spaces, on about forty controls of V11.
Built as a function, the maths lives once in the rig's function library:

    Kotsudo_Space_<Constraint>_<N>(Space, Child, MaintainOffset,
                                   P0..P<N-1>, V0..V<N-1>)

* Space -- the controller's enum channel      Child -- the space null
* P     -- the N target items (nulls / controls / bones)
* V     -- the enum value that selects each target (Maya's compare value)

and each switched control is one call (plus one channel getter). Nothing in
it names this rig, so any rig's enum space switch can call it.
"""

from typing import Any, cast

try:
    import unreal  # type: ignore
except ImportError:
    unreal = cast(Any, None)

from . import graph_utils, setup_math, strip_functions

_KEY = ("FRigElementKey", "/Script/ControlRig.RigElementKey", "")


def enum_switch(parents, name):
    """(control, attr, [compare values]) when every weight is Maya's plain
    enum switch on one channel ("== v ? 1 : 0"), else None."""
    channel, values = None, []
    for _key, weight in parents:
        ops = weight.get("ops") or []
        if "attr" not in weight or len(ops) != 1:
            return None
        op = ops[0]
        if (op.get("op") != "compare" or op.get("test") != "eq"
                or float(op.get("true", 1.0)) != 1.0 or float(op.get("false", 0.0)) != 0.0):
            return None
        this = (weight.get("control"), weight.get("attr"))
        if channel is not None and this != channel:
            return None
        channel = this
        values.append(float(op.get("value", 0.0)))
    return (channel[0], channel[1], values) if channel else None


def space_switch(context, unit, count):
    """The rig's space-switch function for ``unit`` with ``count`` targets."""
    cache = context.__dict__.setdefault("_kotsudo_functions", {})
    short = unit.__name__.replace("RigUnit_", "")
    name = f"{strip_functions.FUNCTION_PREFIX}Space_{short}_{count}"
    if name in cache:
        return cache[name]
    rig = context.rig
    library, controller = strip_functions._library(rig)
    if library.find_function(name) is not None:
        controller.remove_function_from_library(name, False, False)
    function = controller.add_function_to_library(name, True, unreal.Vector2D(0, 0), False, False)
    if function is None or str(function.get_name()) != name:
        raise RuntimeError(f"could not create the function '{name}'")
    _build_body(context, rig, function, unit, count)
    try:
        controller.set_node_category(function, "Kotsudo", False, False)
    except Exception:
        pass
    cache[name] = function
    return function


def _build_body(context, rig, function, unit, count):
    graph = function.get_contained_graph()
    inner = rig.get_controller(graph)
    exposed = [("Space", "float", "", "0.0"), ("Child",) + _KEY, ("MaintainOffset", "bool", "", "False")]
    exposed += [(f"P{k}",) + _KEY for k in range(count)]
    exposed += [(f"V{k}", "float", "", "0.0") for k in range(count)]
    for pin_name, cpp_type, type_path, default in exposed:
        inner.add_exposed_pin(pin_name, unreal.RigVMPinDirection.INPUT, cpp_type, type_path, default, False, False)

    # Same nodes as the inline build (context.blended_space + driver_ops'
    # compare): the constraint, then per target Equals -> Select.
    body = setup_math.Graph(context, "Space")
    body.controller, body.model = inner, graph
    node = "Constraint"
    graph_utils.create_unit_node(inner, graph, node, unit, unreal.Vector2D(0, 0))
    body.feed(node, ["Child"], "Entry.Child")
    body.feed(node, ["bMaintainOffset", "MaintainOffset"], "Entry.MaintainOffset")
    body.feed(node, ["Weight"], 1.0)
    from . import constraints
    for k in range(count):
        if not constraints._insert_array_element(inner, graph, f"{node}.Parents"):
            raise RuntimeError("the constraint's Parents pin is not available")
        base = f"{node}.Parents.{k}"
        body.feed(base, ["Item"], f"Entry.P{k}")
        equals = body.node(("MathFloatEquals",), "Equals")
        body.feed(equals, ["A"], "Entry.Space")
        body.feed(equals, ["B"], f"Entry.V{k}")
        select = body.node(("MathFloatSelectBool",), "Select")
        body.feed(select, ["Condition"], body.out(equals))
        body.feed(select, ["IfTrue"], 1.0)
        body.feed(select, ["IfFalse"], 0.0)
        body.feed(base, ["Weight"], body.out(select))
    graph_utils.connect_exec(inner, graph, "Entry", node)
    graph_utils.connect_exec(inner, graph, node, "Return")
    strip_functions._lay_out(inner, graph)


def call_space_switch(context, function, node, child, items, values, maintain_offset):
    """Place the call ``node``; ``items`` are (type, name) per target."""
    controller, model = context.graph_controller, context.model
    call = model.find_node(node) or controller.add_function_reference_node(
        function, unreal.Vector2D(0, 0), node, False, False)
    if call is None:
        raise RuntimeError(f"could not place a call of '{function.get_name()}'")
    node = str(call.get_name())
    graph_utils.set_key_pin(controller, model, node, ["Child"], "Null", child)
    graph_utils.set_any_pin(controller, model, node, ["MaintainOffset"], "True" if maintain_offset else "False")
    for k, ((item_type, item_name), value) in enumerate(zip(items, values)):
        graph_utils.set_key_pin(controller, model, node, [f"P{k}"], item_type, item_name)
        graph_utils.set_any_pin(controller, model, node, [f"V{k}"], f"{float(value):.9g}")
    return node
