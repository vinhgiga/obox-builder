from obox import (
    CalendarView,
    CreateView,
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


class ItemBase:
    label = "Thiết bị"
    model = Item


@route()
class ItemGrid(ItemBase, GridView):
    modal = True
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
    label = "Biểu mẫu"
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
    before_update = TemplateService.prepare_orders


@route()
class TemplateDelete(TemplateBase, DeleteView):
    pass


class TemplateItemBase:
    label = "Hạng mục"
    model = TemplateItem


@route()
class TemplateItemGrid(TemplateItemBase, GridView):
    modal = True


@route()
class TemplateItemDetail(TemplateItemBase, DetailView):
    pass


@route()
class TemplateItemCreate(TemplateItemBase, CreateView):
    pass


@route()
class TemplateItemUpdate(TemplateItemBase, UpdateView):
    pass


@route()
class TemplateItemDelete(TemplateItemBase, DeleteView):
    pass


class ScheduleBase:
    label = "Lịch định kỳ"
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
    after_create = ScheduleService.generate


@route()
class ScheduleDelete(ScheduleBase, DeleteView):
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

    @staticmethod
    def can_delete(ctx, obj):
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
    all_ok = Button("Tất cả OK", fill=("[name$=-status]", "OK"))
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

    @staticmethod
    def can_update(ctx, obj):
        return obj.approved_at is None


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
        label="name",
        placeholder="Nhập mã hoặc tên thiết bị...",
    )


@route()
class SurveyGrid(GridView):
    fields = ["feedback"]
    model = Survey


@route(perm=None)
class SurveyCreate(CreateView):
    fields = ["feedback"]
    model = Survey
