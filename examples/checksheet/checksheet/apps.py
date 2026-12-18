from obox import AppConfig, Tab

from .views import (
    Dashboard,
    ExecutionCalendar,
    ExecutionGrid,
    ItemCrud,
    LookupPage,
    OverdueGrid,
    QueryPage,
    ScheduleCrud,
    TemplateCrud,
    TemplateItemCrud,
)


class ChecksheetConfig(AppConfig):
    tabs = [
        Tab("Thực hiện", [ExecutionCalendar, ExecutionGrid, OverdueGrid, ScheduleCrud]),
        Tab("Thiết bị", [ItemCrud, LookupPage]),
        Tab("Biểu mẫu", [TemplateCrud, TemplateItemCrud]),
        Tab("Thống kê", [Dashboard, QueryPage]),
    ]
