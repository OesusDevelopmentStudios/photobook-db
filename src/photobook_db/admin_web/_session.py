# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._templates import templates
from photobook_db.services.auth import AuthService, Role, UserInfo
from photobook_db.utils.problems import Problem

COOKIE_NAME = "photobook_admin"
SESSION_LIFETIME = timedelta(hours=12)
DEVICE_NAME = "Web admin"


@dataclass(frozen=True)
class AdminSession:
    user: UserInfo
    token_id: int
    csrf_token: str


class LoginRequired(Exception):
    def __init__(self, return_to: str | None) -> None:
        super().__init__("Login required")
        self.return_to = return_to


class PageError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def install_page_handlers(app: FastAPI) -> None:
    async def redirect_to_login(_request: Request, error: LoginRequired) -> RedirectResponse:
        target = "/admin/login" if error.return_to is None else f"/admin/login?next={quote(error.return_to)}"
        return RedirectResponse(target, status_code=303)

    async def error_page(request: Request, error: PageError) -> HTMLResponse:
        context = {"message": error.message}
        return templates.TemplateResponse(request, "error.html", context, status_code=error.status_code)

    app.add_exception_handler(LoginRequired, redirect_to_login)  # type: ignore[arg-type]
    app.add_exception_handler(PageError, error_page)  # type: ignore[arg-type]
    for error_class in (Problem, StarletteHTTPException, RequestValidationError, Exception):
        app.add_exception_handler(error_class, _as_page_under_admin(app.exception_handlers[error_class]))

    for error_class in (StarletteHTTPException, RequestValidationError):
        app.add_exception_handler(error_class, _overview_instead(app.exception_handlers[error_class]))


ErrorHandler = Callable[[Request, Exception], Awaitable[Response]]


def _overview_instead(handler: ErrorHandler) -> ErrorHandler:
    """An address without a page leads to the overview, which sends a logged-out visitor to the login page first."""

    async def no_such_page(request: Request, error: Exception) -> Response:
        if _has_no_page(request, error):
            return RedirectResponse("/admin", status_code=303)

        return await handler(request, error)

    return no_such_page


def _has_no_page(request: Request, error: Exception) -> bool:
    """No route has the address (404), e.g. the server's own address without /admin, only forms post to it (405), or
    a part of it is not what the route takes, e.g. a job number. The API keeps its answers for the apps; a missing
    static file stays a 404, and so does a form sent to an unknown address: a redirect would drop what it sent."""
    path = request.url.path
    if request.method not in ("GET", "HEAD") or path.startswith(("/api/", "/admin/static/")) or path == "/api":
        return False

    if isinstance(error, RequestValidationError):
        return all(issue["loc"][0] == "path" for issue in error.errors())

    return isinstance(error, StarletteHTTPException) and error.status_code in (404, 405)


def _as_page_under_admin(api_handler: ErrorHandler) -> ErrorHandler:
    """An error a page does not catch, e.g. a form value FastAPI refuses or an unknown address, shows the error page
    there, not the API's Problem Details."""

    async def handler(request: Request, error: Exception) -> Response:
        response = await api_handler(request, error)
        if not request.url.path.startswith("/admin"):
            return response

        body = json.loads(bytes(response.body))
        extra = {key: value for key, value in body.items() if key not in ("type", "status", "code", "title", "detail")}
        problem = Problem(response.status_code, body["code"], body["title"], body.get("detail"), **extra)
        message = problem_message(problem)
        if "trace_id" in body:
            message += f" Its trace id in the server log: {body['trace_id']}."

        return templates.TemplateResponse(request, "error.html", {"message": message}, status_code=response.status_code)

    return handler


def admin_session(request: Request) -> AdminSession:
    page = request.url.path + (f"?{request.url.query}" if request.url.query else "")  # e.g. a settings section
    return_to = page if request.method == "GET" else None
    token = request.cookies.get(COOKIE_NAME)
    if token is None:
        raise LoginRequired(return_to)

    auth: AuthService = request.app.state.auth
    try:
        authentication = auth.authenticate(token)
    except Problem:
        raise LoginRequired(return_to) from None

    if authentication.user.role != Role.ADMIN:
        raise LoginRequired(return_to)

    return AdminSession(authentication.user, authentication.token_id, csrf_token_for(token))


def checked_form_session(
    session: Annotated[AdminSession, Depends(admin_session)], csrf_token: Annotated[str, Form()] = ""
) -> AdminSession:
    if not hmac.compare_digest(csrf_token, session.csrf_token):
        raise PageError(403, "This form has expired. Go back, reload the page and try again.")

    return session


AdminPage = Annotated[AdminSession, Depends(admin_session)]
AdminForm = Annotated[AdminSession, Depends(checked_form_session)]


def csrf_token_for(session_token: str) -> str:
    """Derived from the session token, which only the logged-in browser has; nothing more to store."""
    return hashlib.sha256(f"csrf:{session_token}".encode()).hexdigest()


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    """No expiry date, so the browser forgets it when it closes; the server ends it after SESSION_LIFETIME."""
    response.set_cookie(
        COOKIE_NAME,
        token,
        path="/admin",
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/admin", httponly=True, samesite="strict")
