"""Lightweight shared errors; importing these never loads the account client."""

URL_ANTISPIDER_HINT = "https://i.chaoxing.com"


class AntiSpiderRequired(RuntimeError):
    """The server requires a human to complete its verification."""

    def __init__(self, detail: str = ""):
        message = (f"触发学习通反爬验证（9010）。请用浏览器打开 {URL_ANTISPIDER_HINT} "
                   "登录并手动完成图片验证码，然后重试。")
        if detail:
            message += f"\n详情：{detail}"
        super().__init__(message)


class LoginRequired(RuntimeError):
    """The session expired and login could not be restored."""


class WorkNotEditable(RuntimeError):
    """The assignment is read-only."""


class RequestUncertain(RuntimeError):
    """A write may have reached the server; do not automatically replay it."""

    def __init__(self, message: str, *, method: str = "POST", url: str = "",
                 response=None, cause=None):
        super().__init__(message)
        self.method = method
        self.url = url
        self.response = response
        self.cause = cause


class SubmitRejected(RuntimeError):
    """The server explicitly rejected a submission."""


class SubmissionUncertain(RequestUncertain):
    """Read back the assignment state before considering another submission."""

    def __init__(self, message: str, *, plan=None, **kw):
        super().__init__(message, **kw)
        self.plan = plan


class AnswerValidationError(ValueError):
    def __init__(self, issues: list[str]):
        self.issues = issues
        super().__init__("答案校验失败：" + "；".join(issues))
