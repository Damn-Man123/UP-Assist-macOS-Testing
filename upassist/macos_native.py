"""Small AppKit helpers for floating overlay windows and Space changes.

All imports are lazy so Windows tests and builds never load PyObjC. Property
changes never activate the application, change focus or switch Spaces."""
import ctypes

CAN_JOIN_ALL_SPACES = 1
MOVE_TO_ACTIVE_SPACE = 2
FULL_SCREEN_AUXILIARY = 256
NORMAL_WINDOW_LEVEL = 0
FLOATING_WINDOW_LEVEL = 3
FLOATING_MODES = ("Overlay", "Mini")


def _appkit():
    import AppKit
    return AppKit


def set_dock_visible(visible, *, kit=None):
    """Regular shows Dock and app menu bar; Accessory hides both."""
    kit = kit or _appkit()
    app = kit.NSApplication.sharedApplication()
    regular = getattr(kit, "NSApplicationActivationPolicyRegular", 0)
    accessory = getattr(kit, "NSApplicationActivationPolicyAccessory", 1)
    policy = regular if visible else accessory
    if app.activationPolicy() == policy:
        return True
    try:
        return bool(app.setActivationPolicy_(policy))
    except Exception:
        return False


def prepare_application(*, kit=None):
    """Start as an accessory app before the first Qt window is created."""
    try:
        return set_dock_visible(False, kit=kit)
    except Exception:
        return False


def window_plan(mode, pin=False):
    """Return (floating, collection behavior) for a macOS window mode.

    CanJoinAllSpaces and MoveToActiveSpace are mutually exclusive. Floating
    assistant windows join all Spaces and may appear beside full-screen apps;
    Desktop stays on its own Space. No excessive window levels are used."""
    floating = mode in FLOATING_MODES or (mode == "Desktop" and bool(pin))
    if mode in FLOATING_MODES:
        behavior = CAN_JOIN_ALL_SPACES | FULL_SCREEN_AUXILIARY
    else:
        behavior = 0
    return floating, behavior


def _ns_window(widget, objc_module=None):
    try:
        if objc_module is None:
            import objc as objc_module
        handle = widget.windowHandle()
        wid = int(handle.winId() if handle is not None else widget.winId())
        if not wid:
            return None
        try:
            view = objc_module.objc_object(c_void_p=wid)
        except TypeError:
            view = objc_module.objc_object(c_void_p=ctypes.c_void_p(wid))
        return view.window() if view is not None else None
    except Exception:
        return None


def apply_window(widget, mode, pin=False, *, kit=None, objc_module=None):
    """Apply level, Space behavior and deactivation visibility to an NSWindow."""
    kit = kit or _appkit()
    floating, behavior = window_plan(mode, pin)
    native = _ns_window(widget, objc_module)
    if native is None:
        return False
    level = (getattr(kit, "NSFloatingWindowLevel", FLOATING_WINDOW_LEVEL) if floating
             else getattr(kit, "NSNormalWindowLevel", NORMAL_WINDOW_LEVEL))
    if mode in FLOATING_MODES:
        behavior = (getattr(kit, "NSWindowCollectionBehaviorCanJoinAllSpaces", CAN_JOIN_ALL_SPACES)
                    | getattr(kit, "NSWindowCollectionBehaviorFullScreenAuxiliary",
                              FULL_SCREEN_AUXILIARY))
    else:
        behavior = 0
    try:
        native.setLevel_(level)
        native.setCollectionBehavior_(behavior)
        native.setHidesOnDeactivate_(False)
        return True
    except Exception:
        return False


def observe_space_changes(callback, *, kit=None):
    """Call callback on the main queue after the active Space changes."""
    try:
        kit = kit or _appkit()
        from Foundation import NSOperationQueue
        workspace = kit.NSWorkspace.sharedWorkspace()
        center = workspace.notificationCenter()
        name = getattr(kit, "NSWorkspaceActiveSpaceDidChangeNotification",
                       "NSWorkspaceActiveSpaceDidChangeNotification")

        def changed(_notification):
            try:
                callback()
            except Exception:
                pass

        return center.addObserverForName_object_queue_usingBlock_(
            name, None, NSOperationQueue.mainQueue(), changed)
    except Exception:
        return None


def unobserve_space_changes(token, *, kit=None):
    if token is None:
        return
    try:
        kit = kit or _appkit()
        kit.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(token)
    except Exception:
        pass
