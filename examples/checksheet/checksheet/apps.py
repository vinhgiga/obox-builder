from obox import AppConfig, Tab


class ChecksheetConfig(AppConfig):
    tabs = [
        Tab(
            "Thực hiện",
            [
                "checksheet.execution.calendar",
                "checksheet.execution.list",
                "checksheet.execution.overdue",
                "checksheet.schedule.list",
            ],
        ),
        Tab("Thiết bị", ["checksheet.item.list", "checksheet.lookup.view"]),
        Tab("Biểu mẫu", ["checksheet.template.list", "checksheet.template_item.list"]),
        Tab("Thống kê", ["checksheet.dashboard.view", "checksheet.query.view"]),
    ]
