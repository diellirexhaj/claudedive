"""Read the controls of the active window through Windows UI Automation.

A screenshot only shows pixels; this lists what the buttons, fields, tabs and
links actually are, with the exact point to click. Needs the optional
``uiautomation`` package; without it ``elements`` raises RuntimeError and the
agent falls back to screenshots.
"""

from __future__ import annotations

import time

# Control types worth listing, in the order they are most useful to click.
_INTERACTIVE = {
    "ButtonControl": "button", "EditControl": "field", "ComboBoxControl": "dropdown",
    "CheckBoxControl": "checkbox", "RadioButtonControl": "radio", "HyperlinkControl": "link",
    "MenuItemControl": "menu item", "TabItemControl": "tab", "ListItemControl": "item",
    "TreeItemControl": "tree item", "SplitButtonControl": "button", "SliderControl": "slider",
    "DocumentControl": "document", "DataItemControl": "row", "HeaderItemControl": "header",
}
_TEXT = {"TextControl": "text"}


def elements(max_items: int = 120, budget: float = 4.0, include_text: bool = False,
             name_filter: str = "") -> tuple[dict, list[dict]]:
    """``(window, items)`` for the foreground window.

    ``window`` is ``{"title", "rect"}``; each item is
    ``{"role", "name", "x", "y", "value"}`` with the centre in REAL screen
    pixels. Stops after ``max_items`` or ``budget`` seconds.
    """
    try:
        import uiautomation as auto
    except Exception as exc:  # not installed, or COM failed to start
        raise RuntimeError(f"UI Automation is not available ({exc})") from exc

    want = (name_filter or "").strip().lower()
    deadline = time.monotonic() + budget
    with auto.UIAutomationInitializerInThread():
        root = auto.GetForegroundControl()
        if root is None:
            raise RuntimeError("No active window")
        top = root.GetTopLevelControl() or root
        wr = top.BoundingRectangle
        window = {"title": top.Name or "", "rect": (wr.left, wr.top, wr.right, wr.bottom)}
        items: list[dict] = []
        seen: set[tuple] = set()
        stack = [(top, 0)]
        while stack and len(items) < max_items and time.monotonic() < deadline:
            ctrl, depth = stack.pop()
            try:
                kind = ctrl.ControlTypeName
                role = _INTERACTIVE.get(kind) or (_TEXT.get(kind) if include_text else None)
                if role and not ctrl.IsOffscreen:
                    name = (ctrl.Name or "").strip()
                    r = ctrl.BoundingRectangle
                    w, h = r.right - r.left, r.bottom - r.top
                    if w > 2 and h > 2 and (name or role in ("field", "dropdown")):
                        if not want or want in name.lower():
                            value = ""
                            if role in ("field", "dropdown"):
                                try:
                                    value = (ctrl.GetValuePattern().Value or "")[:80]
                                except Exception:
                                    value = ""
                            key = (role, name, r.left, r.top)
                            if key not in seen:
                                seen.add(key)
                                items.append({"role": role, "name": name[:100],
                                              "x": (r.left + r.right) // 2,
                                              "y": (r.top + r.bottom) // 2, "value": value})
                if depth < 40:
                    children = ctrl.GetChildren()
                    for child in reversed(children):
                        stack.append((child, depth + 1))
            except Exception:
                continue
        return window, items
