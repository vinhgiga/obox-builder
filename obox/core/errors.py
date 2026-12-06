class RequestError(Exception):
    def __init__(self, status: int, code: str, message: str, path: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.path = path

    def payload(self) -> dict[str, dict[str, str]]:
        detail = {"code": self.code, "message": str(self)}
        if self.path is not None:
            detail["path"] = self.path
        return {"error": detail}


def unauthorized() -> RequestError:
    return RequestError(401, "UNAUTHORIZED", "Sign in to continue")


def forbidden() -> RequestError:
    return RequestError(403, "FORBIDDEN", "You do not have permission for this action")


def not_found() -> RequestError:
    return RequestError(404, "NOT_FOUND", "Record not found")
