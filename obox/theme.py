from __future__ import annotations

from typing import Literal

__all__ = [
    "Align",
    "Color",
    "Gap",
    "Justify",
    "Radius",
    "Size",
    "Variant",
    "align_class",
    "badge_classes",
    "button_classes",
    "gap_class",
    "grid_gap_class",
    "icon_class",
    "input_classes",
    "justify_class",
]

Color = Literal[
    "primary",
    "secondary",
    "success",
    "danger",
    "warning",
    "info",
    "blue",
    "azure",
    "indigo",
    "purple",
    "pink",
    "red",
    "orange",
    "yellow",
    "lime",
    "green",
    "teal",
    "cyan",
    "dark",
    "light",
    "muted",
]
Variant = Literal["default", "filled", "light", "outline", "ghost", "subtle"]
Size = Literal["xs", "sm", "md", "lg", "xl"]
Radius = Literal["xs", "sm", "md", "lg", "xl"]
Gap = Literal["none", "xs", "sm", "md", "lg", "xl"]
Align = Literal["start", "center", "end", "stretch", "baseline"]
Justify = Literal["start", "center", "end", "between", "around", "evenly"]

GAP_SCALE: dict[Gap, str] = {
    "none": "0",
    "xs": "1",
    "sm": "2",
    "md": "3",
    "lg": "4",
    "xl": "5",
}


def join_classes(*parts: str | None) -> str:
    return " ".join(part for part in parts if part)


def gap_class(gap: Gap) -> str:
    return f"gap-{GAP_SCALE[gap]}"


def grid_gap_class(gap: Gap) -> str:
    return f"g-{GAP_SCALE[gap]}"


def align_class(align: Align | None) -> str:
    return f"align-items-{align}" if align else ""


def justify_class(justify: Justify | None) -> str:
    return f"justify-content-{justify}" if justify else ""


def icon_class(name: str) -> str:
    return f"icon ti ti-{name.removeprefix('ti-')}"


def button_classes(
    color: Color = "primary",
    variant: Variant = "filled",
    size: Size = "md",
    radius: Radius = "sm",
    extra: str = "",
) -> str:
    if variant == "default":
        style = ""
    elif variant == "filled":
        style = f"btn-{color}"
    elif variant == "light":
        style = f"bg-{color}-lt"
    elif variant in ("ghost", "subtle"):
        style = f"btn-ghost-{color}"
    else:
        style = f"btn-{variant}-{color}"
    return join_classes("btn", f"btn-{size}", f"radius-{radius}", style, extra)


def badge_classes(
    color: Color = "primary",
    variant: Variant = "light",
    size: Size = "md",
    radius: Radius = "sm",
    extra: str = "",
) -> str:
    if variant == "outline":
        style = f"border border-{color} text-{color}"
    elif variant == "filled":
        style = f"bg-{color} text-white"
    else:
        style = f"bg-{color}-lt"
    return join_classes("badge", "gap-1", f"obox-{size}", f"radius-{radius}", style, extra)


def input_classes(size: Size = "md", radius: Radius = "sm", extra: str = "") -> str:
    return join_classes(f"form-control-{size}", f"radius-{radius}", extra)
