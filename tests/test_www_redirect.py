import asyncio

from aiohttp.test_utils import TestClient, TestServer

from www_redirect import create_app


def test_www_redirects_to_apex():
    async def scenario():
        async with TestClient(TestServer(create_app())) as client:
            resp = await client.get("/healthz?x=1")
            assert resp.status == 200
            assert (await resp.json())["service"] == "smartlife-www-redirect"

            resp = await client.get("/foo/bar?a=1", allow_redirects=False)
            assert resp.status == 301
            assert resp.headers["Location"] == "https://smartappp.ru/foo/bar?a=1"

            resp = await client.get("/", allow_redirects=False)
            assert resp.status == 301
            assert resp.headers["Location"] == "https://smartappp.ru/"

    asyncio.run(scenario())
