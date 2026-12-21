from obox import (
    CalendarView,
    CreateView,
    CrudView,
    DeleteView,
    DetailView,
    GridView,
    Page,
    UpdateView,
    ViewNode,
    agg,
    chart,
    route,
)
from obox import ui as c
from obox.query import Count, Month
from obox.ui import (
    Action,
    Autocomplete,
    BulkAction,
    Button,
    Col,
    DatePickerInput,
    Inline,
    Link,
    MultiSelect,
    Pivot,
    PivotTable,
    Save,
    SegmentedControl,
    Select,
    Textarea,
)

from .forms import ScheduleForm
from .models import Execution, Item, Schedule, Survey, Template, TemplateItem
from .rules import ALL_OK, APPROVABLE, DUE_TODAY, OVERDUE, PENDING
from .services import (
    add_schedules,
    approve,
    create_items,
    generate,
    prepare_orders,
    purge_future,
    smart_fill,
)


@route
class ItemCrud(CrudView):
    label = "Thiết bị"
    model = Item
    filters = ["category"]
    bulk_actions = [
        BulkAction(
            "add_schedules",
            label="Thêm lịch",
            perm="checksheet.schedule.create",
            form=ScheduleForm,
            handler=add_schedules,
        )
    ]
    search = ["code", "name"]


@route
class TemplateCrud(CrudView):
    label = "Biểu mẫu"
    model = Template
    save_options = True
    inlines = [Inline("items", title="Hạng mục", fields=["order", "name"], dynamic=True)]
    before_update = prepare_orders


@route
class TemplateItemCrud(CrudView):
    label = "Hạng mục"
    model = TemplateItem


@route
class ScheduleCrud(CrudView):
    label = "Lịch định kỳ"
    model = Schedule
    actions = ("list", "create", "read", "delete")
    form_overrides = {"interval_pattern": Textarea()}
    after_create = generate
    before_delete = purge_future


@route
class ExecutionCreate(CreateView):
    model = Execution
    fields = ["item_id", "template_id", "planned_date"]
    after_create = create_items


@route
class ExecutionDelete(DeleteView):
    model = Execution
    fields = ["planned_date"]


class Sheet:
    labels = {"planned_date": "Ngày kế hoạch"}
    model = Execution
    template_name = "checksheet/sheet.html"
    fields = ["check_date"]
    readonly_fields = ["planned_date"]
    display_fields = ["template.name", "item.name", "approved_by.display_name"]
    inlines = [
        Inline(
            "items",
            title="Danh sách hạng mục kiểm tra",
            fields=["status", "attachments"],
            readonly_fields=["template_item.name"],
            widgets={"status": SegmentedControl(option_colors={"OK": "success", "NG": "danger"})},
        )
    ]


@route
class ExecutionRead(Sheet, DetailView):
    pass


@route
class ExecutionUpdate(Sheet, UpdateView):
    actions = [
        Button("Tất cả OK", client="obox.fill('[name$=-status]', 'OK')"),
        Action("smart_fill", label="Điền gợi ý", mode="patch", handler=smart_fill),
        Save(),
        Action(
            "approve",
            label="Phê duyệt",
            perm="checksheet.execution.approve",
            when=APPROVABLE,
            save_first=True,
            handler=approve,
            message="Cần ngày kiểm tra và trạng thái cho mọi hạng mục",
        ),
    ]


class ExecutionToolbar(ViewNode):
    template_name = "checksheet/execution_toolbar.html"
    category_input = c.TextInput(
        "Nhóm thiết bị",
        field_name="f.item.category",
        kind="search",
        placeholder="Nhóm thiết bị",
        size="sm",
    )
    submit = c.Button(
        "Lọc nhanh", icon=c.Icon("search"), variant="outline", size="sm", type="submit"
    )
    clear = c.Badge(icon=c.Icon("x"), variant="light", size="md", radius="xl")


@route(path="/app/execution")
class ExecutionGrid(GridView):
    toolbar = ExecutionToolbar
    label = "Danh sách"
    labels = {
        "planned_date": "Ngày kế hoạch",
        "check_date": "Ngày kiểm tra",
        "item.code": "Mã",
        "item.name": "Thiết bị",
        "template.name": "Biểu mẫu",
        "approved_by.display_name": "Người duyệt",
        "approved_at": "Ngày duyệt",
        "item.category": "Nhóm",
    }
    model = Execution
    modal = True
    fields = [
        "planned_date",
        "check_date",
        "item.code",
        "item.name",
        "template.name",
        "approved_by.display_name",
    ]
    filters = ["planned_date", "check_date", "approved_at", "item.category"]
    search = ["item.code", "item.name"]
    ordering = ["-planned_date"]
    row_actions = [
        Link(
            "checksheet.execution.update",
            label="Phê duyệt",
            perm="checksheet.execution.approve",
            when=APPROVABLE,
        )
    ]


@route(path="/app/execution/overdue", name="checksheet.execution.overdue")
class OverdueGrid(ExecutionGrid):
    label = "Quá hạn"
    where = OVERDUE


@route(path="/app/execution/calendar")
class ExecutionCalendar(CalendarView):
    label = "Lịch"
    model = Execution
    date_field = "planned_date"
    fields = ["item.code", "template.name"]
    day_actions = [
        Link("checksheet.execution.create", label="Một lần", initial={"planned_date": "{date}"}),
        Link(
            "checksheet.schedule.create",
            label="Định kỳ",
            initial={"interval_pattern": "DTSTART:{date}\nRRULE:FREQ=WEEKLY"},
        ),
    ]


@route
class Dashboard(Page):
    label = "Tổng quan"
    template_name = "checksheet/dashboard.html"
    overdue = agg.Number(title="Quá hạn thực hiện", data=Execution, where=OVERDUE, drilldown=True)
    due = agg.Number(title="Đến hạn thực hiện", data=Execution, where=DUE_TODAY, drilldown=True)
    pending = agg.Number(
        title="Chờ phê duyệt",
        data=Execution,
        where=PENDING,
        drilldown=True,
        refresh_on=["checksheet.execution.*"],
    )
    monthly = chart.Bar(
        title="Phiếu kiểm tra theo tháng",
        data=Execution,
        x=Month("planned_date"),
        y=Count(),
        drilldown=True,
    )
    categories = chart.Bar(
        title="Thiết bị theo nhóm",
        data=Item,
        x="category",
        y=Count(),
        order="-y",
        drilldown=True,
        refresh_every=300,
    )


def search(ctx, v):
    return {
        "planned_date": {"gte": v.period.start, "lte": v.period.end},
        "item": {"category": v.category, "code": {"in": v.devices}},
    }


@route
class QueryPage(Page):
    label = "Tra cứu"
    period = DatePickerInput(required=True, mode="range", presets=["last_month", "this_month"])
    category = Select(data=Item, value="category", required=True)
    devices = MultiSelect(
        data=Item,
        value="code",
        label="name",
        keys=[category],
        required=True,
        where=lambda ctx, v: {"category": v.category},
    )
    submit = Button("Tìm kiếm", icon="search")
    results = PivotTable(
        data=Execution,
        fields=[
            "item.code",
            Pivot(
                "items.template_item.name", cell="items.status", order="items.template_item.order"
            ),
            Col(ALL_OK, label="Overall", labels=("OK", "NG")),
            "approved_by.display_name",
        ],
        keys=[period, category, devices, submit],
        where=search,
    )


@route
class LookupPage(Page):
    label = "Tìm thiết bị"
    device = Autocomplete(data=Item, value="code", label="name")


@route
class SurveyCrud(CrudView):
    fields = ["feedback"]
    model = Survey
    perm = {"create": None}
