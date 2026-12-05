"""Unit tests that stub out the browser and the network.

Run with: pytest -q
"""

import asyncio

import pytest

from camoufox_turnstile import PeakError, solve_turnstile
from camoufox_turnstile import peak, solver


class FakeElement:
    def __init__(self, sitekey):
        self._sitekey = sitekey

    async def get_attribute(self, name):
        return self._sitekey if name == "data-sitekey" else None


class FakePage:
    """Just enough of a Playwright/Camoufox page for the solver."""

    def __init__(self, sitekey=None, existing=None):
        self.url = "https://protected.example/login"
        self._sitekey = sitekey
        self._existing = existing
        self.injected = None

    async def query_selector(self, selector):
        if selector == ".cf-turnstile[data-sitekey]" and self._sitekey:
            return FakeElement(self._sitekey)
        return None

    async def evaluate(self, js, *args):
        if "cf-turnstile-response" in js and "value" in js and not args:
            return self._existing
        if args:  # the inject call
            self.injected = args[0]
            return True
        return self._sitekey  # sitekey fallback read


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


def test_returns_existing_token_without_solving(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("should not have called Peak")

    monkeypatch.setattr(peak, "request_token", boom)
    monkeypatch.setattr(solver, "request_token", boom)

    page = FakePage(existing="existing-token-value-0123456789")
    token = run(solve_turnstile(page, api_key="pk_test"))
    assert token == "existing-token-value-0123456789"


def test_solves_and_injects(monkeypatch):
    monkeypatch.setattr(solver, "request_token", lambda *a, **k: "SOLVED-TOKEN")

    page = FakePage(sitekey="0x4AAAAAAABkMYinukE8nzKd")
    token = run(solve_turnstile(page, api_key="pk_test"))
    assert token == "SOLVED-TOKEN"
    assert page.injected == "SOLVED-TOKEN"


def test_raises_when_no_sitekey():
    page = FakePage(sitekey=None)
    with pytest.raises(PeakError):
        run(solve_turnstile(page, api_key="pk_test"))


def test_build_body_shape():
    body = peak.build_body("0xSITEKEY", "https://x.example/", "http://u:p@h:1")
    assert body == {
        "task_type": "turnstiletask",  # proxy given
        "url": "https://x.example/",
        "sitekey": "0xSITEKEY",
        "proxy": "http://u:p@h:1",
    }


def test_build_body_without_proxy_uses_proxyless_task():
    body = peak.build_body("0xSITEKEY", "https://x.example/", None)
    assert body == {
        "task_type": "turnstiletaskproxyless",
        "url": "https://x.example/",
        "sitekey": "0xSITEKEY",
    }


def test_build_body_empty_proxy_string_counts_as_no_proxy():
    body = peak.build_body("0xSITEKEY", "https://x.example/", "")
    assert body["task_type"] == "turnstiletaskproxyless"
    assert "proxy" not in body


class IsolatedWorldPage:
    """A page whose first evaluate cannot see the callback, like Camoufox."""

    def __init__(self, main_world_eval, inline_script_allowed=True):
        self.main_world_eval = main_world_eval
        self.inline_script_allowed = inline_script_allowed
        self.calls = []

    async def evaluate(self, js, *args):
        if js is solver._INJECT_TOKEN_JS:
            self.calls.append("inject")
            return {"fired": False, "name": "onTs"}
        if js is solver._MAIN_WORLD_CALLBACK_JS:
            self.calls.append("mw")
            if not self.main_world_eval:
                raise RuntimeError("Main world evaluation is disabled.")
            assert args[0] == ["onTs", "TOKEN"]
            return True
        if js is solver._SCRIPT_TAG_CALLBACK_JS:
            self.calls.append("script")
            return self.inline_script_allowed
        raise AssertionError("unexpected script")


def test_inject_uses_main_world_eval_when_enabled():
    page = IsolatedWorldPage(main_world_eval=True)
    assert run(solver.inject_token(page, "TOKEN")) is True
    assert page.calls == ["inject", "mw"]


def test_inject_falls_back_to_script_tag():
    page = IsolatedWorldPage(main_world_eval=False)
    assert run(solver.inject_token(page, "TOKEN")) is True
    assert page.calls == ["inject", "mw", "script"]


def test_inject_reports_false_when_no_route_reaches_the_callback():
    page = IsolatedWorldPage(main_world_eval=False, inline_script_allowed=False)
    assert run(solver.inject_token(page, "TOKEN")) is False


def test_inject_without_callback_attribute_makes_one_call():
    class NoCallbackPage:
        calls = 0

        async def evaluate(self, js, *args):
            self.calls += 1
            return {"fired": False, "name": None}

    page = NoCallbackPage()
    assert run(solver.inject_token(page, "TOKEN")) is False
    assert page.calls == 1
