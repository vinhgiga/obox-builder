import os

DEBUG = True
PERMISSIONS = ["checksheet.execution.all"]
INSTALLED_APPS = ["obox.auth", "obox.files", "checksheet"]
DATABASES = {"default": os.getenv("OBOX_DB", "sqlite+aiosqlite:///db.sqlite3")}
AUTH_BACKEND = "obox.auth.PasswordBackend"
PASSWORD_VALIDATORS = [
    {"NAME": "obox.auth.MinLength", "OPTIONS": {"min_length": 10}},
]
inspector = [
    "checksheet.execution." + action for action in ("list", "create", "update", "read")
] + ["checksheet.item.list"]
ROLES = {
    "inspector": inspector,
    "approver": [*inspector, "checksheet.execution.approve"],
    "planner": [
        "checksheet.schedule.*",
        "checksheet.template.*",
        "checksheet.item.*",
        "checksheet.template_item.*",
    ],
}
