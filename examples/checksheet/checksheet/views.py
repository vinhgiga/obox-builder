from obox import (
    CalendarView,
    CreateView,
    DeleteView,
    DetailView,
    Form,
    GridView,
    UpdateView,
    View,
    ViewNode,
    grid,
    route,
)
from obox import ui as c
from obox.query import Count, Month
from obox.ui import (
    Autocomplete,
    BarChart,
    Button,
    Card,
    DatePickerInput,
    Grid,
    Group,
    Inline,
    Link,
    MultiSelect,
    Save,
    SegmentedControl,
    Select,
    Stack,
    Stat,
    Table,
    Textarea,
)

from .models import Execution, Item, Schedule, Survey, Template
from .services import ExecutionService, ScheduleService, TemplateService  # noqa: F401


class ScheduleForm(Form):
    items = MultiSelect("Thiết bị", data=Item, required=True)
    template_id = Select("Biểu mẫu", data=Template, required=True)
    interval_pattern = Textarea("Chu kỳ", required=True, rows=3, maxlength=512)


@grid.action(
    "Thêm lịch",
    perm="checksheet.schedule.create",
    form=ScheduleForm,
    selection_field="items",
    submit_label="Lưu lịch",
)
async def add_schedules(selection, form):
    await ScheduleService.add_schedules(
        selection.ctx,
        selection.queryset,
        template_id=form.template_id,
        interval_pattern=form.interval_pattern,
    )


class ItemBase:
    model = Item


@route()
class ItemGrid(ItemBase, GridView):
    modal = True
    filterable = ["category"]
    search = ["code", "name"]
    actions = [add_schedules]


@route()
class ItemDetail(ItemBase, DetailView):
    pass


@route()
class ItemCreate(ItemBase, CreateView):
    pass


@route()
class ItemUpdate(ItemBase, UpdateView):
    pass


@route()
class ItemDelete(ItemBase, DeleteView):
    pass


class TemplateBase:
    model = Template


class TemplateForm(TemplateBase):
    inlines = [Inline("items", title="Hạng mục", fields=["order", "name"], dynamic=True)]


@route()
class TemplateGrid(TemplateBase, GridView):
    modal = True


@route()
class TemplateDetail(TemplateForm, DetailView):
    pass


@route()
class TemplateCreate(TemplateForm, CreateView):
    pass


@route()
class TemplateUpdate(TemplateForm, UpdateView):
    pass


@route()
class TemplateDelete(TemplateBase, DeleteView):
    pass


class ScheduleBase:
    model = Schedule


@route()
class ScheduleGrid(ScheduleBase, GridView):
    modal = True


@route()
class ScheduleDetail(ScheduleBase, DetailView):
    pass


@route()
class ScheduleCreate(ScheduleBase, CreateView):
    form_overrides = {"interval_pattern": Textarea()}


@route()
class ScheduleDelete(ScheduleBase, DeleteView):
    pass


@route()
class ExecutionCreate(CreateView):
    model = Execution
    fields = ["item_id", "template_id", "planned_date"]


@route()
class ExecutionDelete(DeleteView):
    model = Execution
    fields = ["planned_date"]

    def can_delete(self, ctx, obj):
        return obj.approved_at is None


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


class ExecutionBottomToolbar(ViewNode):
    all_ok = Button("Tất cả OK", fill={"items.*.status": "OK"})
    smart_fill = Button("Điền gợi ý", onclick=ExecutionService.smart_fill, variant="outline")
    approve = Save(
        "Phê duyệt",
        perm="checksheet.execution.approve",
        when=ExecutionService.APPROVABLE,
        onclick=ExecutionService.approve,
        message="Cần ngày kiểm tra và trạng thái cho mọi hạng mục",
    )

    def layout(self, ctx):
        return Group(justify="between")[
            Group(gap="sm")[
                self.all_ok,
                self.smart_fill,
                ctx.actions.save,
                ctx.actions.save_next("Lưu và thực hiện tiếp theo"),
                self.approve,
            ],
            ctx.actions.delete,
        ]


@route()
class ExecutionUpdate(Sheet, UpdateView):
    bottom_toolbar = ExecutionBottomToolbar

    def can_update(self, ctx, obj):
        return obj.approved_at is None


class ExecutionToolbar(ViewNode):
    category = c.TextInput(
        "Nhóm thiết bị",
        filter="item.category",
        icon="search",
        kind="search",
        placeholder="Nhóm thiết bị",
        size="sm",
    )
    clear = c.Button(
        icon="x",
        variant="light",
        size="sm",
        radius="xl",
        clear="item.category",
    )

    def layout(self, ctx):
        active = ctx.params.get("f.item.category")
        return Group(gap="xs")[
            self.category,
            self.clear(f"{ctx.locale.format(ctx.total or 0)} phiếu") if active else None,
        ]


@route()
class ExecutionGrid(GridView):
    toolbar = ExecutionToolbar
    label = "Danh sách"
    model = Execution
    fields = [
        "planned_date",
        "check_date",
        "item.code",
        "item.name",
        "template.name",
        "approved_by.display_name",
    ]
    filterable = ["planned_date", "check_date", "approved_at", "item.category"]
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
    filtering = ExecutionService.OVERDUE


@route()
class ExecutionCalendar(CalendarView):
    label = "Lịch"
    model = Execution
    modal = False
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
class Dashboard(View):
    label = "Tổng quan"
    overdue = Stat(
        title="Quá hạn thực hiện", data=Execution, where=ExecutionService.OVERDUE, drilldown=True
    )
    due = Stat(
        title="Đến hạn thực hiện", data=Execution, where=ExecutionService.DUE_TODAY, drilldown=True
    )
    pending = Stat(
        title="Chờ phê duyệt",
        data=Execution,
        where=ExecutionService.PENDING,
        drilldown=True,
        refresh_on=["checksheet.execution.*"],
    )
    monthly = BarChart(
        title="Phiếu kiểm tra theo tháng",
        data=Execution,
        x=Month("planned_date"),
        y=Count(),
        drilldown=True,
    )
    categories = BarChart(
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
        return Stack(gap="md")[
            Grid(gap="md")[v.overdue, v.due, v.pending],
            v.monthly,
            v.categories,
        ]


def search(ctx, queryset):
    v = ctx.values
    return {
        "planned_date": {"gte": v.period.start, "lte": v.period.end},
        "item": {"category": v.category, "code": {"in": v.devices}},
    }


@route()
class QueryView(View):
    label = "Tra cứu"
    period = DatePickerInput(required=True, mode="range", presets=["last_month", "this_month"])
    category = Select(data=Item, value="category", required=True)
    devices = MultiSelect(
        data=Item,
        value="code",
        text="name",
        keys=[category],
        required=True,
        where=lambda ctx, queryset: {"category": ctx.values.category},
    )
    submit = Button("Tìm kiếm", icon="search")
    results = Table(
        data=Execution,
        fields=[
            "item.code",
            "planned_date",
            "approved_by.display_name",
        ],
        keys=[period, category, devices, submit],
        where=search,
    )

    def layout(self, ctx):
        v = self
        return Stack(gap="md")[
            Card[Group(gap="sm")[v.period, v.category, v.devices, v.submit]],
            v.results,
        ]


@route()
class LookupView(View):
    label = "Tìm thiết bị"
    device = Autocomplete(
        data=Item,
        value="code",
        text="name",
        placeholder="Nhập mã hoặc tên thiết bị...",
    )


@route()
class SurveyGrid(GridView):
    fields = ["feedback"]
    model = Survey


@route(public=True)
class SurveyCreate(CreateView):
    fields = ["feedback"]
    model = Survey
