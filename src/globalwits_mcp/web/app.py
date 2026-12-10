"""The GlobalWits web app: run reports, download them and manage email schedules from any device.

Listens on 127.0.0.1 only. To reach it from other devices, publish it with Tailscale Funnel
(`globalwits-web funnel on`), which terminates HTTPS and proxies to this port.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
import logging
from pathlib import Path
import time
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from globalwits_mcp import jobs, schedules
from globalwits_mcp.config import get_settings
from globalwits_mcp.reporting.templates import load_templates
from globalwits_mcp.web import auth

log = logging.getLogger("globalwits.web")
STATIC_DIR = Path(__file__).resolve().parent / "static"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
CSRF_HEADER = "x-globalwits"

_limiter = auth.LoginLimiter()

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def client_id(request: Request) -> str:
    """The real client address. Funnel connects from loopback and passes the client in X-Forwarded-For."""
    direct = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if direct in LOOPBACK and forwarded:
        return forwarded.split(",")[0].strip()
    return direct


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


class GuardMiddleware(BaseHTTPMiddleware):
    """Security headers everywhere; login and same-origin checks on the API and downloads."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        path = request.url.path
        protected = (path.startswith("/api/") and path not in ("/api/login", "/api/session")) or path.startswith(
            "/files/"
        )
        if request.method not in ("GET", "HEAD") and path.startswith("/api/"):
            # A custom header a cross-site form cannot send, plus an Origin check, stop CSRF.
            if request.headers.get(CSRF_HEADER) != "1":
                return self._secure(JSONResponse({"ok": False, "message": "Missing request header."}, 403))
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return self._secure(JSONResponse({"ok": False, "message": "Cross-origin request refused."}, 403))
        if protected and not auth.session_valid(request.cookies.get(auth.COOKIE_NAME)):
            return self._secure(JSONResponse({"ok": False, "error_code": "LOGIN_REQUIRED", "message": "Please log in."}, 401))
        return self._secure(await call_next(request))

    @staticmethod
    def _secure(response: Response) -> Response:
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response


# --- helpers ---------------------------------------------------------------------------------


async def _json(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _err(message: str, status: int = 400, **extra: Any) -> JSONResponse:
    return JSONResponse({"ok": False, "message": message, **extra}, status)


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for e in exc.errors():
        field = ".".join(str(x) for x in e.get("loc", ()) if x != "__root__")
        msg = str(e.get("msg", "")).removeprefix("Value error, ")
        parts.append(f"{field}: {msg}" if field else msg)
    return "; ".join(parts)


def _recent_reports(limit: int = 40) -> list[dict[str, Any]]:
    root = get_settings().reports_dir
    files = sorted(root.rglob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [
        {
            "name": f.name,
            "path": f.relative_to(root).as_posix(),
            "size_bytes": f.stat().st_size,
            "modified": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="minutes"),
        }
        for f in files
    ]


def _mask_email(addr: str | None) -> str | None:
    if not addr or "@" not in addr:
        return addr
    user, domain = addr.split("@", 1)
    return f"{user[:2]}{'•' * max(1, len(user) - 2)}@{domain}"


# --- routes ----------------------------------------------------------------------------------


async def index(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


async def session(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "logged_in": auth.session_valid(request.cookies.get(auth.COOKIE_NAME))})


async def login(request: Request) -> JSONResponse:
    who = client_id(request)
    wait = _limiter.blocked_for(who)
    if wait > 0:
        return _err(f"Too many attempts. Try again in {int(wait // 60) + 1} min.", 429)
    password = str((await _json(request)).get("password") or "")
    ok = bool(password) and await asyncio.to_thread(auth.verify_password, password)
    if not ok:
        _limiter.failed(who)
        log.warning("Failed web login from %s", who)
        await asyncio.sleep(1.0)
        return _err("Wrong password.", 401)
    _limiter.succeeded(who)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        auth.COOKIE_NAME,
        auth.new_session_token(),
        max_age=auth.SESSION_DAYS * 86400,
        httponly=True,
        secure=_is_https(request),
        samesite="strict",
        path="/",
    )
    return resp


async def logout(request: Request) -> JSONResponse:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


async def state(request: Request) -> JSONResponse:
    from globalwits_mcp.server import _sign_in_info

    cfg = get_settings()
    templates = load_templates(cfg.report_configs_dir)
    return JSONResponse(
        {
            "ok": True,
            "templates": [
                {"name": t.name, "title": t.title, "description": t.description, "date_window": t.date_window}
                for t in sorted(templates.values(), key=lambda t: t.title.lower())
            ],
            "schedules": [s.public() for s in sorted(schedules.load_schedules().values(), key=lambda s: s.name.lower())],
            "reports": _recent_reports(),
            "jobs": jobs.list_jobs()[:15],
            "email": {"configured": cfg.smtp_configured, "sender": _mask_email(cfg.smtp_user)},
            "portal": await asyncio.to_thread(_sign_in_info),
            "server_time": datetime.now().isoformat(timespec="minutes"),
            "timezone": time.strftime("%Z"),
            "frequencies": list(schedules.FREQUENCIES),
            "windows": list(schedules.WINDOW_CHOICES),
        }
    )


async def create_schedule(request: Request) -> JSONResponse:
    try:
        sched = schedules.upsert_schedule(await _json(request))
    except ValidationError as exc:
        return _err(_validation_message(exc))
    return JSONResponse({"ok": True, "schedule": sched.public()})


async def update_schedule(request: Request) -> JSONResponse:
    try:
        sched = schedules.upsert_schedule(await _json(request), request.path_params["sid"])
    except KeyError:
        return _err("Schedule not found.", 404)
    except ValidationError as exc:
        return _err(_validation_message(exc))
    return JSONResponse({"ok": True, "schedule": sched.public()})


async def delete_schedule(request: Request) -> JSONResponse:
    if not schedules.delete_schedule(request.path_params["sid"]):
        return _err("Schedule not found.", 404)
    return JSONResponse({"ok": True})


async def run_schedule_now(request: Request) -> JSONResponse:
    sched = schedules.load_schedules().get(request.path_params["sid"])
    if sched is None:
        return _err("Schedule not found.", 404)
    if sched.last_status == "running":
        return _err("This schedule is already running.", 409)
    return JSONResponse({"ok": True, "job": schedules.start_schedule_job(sched.id)})


async def run_report(request: Request) -> JSONResponse:
    """Run a template now; optionally email the result."""
    from globalwits_mcp import mailer
    from globalwits_mcp.server import _run_generate_report_impl

    data = await _json(request)
    name = str(data.get("template_name") or "")
    templates = load_templates(get_settings().report_configs_dir)
    if name not in templates:
        return _err("Pick a report template.")
    window = data.get("date_window") or None
    if window and window not in schedules.WINDOW_CHOICES[2:]:
        return _err("Unknown date range.")
    try:
        recipients = mailer.parse_recipients(data.get("email_to") or "")
    except ValueError as exc:
        return _err(str(exc))
    title = templates[name].title

    async def fn(progress: jobs.ProgressFn) -> dict[str, Any]:
        result = await _run_generate_report_impl(template_name=name, date_window=window, progress_cb=progress)
        if result.get("ok") and recipients:
            progress(f"Emailing to {', '.join(recipients)}...")
            subject, text, html_body, files = mailer.compose_report_email(schedule_name=title, result=result)
            await asyncio.to_thread(
                mailer.send_email, to=recipients, subject=subject, text=text, html_body=html_body, attachments=files
            )
            result = {**result, "emailed_to": recipients}
        return result

    return JSONResponse({"ok": True, "job": jobs.start_job("report", title, fn)})


async def job_status(request: Request) -> JSONResponse:
    snap = jobs.snapshot(request.path_params["jid"], include_log=True)
    if snap.get("ok") and snap.get("result"):
        # Keep the payload small: the UI only needs the workbook paths.
        from globalwits_mcp import mailer

        root = get_settings().reports_dir.resolve()
        files = []
        for s in mailer.report_summaries(snap["result"]):
            with contextlib.suppress(ValueError):
                files.append(Path(s["output_path"]).resolve().relative_to(root).as_posix())
        snap["result"] = {"files": files, "emailed_to": snap["result"].get("emailed_to")}
    return JSONResponse(snap, 200 if snap.get("ok") else 404)


async def cancel_job(request: Request) -> JSONResponse:
    return JSONResponse(jobs.cancel_job(request.path_params["jid"]))


async def portal_sign_in(request: Request) -> JSONResponse:
    from globalwits_mcp.server import globalwits_start_login

    return JSONResponse({"ok": True, "job": await globalwits_start_login()})


async def test_email(request: Request) -> JSONResponse:
    from globalwits_mcp import mailer

    cfg = get_settings()
    try:
        to = mailer.parse_recipients((await _json(request)).get("to") or cfg.smtp_user or "")
        await asyncio.to_thread(
            mailer.send_email,
            to=to,
            subject="GlobalWits Reports: test email",
            text="Email from the GlobalWits report service works.",
        )
    except (ValueError, mailer.MailError) as exc:
        return _err(str(exc))
    return JSONResponse({"ok": True, "message": f"Test email sent to {', '.join(to)}."})


async def download(request: Request) -> Response:
    root = get_settings().reports_dir.resolve()
    target = (root / request.path_params["path"]).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return Response("Not found", 404)
    if target.suffix.lower() != ".xlsx" or not target.is_file():
        return Response("Not found", 404)
    return FileResponse(
        target,
        filename=target.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@contextlib.asynccontextmanager
async def lifespan(app: Starlette):
    task = asyncio.create_task(schedules.scheduler_loop())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def create_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/session", session),
            Route("/api/login", login, methods=["POST"]),
            Route("/api/logout", logout, methods=["POST"]),
            Route("/api/state", state),
            Route("/api/run", run_report, methods=["POST"]),
            Route("/api/schedules", create_schedule, methods=["POST"]),
            Route("/api/schedules/{sid}", update_schedule, methods=["PUT"]),
            Route("/api/schedules/{sid}", delete_schedule, methods=["DELETE"]),
            Route("/api/schedules/{sid}/run", run_schedule_now, methods=["POST"]),
            Route("/api/jobs/{jid}", job_status),
            Route("/api/jobs/{jid}/cancel", cancel_job, methods=["POST"]),
            Route("/api/portal/sign-in", portal_sign_in, methods=["POST"]),
            Route("/api/test-email", test_email, methods=["POST"]),
            Route("/files/{path:path}", download),
            Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
        ],
        middleware=[Middleware(GuardMiddleware)],
        lifespan=lifespan,
    )
