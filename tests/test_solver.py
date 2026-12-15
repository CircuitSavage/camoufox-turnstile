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
    return asyncio.run(coro)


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
        run(solve_turnstile(page, api_key="pk_test", sitekey_wait=0))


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

    def __init__(self, main_world_eval, inline_script_allowed=True, callbacks=1):
        self.main_world_eval = main_world_eval
        self.inline_script_allowed = inline_script_allowed
        self.callbacks = callbacks
        self.calls = []

    async def evaluate(self, js, *args):
        if js is solver._INJECT_TOKEN_JS:
            self.calls.append("inject")
            return {"fired": False, "name": "onTs"}
        if js is solver._MAIN_WORLD_CALLBACK_JS:
            self.calls.append("mw")
            if not self.main_world_eval:
                raise RuntimeError("Main world evaluation is disabled.")
            assert args[0] == "TOKEN"
            return self.callbacks
        if js is solver._SCRIPT_TAG_CALLBACK_JS:
            self.calls.append("script")
            assert args[0] == "TOKEN"
            return self.callbacks if self.inline_script_allowed else 0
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


def test_inject_tries_both_routes_when_main_world_finds_no_callback():
    page = IsolatedWorldPage(main_world_eval=True, callbacks=0)
    assert run(solver.inject_token(page, "TOKEN")) is False
    assert page.calls == ["inject", "mw", "script"]


def test_inject_stops_after_a_callback_fired_in_the_first_world():
    class SameWorldPage:
        calls = 0

        async def evaluate(self, js, *args):
            self.calls += 1
            return {"fired": True, "name": "onTs"}

    page = SameWorldPage()
    assert run(solver.inject_token(page, "TOKEN")) is True
    assert page.calls == 1


# --- sitekey from the widget iframe URL -----------------------------------

PATH_SRC = (
    "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile"
    "/f/av0/rch/opurh/0x4AAAAAAGSWI6OU6d73zgSI/auto/fbE/new/normal?lang=auto"
)


def test_sitekey_from_src_path_form():
    assert solver.sitekey_from_src(PATH_SRC) == "0x4AAAAAAGSWI6OU6d73zgSI"


def test_sitekey_from_src_query_form():
    src = "https://challenges.cloudflare.com/x/y?foo=1&sitekey=0x4AAAAAAABkMYinukE8nzKd&z=2"
    assert solver.sitekey_from_src(src) == "0x4AAAAAAABkMYinukE8nzKd"


def test_sitekey_from_src_ignores_other_hosts_and_empty():
    assert solver.sitekey_from_src("https://example.com/0x4AAAAAAGSWI6OU6d73zgSI/") is None
    assert solver.sitekey_from_src(None) is None
    assert solver.sitekey_from_src("https://challenges.cloudflare.com/turnstile/v0/api.js") is None


class FakeFrame:
    def __init__(self, url):
        self.url = url


class FramePage:
    """A page with no data-sitekey; the widget shows up as a frame later."""

    def __init__(self, frame_after=0):
        self.url = "https://protected.example/login"
        self.reads = 0
        self.frame_after = frame_after
        self.injected = None

    @property
    def frames(self):
        self.reads += 1
        out = [FakeFrame(self.url)]
        if self.reads > self.frame_after:
            out.append(FakeFrame(PATH_SRC))
        return out

    async def query_selector(self, selector):
        return None

    async def evaluate(self, js, *args):
        if js is solver._INJECT_TOKEN_JS:
            self.injected = args[0]
            return {"fired": True, "name": None}
        return None


def test_read_sitekey_uses_the_frame_list():
    assert run(solver.read_sitekey(FramePage())) == "0x4AAAAAAGSWI6OU6d73zgSI"


def test_read_sitekey_checks_once_by_default():
    page = FramePage(frame_after=2)
    assert run(solver.read_sitekey(page)) is None
    assert page.reads == 1


def test_read_sitekey_polls_until_the_frame_appears(monkeypatch):
    monkeypatch.setattr(solver, "_POLL_SECONDS", 0.01)
    page = FramePage(frame_after=2)
    assert run(solver.read_sitekey(page, wait=2)) == "0x4AAAAAAGSWI6OU6d73zgSI"
    assert page.reads == 3


def test_read_sitekey_parses_an_iframe_src_from_the_dom():
    class DomFramePage(FramePage):
        frames = []

        async def evaluate(self, js, *args):
            return PATH_SRC

    assert run(solver.read_sitekey(DomFramePage())) == "0x4AAAAAAGSWI6OU6d73zgSI"


def test_solve_waits_for_the_widget(monkeypatch):
    monkeypatch.setattr(solver, "_POLL_SECONDS", 0.01)
    seen = {}

    def fake(sitekey, url, **kw):
        seen["sitekey"] = sitekey
        return "SOLVED-TOKEN"

    monkeypatch.setattr(solver, "request_token", fake)
    page = FramePage(frame_after=3)
    assert run(solve_turnstile(page, api_key="pk_test")) == "SOLVED-TOKEN"
    assert seen["sitekey"] == "0x4AAAAAAGSWI6OU6d73zgSI"
    assert page.injected == "SOLVED-TOKEN"


def test_no_sitekey_error_names_the_wait(monkeypatch):
    monkeypatch.setattr(solver, "_POLL_SECONDS", 0.01)
    page = FakePage(sitekey=None)
    with pytest.raises(PeakError, match="after 0.05s"):
        run(solve_turnstile(page, api_key="pk_test", sitekey_wait=0.05))


# --- watch_turnstile --------------------------------------------------------

class InitTarget:
    def __init__(self, mw_raises=False):
        self.scripts = []
        self.mw_raises = mw_raises

    async def add_init_script(self, script):
        if self.mw_raises and script.startswith("mw:"):
            raise RuntimeError("Main world evaluation is disabled.")
        self.scripts.append(script)


def test_watch_adds_the_relay_and_the_main_world_script():
    target = InitTarget()
    run(solver.watch_turnstile(target))
    assert len(target.scripts) == 2
    assert target.scripts[0] is solver._WATCH_ISOLATED_JS
    assert target.scripts[1] == "mw:" + solver._WATCH_MAIN_JS


def test_watch_survives_a_refused_main_world_script():
    target = InitTarget(mw_raises=True)
    run(solver.watch_turnstile(target))
    assert target.scripts == [solver._WATCH_ISOLATED_JS]


def test_watch_script_does_not_define_window_turnstile():
    # api.js stops with "Turnstile already has been loaded" when the
    # property exists before it runs.
    assert "defineProperty" not in solver._WATCH_MAIN_JS
    assert "window.turnstile =" not in solver._WATCH_MAIN_JS


def test_relay_carries_the_watch_as_a_string_literal():
    assert "createElement('script')" in solver._WATCH_ISOLATED_JS
    assert "__ptWidgets" in solver._WATCH_ISOLATED_JS
    assert "</script" not in solver._WATCH_ISOLATED_JS


def test_callback_scripts_run_recorded_render_callbacks():
    for js in (solver._MAIN_WORLD_CALLBACK_JS, solver._SCRIPT_TAG_CALLBACK_JS):
        assert "__ptWidgets" in js
        assert "data-callback" in js
    assert solver._MAIN_WORLD_CALLBACK_JS.startswith("mw:")


def test_exports():
    import camoufox_turnstile as ct

    assert ct.__version__ == "0.1.4"
    for name in ("watch_turnstile", "sitekey_from_src", "read_sitekey", "inject_token"):
        assert callable(getattr(ct, name))
