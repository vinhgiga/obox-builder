from obox import (
    CalendarPage,
    CreatePage,
    DeletePage,
    DetailPage,
    Form,
    GridPage,
    Page,
    UpdatePage,
    ViewNode,
    grid,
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

from .models import Execution, Item, Schedule, Survey, Template
from .services import ExecutionService, ScheduleService, TemplateService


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
async def add_schedules(ctx, queryset, form):
    await ScheduleService.add_schedules(
        ctx,
        queryset,
        template_id=form.template_id,
        interval_pattern=form.interval_pattern,
    )


class ItemBase:
    model = Item


@route()
class ItemGrid(ItemBase, GridPage):
    modal = True
    filters = ["category"]
    search = ["code", "name"]
    actions = [add_schedules]


@route()
class ItemDetail(ItemBase, DetailPage):
    pass


@route()
class ItemCreate(ItemBase, CreatePage):
    pass


@route()
class ItemUpdate(ItemBase, UpdatePage):
    pass


@route()
class ItemDelete(ItemBase, DeletePage):
    pass


class TemplateBase:
    model = Template


class TemplateForm(TemplateBase):
    inlines = [Inline("items", title="Hạng mục", fields=["order", "name"], dynamic=True)]


@route()
class TemplateGrid(TemplateBase, GridPage):
    modal = True


@route()
class TemplateDetail(TemplateForm, DetailPage):
    pass


@route()
class TemplateCreate(TemplateForm, CreatePage):
    pass


@route()
class TemplateUpdate(TemplateForm, UpdatePage):
    async def before_update(self, ctx, obj):
        await TemplateService.prepare_orders(ctx, obj)


@route()
class TemplateDelete(TemplateBase, DeletePage):
    pass


class ScheduleBase:
    model = Schedule


@route()
class ScheduleGrid(ScheduleBase, GridPage):
    modal = True


@route()
class ScheduleDetail(ScheduleBase, DetailPage):
    pass


@route()
class ScheduleCreate(ScheduleBase, CreatePage):
    form_overrides = {"interval_pattern": Textarea()}

    async def after_create(self, ctx, obj):
        await ScheduleService.generate(ctx, obj)


@route()
class ScheduleDelete(ScheduleBase, DeletePage):
    async def before_delete(self, ctx, obj):
        await ScheduleService.purge_future(ctx, obj)


@route()
class ExecutionCreate(CreatePage):
    model = Execution
    fields = ["item_id", "template_id", "planned_date"]

    async def after_create(self, ctx, obj):
        await ExecutionService.create_items(ctx, obj)


@route()
class ExecutionDelete(DeletePage):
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
class ExecutionRead(Sheet, DetailPage):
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
class ExecutionUpdate(Sheet, UpdatePage):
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
class ExecutionGrid(GridPage):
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
class ExecutionCalendar(CalendarPage):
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
class QueryPage(Page):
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
        return Stack(gap="md")[
            Card[Group(gap="sm")[v.period, v.category, v.devices, v.submit]],
            v.results,
        ]


@route()
class LookupPage(Page):
    label = "Tìm thiết bị"
    device = Autocomplete(
        data=Item,
        value="code",
        text="name",
        placeholder="Nhập mã hoặc tên thiết bị...",
    )


@route()
class SurveyGrid(GridPage):
    fields = ["feedback"]
    model = Survey


@route(public=True)
class SurveyCreate(CreatePage):
    fields = ["feedback"]
    model = Survey
