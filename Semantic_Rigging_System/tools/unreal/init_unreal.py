"""Runs at editor startup: adds the Kotsudo window's toolbar button and menu
(see Semantic_Rigging_System/tools/unreal/kotsudo_menu.py and kotsudo_window.py)."""
import sys

KOTSUDO_TOOLS = r"E:/Kotsudo/Semantic_Rigging_System/tools/unreal"
if KOTSUDO_TOOLS not in sys.path:
    sys.path.append(KOTSUDO_TOOLS)
try:
    import kotsudo_menu
    kotsudo_menu.register()
except Exception as exc:  # never block the editor start
    import unreal
    unreal.log_warning(f"[Kotsudo] Menu not added: {exc}")
else:
    # A Kotsudo tab restored by the editor layout comes back empty: fill it
    # once the editor has drawn a few frames.
    import unreal
    _frames = {"left": 60, "handle": None}

    def _restore(_delta):
        _frames["left"] -= 1
        if _frames["left"] > 0:
            return
        unreal.unregister_slate_post_tick_callback(_frames["handle"])
        try:
            import kotsudo_window
            kotsudo_window.rebuild_if_open()
        except Exception as exc:
            unreal.log_warning(f"[Kotsudo] Window not restored: {exc}")

    _frames["handle"] = unreal.register_slate_post_tick_callback(_restore)
