from datetime import date
from decimal import Decimal

import pytest
from checksheet.models import Item
from obox import forms
from obox.auth import User
from starlette.datastructures import FormData


def positive_even(value):
    if value % 2:
        raise forms.ValidationError("Odd")


class Order(forms.Form):
    code = forms.CharField(max_length=5)
    amount = forms.IntegerField(min_value=1, validators=[positive_even])
    paid = forms.BooleanField(required=False)

    def clean_code(self):
        code = self.cleaned_data["code"].upper()
        if code == "BAD":
            raise forms.ValidationError("Reserved")
        return code

    def clean(self):
        if self.cleaned_data.get("paid") and self.cleaned_data.get("amount") == 2:
            raise forms.ValidationError("Minimum payment is 4")


def test_form():
    form = Order(initial={"amount": 6})
    assert not form.is_valid()
    assert not form.errors
    assert form.value("amount") == 6
    form.fields["amount"].validators.clear()
    invalid = Order({"code": "bad", "amount": "3"})
    assert invalid.errors == {"code": ["Reserved"], "amount": ["Odd"]}
    assert invalid.cleaned_data == {"paid": False}
    assert not Order({}).is_valid()
    assert Order({"code": " a ", "paid": "on", "amount": "2"}).non_field_errors()
    valid = Order({"code": " a ", "amount": "4", "other": "x"})
    assert valid.is_valid()
    assert valid.cleaned_data == {"code": "A", "amount": 4, "paid": False}


def test_field_types():
    class Example(forms.Form):
        day = forms.DateField()
        price = forms.DecimalField()
        tags = forms.MultipleChoiceField(choices=[(1, "one"), (2, "two")])
        locked = forms.CharField(disabled=True, initial="safe")

    data = FormData(
        [
            ("day", "2026-01-01"),
            ("price", "1.23"),
            ("tags", "1"),
            ("tags", "2"),
            ("locked", "unsafe"),
        ]
    )
    form = Example(data)
    assert form.is_valid()
    assert form.cleaned_data == {
        "day": date(2026, 1, 1),
        "price": Decimal("1.23"),
        "tags": [1, 2],
        "locked": "safe",
    }
    assert Example({"tags": ["3"], "price": "NaN", "day": "no"}).errors.keys() == {
        "tags",
        "price",
        "day",
    }


async def test_model_form(client):
    class ItemForm(forms.ModelForm):
        class Meta:
            model = Item
            fields = ["category", "code", "name"]
            widgets = {"name": forms.Textarea}

    async with client.reg.database.session() as session:
        new = ItemForm({"name": "Motor", "category": "B", "code": "BX", "id": "100"})
        item = new.save(session)
        await session.flush()
        assert item.id != 100
        edit = ItemForm(instance=item)
        assert edit.value("name") == "Motor"
        assert isinstance(edit.fields["name"].widget, forms.Textarea)
        invalid = ItemForm({"category": "C"}, instance=item)
        with pytest.raises(ValueError, match="invalid"):
            invalid.save()
        assert item.category == "B"
        assert (
            ItemForm({"category": "C", "name": "Fan", "code": "BX"}, instance=item).save() is item
        )
        assert item.name == "Fan"


def test_model_limits():
    class Profile(forms.ModelForm):
        class Meta:
            model = User
            fields = ["email", "is_active"]

    user = Profile({"is_superuser": "on"}).save()
    assert user.email is None
    assert user.is_active is False
    assert not user.is_superuser
    for key in ["id", "created_at"]:
        Profile.Meta.fields = [key]
        with pytest.raises(ValueError, match="not editable"):
            Profile()


def test_formset():
    class UniqueOrders(forms.FormSet):
        def clean(self):
            codes = [row.cleaned_data["code"] for row in self if row.cleaned_data]
            if len(codes) != len(set(codes)):
                raise forms.ValidationError("Duplicate")

    orders = forms.formset_factory(Order, formset=UniqueOrders, min_num=1, max_num=2)
    blank = orders(prefix="o")
    assert not blank.is_valid()
    assert len(blank.forms) == 2
    data = {**blank.management_form, "o-0-code": "a", "o-0-amount": "4"}
    bound = orders(data, prefix="o")
    assert bound.is_valid()
    assert bound.cleaned_data[1] == {}
    data.update({"o-1-amount": "4", "o-1-code": "A"})
    assert orders(data, prefix="o").non_form_errors() == ["Duplicate"]
    data["o-1-code"] = ""
    assert "code" in orders(data, prefix="o").errors[1]
    assert not orders({}).is_valid()
    for count in ["bad", "-1", "999999999", "0"]:
        data["o-TOTAL_FORMS"] = count
        assert orders(data, prefix="o").non_form_errors()


async def test_render_formset(client):
    orders = forms.formset_factory(Order, extra=1)
    data = {**orders().management_form, "form-0-code": "<x>"}
    template = client.reg.env.from_string(
        '{% from "forms.html" import render_formset with context %}{{ render_formset(rows) }}'
    )
    html = template.render(rows=orders(data), _=str)
    assert 'name="form-TOTAL_FORMS"' in html
    assert 'name="form-0-code"' in html
    assert "&lt;x&gt;" in html
    assert "This field is required." in html


async def test_field_macros(client):
    template = client.reg.env.from_string("""
        {% from "forms.html" import text_input, radio_group with context %}
        {{ text_input("title", "Title", id="custom", attrs={"data-test": "<x>"},
                      description="Help", error="Invalid", required=true) }}
        {{ radio_group("scope", {"this": "This", "series": "Series"}, "Phạm vi",
                       value="this", option_descriptions={"series": note}, disabled=true) }}
    """)
    html = template.render(_=str, note="<note>")
    assert 'for="custom"' in html
    assert 'data-test="&lt;x&gt;"' in html
    assert 'aria-describedby="custom-help"' in html
    assert 'aria-invalid="true"' in html
    assert 'data-radio-group disabled' in html
    assert "Phạm vi" in html
    assert html.count("checked") == 1
    assert 'value="this"' in html
    assert 'for="radio-scope-2"' in html
    assert "&lt;note&gt;" in html


async def test_radio_form(client):
    class Survey(forms.Form):
        answer = forms.ChoiceField(
            label="Answer",
            choices=[(0, "No"), (1, "Yes")],
            widget=forms.RadioGroup(option_descriptions={"0": "Skip"}),
        )

    template = client.reg.env.from_string(
        '{% from "forms.html" import render_form with context %}{{ render_form(form) }}'
    )
    form = Survey({"row-answer": "0"}, prefix="row")
    html = template.render(form=form, _=str)
    assert form.cleaned_data == {"answer": 0}
    assert 'id="radio-row-answer-1"' in html
    assert html.count("checked") == 1
    assert 'aria-describedby="radio-row-answer-1-help"' in html
    assert "Skip" in html
    invalid = Survey({"answer": "2"})
    html = template.render(form=invalid, _=str)
    assert "Select a valid choice." in html
    assert "checked" not in html
    assert 'aria-invalid="true"' in html
    assert "required" in html


async def test_custom_widget(client):
    class UpperInput(forms.TextInput):
        def value_from_data(self, data, name):
            return data.get(name, "").upper()

    class Contact(forms.Form):
        title = forms.CharField(widget=UpperInput(kind="textarea"))
        email = forms.EmailField()

    template = client.reg.env.from_string(
        '{% from "forms.html" import render_form with context %}{{ render_form(form) }}'
    )
    form = Contact({"title": "test", "email": "invalid"})
    html = template.render(form=form, _=str)
    assert ">TEST</textarea>" in html
    assert 'type="email"' in html
    assert "required</span>" not in html
    assert form.errors == {"email": ["Enter a valid email address."]}
    assert form.cleaned_data == {"title": "TEST"}


def test_add_error_and_initial_count():
    form = Order({"code": "abc", "amount": "4"})
    form.add_error("code", "Already used")
    assert not form.is_valid()
    assert "code" not in form.cleaned_data
    rows = forms.formset_factory(Order, extra=0)
    initial = [{"code": "abc", "amount": 4}]
    data = rows(initial=initial).management_form
    assert rows(data, initial=initial).errors[0]["code"]
    data["form-INITIAL_FORMS"] = 0
    assert rows(data, initial=initial).non_form_errors()
