"""Turnstile helpers for a Camoufox page.

Camoufox hands you a Playwright page backed by a real, fingerprint-patched
Firefox, so the flow here is DOM-first: read the sitekey off the widget, get a
token from Peak, write it into ``cf-turnstile-response`` and fire the widget
callback. No clicking, no waiting on a spinner that will never resolve from a
datacenter IP.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from urllib.parse import unquote

from .peak import PeakError, request_token

# Elements that carry the sitekey as an attribute (implicit rendering).
_SITEKEY_SELECTORS = (
    ".cf-turnstile[data-sitekey]",
    "[data-sitekey]",
)

# In-page fallback: a data-sitekey attribute, or an iframe the DOM can see.
# Returns the iframe src as-is; sitekey_from_src() parses it.
_READ_SITEKEY_JS = r"""() => {
  const el = document.querySelector('[data-sitekey]');
  if (el) return el.getAttribute('data-sitekey');
  const frame = document.querySelector("iframe[src*='challenges.cloudflare.com']");
  if (frame) return frame.getAttribute('src');
  return null;
}"""

_SRC_QUERY_RE = re.compile(r"[?&]sitekey=([^&#]+)")
_SRC_PATH_RE = re.compile(r"/([0-9]x[0-9A-Za-z_-]{16,})(?=[/?#]|$)")
_POLL_SECONDS = 0.25

# Runs in the page's own world. Wraps turnstile.render so the success callback
# of a widget drawn from JavaScript is kept on the page. Those widgets have no
# data-callback attribute, and the function often lives in a closure.
# api.js refuses to start when "turnstile" is already a property of window, so
# there is no setter trap: a script's load event fires before api.js runs the
# site's onload callback, which is early enough to wrap render.
_WATCH_MAIN_JS = r"""(() => {
  if (window.top !== window || window.__ptWatching) return;
  window.__ptWatching = true;
  window.__ptWidgets = [];
  const wrap = (ts) => {
    try {
      if (!ts || ts.__ptWrapped || typeof ts.render !== 'function') return;
      const render = ts.render;
      ts.render = function (container, params) {
        try {
          const p = params || {};
          window.__ptWidgets.push({ sitekey: p.sitekey, callback: p.callback });
        } catch (e) {}
        return render.apply(this, arguments);
      };
      ts.__ptWrapped = true;
    } catch (e) {}
  };
  const check = () => { try { wrap(window.turnstile); } catch (e) {} };
  document.addEventListener('load', check, true);
  document.addEventListener('readystatechange', check, true);
  check();
})()"""

# Camoufox runs init scripts in the isolated world, like page.evaluate. This
# one carries the watch into the page's world with an inline <script> element.
# The root element does not exist yet when init scripts run, so it waits for
# the first DOM event. A Content-Security-Policy that forbids inline scripts
# blocks it; the mw: init script below covers that case.
_WATCH_ISOLATED_JS = (
    r"""(() => {
  if (window.top !== window || window.__ptRelay) return;
  window.__ptRelay = true;
  const code = """
    + json.dumps(_WATCH_MAIN_JS)
    + r""";
  let done = false;
  const plant = () => {
    if (done || !document.documentElement) return;
    done = true;
    try {
      const s = document.createElement('script');
      s.textContent = code;
      document.documentElement.appendChild(s);
      s.remove();
    } catch (e) {}
  };
  document.addEventListener('readystatechange', plant, true);
  document.addEventListener('load', plant, true);
  plant();
})()"""
)

# If Camoufox already passed Turnstile on its own, the response field is filled.
# Read it so we can skip a paid solve entirely.
_READ_EXISTING_TOKEN_JS = r"""() => {
  const f = document.querySelector('[name="cf-turnstile-response"]');
  const v = f && f.value ? f.value.trim() : '';
  return v.length > 20 ? v : null;
}"""

# Write the token into every response field (making a hidden input if the widget
# hasn't rendered one), then call the widget's data-callback so the host page's
# own success handler runs.
_INJECT_TOKEN_JS = r"""(token) => {
  const name = 'cf-turnstile-response';
  let fields = Array.from(document.querySelectorAll(`[name="${name}"]`));
  if (fields.length === 0) {
    const input = document.createElement('input');
    input.type = 'hidden';
    input.name = name;
    (document.querySelector('form') || document.body).appendChild(input);
    fields = [input];
  }
  for (const f of fields) {
    f.value = token;
    f.dispatchEvent(new Event('input', { bubbles: true }));
    f.dispatchEvent(new Event('change', { bubbles: true }));
  }

  let callbackFired = false;
  let callbackName = null;
  const widget = document.querySelector('.cf-turnstile[data-callback], [data-callback]');
  if (widget) {
    callbackName = widget.getAttribute('data-callback') || null;
    if (callbackName && typeof window[callbackName] === 'function') {
      try { window[callbackName](token); callbackFired = true; } catch (e) {}
    }
  }
  return { fired: callbackFired, name: callbackName };
}"""

# Camoufox runs page.evaluate in an isolated world: the DOM is shared, the
# page's own globals are not, so the function named in data-callback and the
# callbacks recorded by watch_turnstile() are invisible to the script above.
# The body below runs in the page's world and returns how many callbacks ran.
_FIRE_BODY_JS = r"""
  var n = 0;
  var fire = function (cb) {
    var fn = typeof cb === 'string' ? window[cb] : cb;
    if (typeof fn !== 'function') return;
    try { fn(token); n++; } catch (e) {}
  };
  var widget = document.querySelector('.cf-turnstile[data-callback], [data-callback]');
  if (widget) fire(widget.getAttribute('data-callback'));
  var seen = window.__ptWidgets || [];
  for (var i = 0; i < seen.length; i++) fire(seen[i] && seen[i].callback);
"""

# Needs AsyncCamoufox(main_world_eval=True). Raises when that flag is off.
_MAIN_WORLD_CALLBACK_JS = "mw:(token) => {" + _FIRE_BODY_JS + "  return n;\n}"

# No launch flag needed: an inline <script> element runs in the page's world.
# A Content-Security-Policy that forbids inline scripts blocks it, and the
# marker attribute stays unset.
_SCRIPT_TAG_CALLBACK_JS = (
    r"""(token) => {
  const root = document.documentElement;
  root.removeAttribute('data-peak-callback');
  const s = document.createElement('script');
  s.textContent = '(function(token){' + """
    + json.dumps(_FIRE_BODY_JS)
    + r""" +
    'document.documentElement.setAttribute("data-peak-callback", String(n));})(' +
    JSON.stringify(token) + ');';
  root.appendChild(s);
  s.remove();
  const n = parseInt(root.getAttribute('data-peak-callback') || '0', 10) || 0;
  root.removeAttribute('data-peak-callback');
  return n;
}"""
)


def sitekey_from_src(src: str | None) -> str | None:
    """Pull the sitekey out of a Turnstile iframe URL.

    Cloudflare puts it in the path today
    (``.../turnstile/f/av0/rch/abcde/0x4AAAAAAA.../auto/...``). Older widgets
    used a ``?sitekey=`` parameter. Both forms are read.
    """
    if not src or "challenges.cloudflare.com" not in src:
        return None
    match = _SRC_QUERY_RE.search(src)
    if match:
        return unquote(match.group(1))
    match = _SRC_PATH_RE.search(src)
    return match.group(1) if match else None


def _clean_sitekey(value) -> str | None:
    """Accept a bare sitekey or an iframe src that holds one."""
    if not value or not isinstance(value, str):
        return None
    if "challenges.cloudflare.com" in value:
        return sitekey_from_src(value)
    return value


def _sitekey_from_frames(page) -> str | None:
    """Read the sitekey from the widget's frame URL.

    turnstile.render() puts the iframe in a closed shadow root, so page
    JavaScript and selectors can't reach it. Camoufox still lists the frame.
    """
    try:
        frames = list(page.frames)
    except Exception:
        return None
    for frame in frames:
        try:
            sitekey = sitekey_from_src(frame.url)
        except Exception:
            sitekey = None
        if sitekey:
            return sitekey
    return None


async def _read_sitekey_once(page) -> str | None:
    for selector in _SITEKEY_SELECTORS:
        try:
            element = await page.query_selector(selector)
            sitekey = await element.get_attribute("data-sitekey") if element else None
        except Exception:
            sitekey = None
        if sitekey:
            return sitekey
    try:
        sitekey = _clean_sitekey(await page.evaluate(_READ_SITEKEY_JS))
    except Exception:
        sitekey = None
    return sitekey or _sitekey_from_frames(page)


async def read_sitekey(page, wait: float = 0.0) -> str | None:
    """Return the Turnstile sitekey rendered on ``page``, or None.

    Checks ``data-sitekey`` attributes, an iframe the DOM can see, then the
    page's frame list, which also covers widgets drawn with
    ``turnstile.render()``. ``wait`` is how many seconds to keep looking;
    the default checks once.
    """
    deadline = time.monotonic() + max(wait, 0.0)
    while True:
        sitekey = await _read_sitekey_once(page)
        if sitekey or time.monotonic() >= deadline:
            return sitekey
        await asyncio.sleep(_POLL_SECONDS)


async def watch_turnstile(target) -> None:
    """Record ``turnstile.render()`` callbacks on a page or browser context.

    Call it before ``goto``. Sites that draw the widget from JavaScript pass
    the success callback as an argument, so there is no ``data-callback`` to
    call. With the watch in place ``inject_token`` runs the recorded callback
    with the token.

    Two init scripts go in. One plants an inline ``<script>`` element and
    needs no launch flag. The other uses Camoufox's ``mw:`` prefix, which
    works when the browser was launched with ``main_world_eval=True`` and is
    not stopped by a Content-Security-Policy.

    Args:
        target: a Camoufox (Playwright async) ``Page`` or ``BrowserContext``.
    """
    await target.add_init_script(_WATCH_ISOLATED_JS)
    try:
        await target.add_init_script("mw:" + _WATCH_MAIN_JS)
    except Exception:
        pass


async def existing_token(page) -> str | None:
    """Return a token Camoufox already earned on its own, if the field is set.

    Camoufox's fingerprint is good enough that many low-risk widgets clear
    without help. Check here first and you avoid paying for a solve you don't
    need.
    """
    try:
        return await page.evaluate(_READ_EXISTING_TOKEN_JS)
    except Exception:
        return None


async def inject_token(page, token: str) -> bool:
    """Write ``token`` into the response field(s) and fire the widget callback.

    Returns True if a callback was found and invoked: the function named in
    ``data-callback``, or a ``turnstile.render()`` callback recorded by
    :func:`watch_turnstile`.

    Camoufox evaluates scripts in an isolated world, where the page's
    callback functions do not exist. So the call is made in the page's world:
    first through Camoufox's ``mw:`` prefix (available when the browser was
    launched with ``main_world_eval=True``), then through an inline
    ``<script>`` element.
    """
    result = await page.evaluate(_INJECT_TOKEN_JS, token)
    if isinstance(result, dict) and result.get("fired"):
        return True
    for script in (_MAIN_WORLD_CALLBACK_JS, _SCRIPT_TAG_CALLBACK_JS):
        try:
            ran = await page.evaluate(script, token)
        except Exception:
            continue
        if isinstance(ran, (int, float)) and not isinstance(ran, bool) and ran > 0:
            return True
    return False


async def solve_turnstile(
    page,
    api_key: str | None = None,
    proxy: str | None = None,
    sitekey: str | None = None,
    timeout: float = 180.0,
    use_existing: bool = True,
    sitekey_wait: float = 10.0,
) -> str:
    """Get a valid Turnstile token onto a Camoufox ``page``.

    Order of play: if Camoufox already filled ``cf-turnstile-response`` and
    ``use_existing`` is set, return that token untouched. Otherwise read the
    sitekey, ask Peak for a token, inject it, and fire the widget callback so
    your submit or navigation goes through. For a widget drawn with
    ``turnstile.render()``, call :func:`watch_turnstile` before ``goto`` so
    its callback can be fired too.

    Args:
        page: A Camoufox (Playwright async) ``Page`` on a Turnstile-gated URL.
        api_key: Peak key (``pk_...``). Falls back to ``PEAK_API_KEY``.
        proxy: Proxy to hand Peak, e.g. ``http://user:pass@host:port``. Use the
            same egress the browser uses so the token matches the session.
            With no proxy the call uses Peak's proxyless Turnstile task.
        sitekey: Skip the DOM read and use this sitekey.
        timeout: Seconds to wait on Peak.
        use_existing: Return a token Camoufox already earned instead of solving.
        sitekey_wait: Seconds to keep looking for the widget before giving
            up. ``0`` checks once.

    Returns:
        The Turnstile token (also injected into the page).

    Raises:
        PeakError: no sitekey on the page, or Peak could not solve it.
    """
    if use_existing:
        already = await existing_token(page)
        if already:
            return already

    if sitekey is None:
        sitekey = await read_sitekey(page, sitekey_wait)
    if not sitekey:
        raise PeakError(
            "No Turnstile sitekey on the page after %gs. Has the widget "
            "rendered yet? Pass sitekey=... if you already know it, or raise "
            "sitekey_wait." % max(sitekey_wait, 0.0)
        )

    token = await asyncio.to_thread(
        request_token,
        sitekey,
        page.url,
        api_key=api_key,
        proxy=proxy,
        timeout=timeout,
    )
    await inject_token(page, token)
    return token
