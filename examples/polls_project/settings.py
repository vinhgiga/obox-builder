from obox.conf import Settings as OboxSettings


class Settings(OboxSettings):
    apps: list[str] = ["obox.contrib.auth", "obox.contrib.history", "polls"]
    admin_enabled: bool = True
    secure_cookies: bool = False
    supported_locales: list[str] = ["vi"]
