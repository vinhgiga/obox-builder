from obox import AppConfig, Menu


class ChecksheetConfig(AppConfig):
    name = "checksheet"
    permissions = ["checksheet.execution.all"]
    menu = [
        Menu("Thực hiện")[
            "checksheet.execution.calendar",
            "checksheet.execution.grid",
            "checksheet.execution.overdue",
            "checksheet.schedule.grid",
        ],
        Menu("Thiết bị")["checksheet.item.grid", "checksheet.lookup.view"],
        Menu("Biểu mẫu")["checksheet.template.grid"],
        Menu("Thống kê")["checksheet.dashboard.view", "checksheet.query.view"],
    ]
