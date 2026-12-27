"""Web アプリの組み立て。"""

from __future__ import annotations

import contextlib
import mimetypes
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers

from .config import Config
from .routes import channels, delivery, episodes, new, queue
from .services import run_services
from .storage import ConvertingError
from .templating import HERE

mimetypes.add_type("audio/mp4", ".m4a")  # Python や OS の版によっては、登録されていない


class SameOriginOnly:
    """別サイトのページからの、変換や削除の要求を断る。ログイン認証がないため。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD"):
            headers = Headers(scope=scope)
            # Sec-Fetch-Site は、HTTP の LAN 内のアドレスにはブラウザが送らないので使えない。
            # Origin が無いのは、ブラウザ以外(curl など)からの要求
            origin = headers.get("origin")
            if origin is not None and urlsplit(origin).netloc != headers.get("host"):
                response = PlainTextResponse("別のサイトからの操作は受け付けません", 403)
                return await response(scope, receive, send)
        await self.app(scope, receive, send)


async def _converting(request: Request, exc: Exception) -> PlainTextResponse:
    return PlainTextResponse("先に変換を停止してください", 409)


def create_app(config: Config) -> FastAPI:
    """設定から、起動できるアプリを作る。"""
    config.media_dir.mkdir(parents=True, exist_ok=True)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async with run_services(config) as services:
            app.state.services = services
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SameOriginOnly)
    app.add_exception_handler(ConvertingError, _converting)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return PlainTextResponse(exc.detail, exc.status_code)

    app.mount("/static", StaticFiles(directory=HERE / "static"))
    app.mount("/media", StaticFiles(directory=config.media_dir))
    for module in (new, channels, episodes, queue, delivery):
        app.include_router(module.router)
    return app
