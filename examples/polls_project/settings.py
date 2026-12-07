from obox.conf import Settings as OboxSettings


class Settings(OboxSettings):
    apps: list[str] = ["polls"]
    admin_enabled: bool = True
    secure_cookies: bool = False
    supported_locales: list[str] = ["vi"]
