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
    route,
)
from obox import ui as c
from obox.query import Count, Month
from obox.ui import (
    Autocomplete,
    Bar,
    Button,
    Card,
    Col,
    DatePickerInput,
    Grid,
    Group,
    Inline,
    Link,
    MultiSelect,
    Number,
    Pivot,
    Save,
    SegmentedControl,
    Select,
    Stack,
    Table,
    Textarea,
)

from .models import Execution, Item, Schedule, Survey, Template, TemplateItem
from .services import ExecutionService, ScheduleService, TemplateService


class ScheduleModal(ViewNode):
    selection_name = "items"
    submit_label = "Lưu lịch"
    template_id = Select(
        "Biểu mẫu", data=Template, option_label="name", required=True, show_label=True
    )
    interval_pattern = Textarea(
        "Chu kỳ",
        required=True,
        show_label=True,
        rows=3,
        maxlength=512,
    )


@route()
class ItemCrud(CrudView):
    label = "Thiết bị"
    model = Item
    filters = ["category"]
    add_schedules = Button(
        "Thêm lịch",
        perm="checksheet.schedule.create",
        selection=True,
        form=ScheduleModal,
        onclick=ScheduleService.add_schedules,
    )
    search = ["code", "name"]


@route()
class TemplateCrud(CrudView):
    label = "Biểu mẫu"
    model = Template
    save_options = True
    inlines = [Inline("items", title="Hạng mục", fields=["order", "name"], dynamic=True)]
    before_update = TemplateService.prepare_orders


@route()
class TemplateItemCrud(CrudView):
    label = "Hạng mục"
    model = TemplateItem


@route()
class ScheduleCrud(CrudView):
    label = "Lịch định kỳ"
    model = Schedule
    actions = ("list", "create", "read", "delete")
    form_overrides = {"interval_pattern": Textarea()}
    after_create = ScheduleService.generate
    before_delete = ScheduleService.purge_future


@route()
class ExecutionCreate(CreateView):
    model = Execution
    fields = ["item_id", "template_id", "planned_date"]
    after_create = ExecutionService.create_items


@route()
class ExecutionDelete(DeleteView):
    model = Execution
    fields = ["planned_date"]


class Sheet:
    model = Execution
    template_name = "checksheet/sheet.html"
    readonly_fields = ["planned_date", "template.name", "item.name", "approved_by.display_name"]
    fields = [*readonly_fields, "check_date"]
    inlines = [
        Inline(
            "items",
            title="Danh sách hạng mục kiểm tra",
            fields=["status", "attachments"],
            readonly_fields=["template_item.name"],
            widgets={"status": SegmentedControl(option_colors={"OK": "success", "NG": "danger"})},
        )
    ]


@route()
class ExecutionRead(Sheet, DetailView):
    pass


@route()
class ExecutionUpdate(Sheet, UpdateView):
    all_ok = Button("Tất cả OK", fill=("[name$=-status]", "OK"))
    smart_fill = Button("Điền gợi ý", onclick=ExecutionService.smart_fill, variant="outline")
    save = Save()
    approve = Save(
        "Phê duyệt",
        perm="checksheet.execution.approve",
        when=ExecutionService.APPROVABLE,
        onclick=ExecutionService.approve,
        message="Cần ngày kiểm tra và trạng thái cho mọi hạng mục",
    )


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


@route()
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
            when=ExecutionService.APPROVABLE,
        )
    ]


@route(path="/checksheet/execution/overdue", name="checksheet.execution.overdue")
class OverdueGrid(ExecutionGrid):
    label = "Quá hạn"
    where = ExecutionService.OVERDUE


@route()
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


@route()
class Dashboard(Page):
    label = "Tổng quan"
    overdue = Number(
        title="Quá hạn thực hiện", data=Execution, where=ExecutionService.OVERDUE, drilldown=True
    )
    due = Number(
        title="Đến hạn thực hiện", data=Execution, where=ExecutionService.DUE_TODAY, drilldown=True
    )
    pending = Number(
        title="Chờ phê duyệt",
        data=Execution,
        where=ExecutionService.PENDING,
        drilldown=True,
        refresh_on=["checksheet.execution.*"],
    )
    monthly = Bar(
        title="Phiếu kiểm tra theo tháng",
        data=Execution,
        x=Month("planned_date"),
        y=Count(),
        drilldown=True,
    )
    categories = Bar(
        title="Thiết bị theo nhóm",
        data=Item,
        x="category",
        y=Count(),
        order="-y",
        drilldown=True,
        refresh_every=300,
    )

    def layout(self, ctx):
        v = self
        return Stack(
            Grid(v.overdue, v.due, v.pending, cols=3, gap="md"),
            v.monthly,
            v.categories,
            gap="md",
        )


def search(ctx, queryset):
    v = ctx.values
    return {
        "planned_date": {"gte": v.period.start, "lte": v.period.end},
        "item": {"category": v.category, "code": {"in": v.devices}},
    }


@route()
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
        where=lambda ctx, queryset: {"category": ctx.values.category},
    )
    submit = Button("Tìm kiếm", icon="search")
    results = Table(
        data=Execution,
        fields=[
            "item.code",
            Pivot(
                "items.template_item.name", cell="items.status", order="items.template_item.order"
            ),
            Col(ExecutionService.ALL_OK, label="Overall", labels=("OK", "NG")),
            "approved_by.display_name",
        ],
        keys=[period, category, devices, submit],
        where=search,
    )

    def layout(self, ctx):
        v = self
        return Stack(
            Card(Group(v.period, v.category, v.devices, v.submit, gap="sm")),
            v.results,
            gap="md",
        )


@route()
class LookupPage(Page):
    label = "Tìm thiết bị"
    device = Autocomplete(data=Item, value="code", label="name")


@route(perm={"create": None})
class SurveyCrud(CrudView):
    fields = ["feedback"]
    model = Survey
