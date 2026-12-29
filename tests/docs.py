"""Playwright smoke test for a running local API. Uses a disposable account."""

import sys
import uuid

from playwright.sync_api import sync_playwright

base = "http://127.0.0.1:" + (sys.argv[1] if len(sys.argv) > 1 else "8080")


def flow(engine):
    browser = engine.launch()
    try:
        page = browser.new_page()
        page.route(
            "**/*",
            lambda route: (
                route.continue_()
                if route.request.url.startswith(base + "/")
                else route.abort()
            ),
        )
        page.goto(base + "/docs")
        page.wait_for_selector("#operation option", state="attached")

        def send(operation, status, **fields):
            page.select_option("#operation", label=operation)
            for name, value in fields.items():
                page.fill("#" + name, value)
            with page.expect_response(
                lambda r: r.request.method == operation.split()[0]
            ) as event:
                page.click("button")
            response = event.value
            assert response.status == status, (operation, response.status)
            page.wait_for_function(
                "id => document.querySelector('#result').textContent.includes(id)",
                arg=response.headers["x-request-id"],
            )
            return page.inner_text("#result")

        if page.is_visible("#session"):
            credentials = {"login": uuid.uuid4().hex, "password": uuid.uuid4().hex}
            send("POST /accounts", 201, **credentials)
            assert "Signed in" in send("POST /sessions", 200, **credentials)
        name = uuid.uuid4().hex
        assert name in send("POST /users", 201, username=name, key=str(uuid.uuid4()))
        assert name in send("GET /users/{id}", 200)
        assert name in send("GET /users", 200, paging="limit=100")
        changed = uuid.uuid4().hex
        assert changed in send("PUT /users/{id}", 200, username=changed)
        assert changed in send("GET /users/{id}", 200)
        send("DELETE /users/{id}", 204)
        send("GET /users/{id}", 404)
        if page.is_visible("#session"):
            send("DELETE /sessions", 204)
            send("GET /users", 401)
        print(engine.name, browser.version, "passed", flush=True)
    finally:
        browser.close()


with sync_playwright() as playwright:
    for name in sys.argv[2:] or ["chromium", "webkit", "firefox"]:
        flow(getattr(playwright, name))
