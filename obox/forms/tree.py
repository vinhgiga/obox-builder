"""Hierarchical choices backed by native form controls."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from html import escape
from typing import Any

from markupsafe import Markup

from obox.core.exceptions import ValidationError
from obox.forms.fields import ChoiceField
from obox.forms.widgets import Widget, _attrs


@dataclass(frozen=True, slots=True)
class TreeOption:
    value: str | int
    label: str
    disabled: bool = False


@dataclass(frozen=True, slots=True)
class TreeGroup:
    label: str
    children: Sequence[TreeGroup | TreeOption]


def _enabled_values(choices: Sequence[TreeGroup | TreeOption]) -> Iterator[str]:
    for choice in choices:
        if isinstance(choice, TreeGroup):
            yield from _enabled_values(choice.children)
        elif not choice.disabled:
            yield str(choice.value)


class _TreeSelect(Widget):
    allow_multiple_selected = True
    choices: Sequence[TreeGroup | TreeOption] = ()

    def render(self, name: str, value: Any, attrs: dict[str, Any] | None = None) -> Markup:
        attributes = {"id": f"id_{name}", **self.attrs, **(attrs or {})}
        field_id = escape(str(attributes["id"]), quote=True)
        label = escape(str(attributes.pop("label", name)))
        placeholder = escape(str(attributes.pop("placeholder", "") or ""))
        attributes.pop("required", None)
        attributes.pop("minlength", None)
        attributes.pop("maxlength", None)
        selected = {str(item) for item in value} if isinstance(value, (list, tuple)) else set()
        options = self._render_options(name, self.choices, selected, field_id)
        described_by = _attrs(
            {
                key: attributes[key]
                for key in ("aria-describedby", "aria-invalid")
                if key in attributes
            }
        )
        return Markup(  # noqa: S704 - attributes and all dynamic text are escaped.
            f'<fieldset class="obox-tree-select" data-tree-select {_attrs(attributes)}>'
            f'<legend id="{field_id}-label" class="form-label">{label}</legend>'
            '<div class="form-control obox-tree-control" data-tree-control hidden>'
            '<div class="obox-tree-chips" data-tree-chips></div>'
            f'<button type="button" class="obox-tree-trigger" popovertarget="{field_id}-panel"'
            f' aria-labelledby="{field_id}-label" {described_by}>'
            f'<span data-tree-placeholder>{placeholder}</span>'
            '<span class="obox-tree-chevron" aria-hidden="true"></span></button></div>'
            f'<div class="obox-tree-panel" id="{field_id}-panel" data-tree-panel>'
            '<input type="search" class="form-control" autocomplete="off" data-tree-search hidden>'
            f'<ul class="obox-tree-options">{options}</ul>'
            '<p class="text-secondary mb-0" data-tree-empty role="status"'
            f'{" hidden" if self.choices else ""}>No options available.</p></div></fieldset>'
        )

    def _render_options(
        self,
        name: str,
        choices: Sequence[TreeGroup | TreeOption],
        selected: set[str],
        prefix: str,
    ) -> str:
        rows = []
        for index, choice in enumerate(choices):
            label = escape(choice.label)
            if isinstance(choice, TreeGroup):
                branch_id = f"{prefix}-{index}"
                children = self._render_options(name, choice.children, selected, branch_id)
                rows.append(
                    '<li data-tree-group><div class="obox-tree-branch">'
                    '<button type="button" class="obox-tree-toggle" data-tree-toggle hidden'
                    f' aria-labelledby="{branch_id}-label" aria-controls="{branch_id}"'
                    ' aria-expanded="true"><span class="obox-tree-chevron"'
                    ' aria-hidden="true"></span></button>'
                    '<label class="obox-tree-label fw-medium">'
                    '<input type="checkbox" class="form-check-input" data-tree-all hidden>'
                    f'<span id="{branch_id}-label" data-tree-label>{label}</span></label></div>'
                    f'<ul id="{branch_id}" class="obox-tree-options">{children}</ul></li>'
                )
            else:
                attributes = _attrs(
                    {
                        "name": name,
                        "value": choice.value,
                        "checked": str(choice.value) in selected,
                        "disabled": choice.disabled,
                    }
                )
                rows.append(
                    '<li data-tree-option><label class="obox-tree-label">'
                    f'<input type="checkbox" class="form-check-input" {attributes}>'
                    f'<span data-tree-label>{label}</span></label></li>'
                )
        return "".join(rows)


class TreeChoiceField(ChoiceField):
    """Select multiple values from a tree of groups and options."""

    choices: list[TreeGroup | TreeOption]

    def __init__(
        self,
        *,
        choices: Sequence[TreeGroup | TreeOption] = (),
        placeholder: str | None = None,
        expand_all: bool = False,
        **kwargs: Any,
    ) -> None:
        widget = _TreeSelect({"placeholder": placeholder, "data-expand-all": expand_all})
        super().__init__(choices=choices, widget=widget, **kwargs)

    def clean(self, value: Any) -> list[str | int]:
        if not isinstance(value, (list, tuple)):
            raise ValidationError("Choose valid options.", code="invalid_choice")
        if self.required and not value:
            raise ValidationError("This field is required.", code="required")
        allowed = set(_enabled_values(self.choices))
        selected: dict[str, str | int] = {}
        for item in value:
            if not isinstance(item, (str, int)) or str(item) not in allowed:
                raise ValidationError("Choose valid options.", code="invalid_choice")
            selected.setdefault(str(item), item)
        return list(selected.values())
