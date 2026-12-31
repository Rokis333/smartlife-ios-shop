from __future__ import annotations

import os

from aiohttp import web

TARGET = "https://smartappp.ru"


async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "smartlife-www-redirect"})


async def redirect(request: web.Request) -> web.Response:
    location = TARGET + request.rel_url.raw_path_qs
    raise web.HTTPMovedPermanently(location=location)


def create_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/healthz", health)
    app.router.add_route("*", "/{tail:.*}", redirect)
    return app


if __name__ == "__main__":
    port = int(os.getenv("PORT") or os.getenv("WEB_PORT") or 3000)
    web.run_app(create_app(), host="0.0.0.0", port=port)
