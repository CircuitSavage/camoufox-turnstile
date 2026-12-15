<a href="https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile">
  <img src="https://raw.githubusercontent.com/CircuitSavage/camoufox-turnstile/main/assets/peak-banner.png" alt="Peak: solve Cloudflare Turnstile and the 5s challenge" width="100%">
</a>

# camoufox-turnstile

Solve Cloudflare Turnstile in [Camoufox](https://github.com/daijro/camoufox) without clicking the widget. It reads the sitekey off the page, gets a token from [Peak](https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile), writes it into `cf-turnstile-response`, and fires the widget callback so your submit or navigation goes through.

```python
from camoufox_turnstile import solve_turnstile

token = await solve_turnstile(page, api_key="pk_your_api_key")
```

## Why this exists

Camoufox is a good anti-detect Firefox. Its fingerprint is real enough that plenty of low-risk Turnstile widgets pass on their own, and this package leans on that: it checks whether the response field is already filled and, if it is, hands you that token for free.

The wall shows up when the widget scores the session as risky. Turnstile weighs the IP and the session history, not the checkbox. From a datacenter IP with no trusted past, a fresh Camoufox session gets held at the "Verifying..." spinner or looped through an invisible challenge that never resolves. Waiting longer does nothing, because the token you need is minted by Cloudflare's risk engine, not by the interaction.

So when the native pass stalls, this reads the sitekey, sends it to Peak, and injects the token Cloudflare's `siteverify` will accept. Drop in an API key and the blocked run keeps moving.

## Install

```bash
pip install "camoufox-turnstile @ git+https://github.com/CircuitSavage/camoufox-turnstile" "camoufox[geoip]"
python -m camoufox fetch   # one-time: pull the patched Firefox build
```

Install from the repo, not from `pip install camoufox-turnstile`. That name on PyPI belongs to an unrelated project (a YOLO-based solver by Builker Labs) which also uses the `camoufox_turnstile` import name, so keep only one of the two installed.

Use 0.1.4 or later. 0.1.3 finds no sitekey on pages that draw the widget with `turnstile.render()`, and versions before it fail on every call made without a proxy (see Troubleshooting).

Tested on `camoufox` 0.5.11 from PyPI, which now prints a notice that the project is being renamed Camoucat. The `camoufox` import still works and this package only touches the page object, so the rename does not change anything here.

The package itself has no runtime dependencies. It drives the Camoufox page you already have. `camoufox` is the browser you run it against.

## Quickstart

```python
import asyncio
import os
from camoufox.async_api import AsyncCamoufox
from camoufox_turnstile import solve_turnstile, watch_turnstile

async def main():
    async with AsyncCamoufox(headless=True, humanize=True) as browser:
        page = await browser.new_page()
        await watch_turnstile(page)  # before goto: records turnstile.render() callbacks
        await page.goto("https://protected.example/login")
        await page.wait_for_timeout(2500)  # give Camoufox a chance to pass on its own

        # Returns an already-earned token if Camoufox passed on its own,
        # otherwise reads the sitekey, solves via Peak, injects the token.
        await solve_turnstile(page, api_key=os.environ["PEAK_API_KEY"])

        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")

asyncio.run(main())
```

Set the key once and let it read from the environment:

```bash
export PEAK_API_KEY=pk_your_api_key   # Windows: set PEAK_API_KEY=pk_your_api_key
```

```python
await solve_turnstile(page)  # picks up PEAK_API_KEY
```

A full runnable script is in [`examples/camoufox_example.py`](./examples/camoufox_example.py).

## Widgets drawn with `turnstile.render()`

Many sites skip the `<div class="cf-turnstile" data-sitekey="...">` markup and call `turnstile.render(el, {sitekey, callback})` from their own JavaScript. Two things change on those pages:

- **No `data-sitekey` attribute.** The iframe sits in a closed shadow root, so selectors and page JavaScript can't see it. Camoufox still lists the frame, and the frame URL carries the sitekey as a path segment. `read_sitekey` reads it from there. No setup needed.
- **No `data-callback` attribute.** The success callback is a function argument, often a closure inside a React or Vue component. Filling the hidden field is not enough on those pages: the component never learns a token arrived. `watch_turnstile(page)` records the callback when the site calls `render`, and `inject_token` runs it with the solved token.

Peak's public demo page is built this way, so you can check the whole path yourself:

```python
import asyncio
import os
from camoufox.async_api import AsyncCamoufox
from camoufox_turnstile import solve_turnstile, watch_turnstile

async def main():
    async with AsyncCamoufox(headless=True) as browser:
        page = await browser.new_page()
        await watch_turnstile(page)
        await page.goto("https://peak.fo/demo/cloudflare-turnstile")
        token = await solve_turnstile(page, api_key=os.environ["PEAK_API_KEY"])
        print(len(token))
        await page.get_by_role("button", name="Submit").click()
        await page.wait_for_timeout(3000)
        print("Verified valid" in await page.inner_text("body"))

asyncio.run(main())
```

Call `watch_turnstile` before `goto`. It takes a page or a browser context. Skip it and the demo page's Submit answers "That is not a valid token", because the page's own token state stayed empty.

Camoufox runs init scripts in an isolated world, the same as `page.evaluate`, so the watch has to cross into the page's world. It does that two ways. An inline `<script>` element works on a default launch. With `AsyncCamoufox(main_world_eval=True)` it also registers an `mw:` init script, and that route still works on a site whose Content-Security-Policy forbids inline scripts.

## Native pass vs. an API solve

Camoufox and Peak cover different failure modes. Use them together.

- **Let Camoufox try first.** Launch with `humanize=True`, a real locale, and, for anything that matters, a residential or ISP proxy. A clean fingerprint on a residential IP clears most non-interactive widgets with no solve at all. `solve_turnstile` returns that free token when it finds one.
- **Solve through Peak when it stalls.** Datacenter egress, a high-risk sitekey, or an aggressive site will hold the widget open no matter how good the browser is. That is the case Peak handles: it returns a token minted against the sitekey, independent of your browser session.
- **Match the egress.** If you pass a `proxy` to Peak, use the same IP the browser goes out on. A token solved from one network and replayed from another is more likely to be rejected server-side.

## What it does not do

- **Not the full-page interstitial.** The Cloudflare "Just a moment" page that gates a whole domain and sets `cf_clearance` is a different challenge from an embedded Turnstile widget. This package handles the widget, the one that renders a `cf-turnstile` element and a `cf-turnstile-response` field. For the interstitial, Peak has a separate `cloudflare5stask`, which needs a proxy; see the [docs](https://peak.fo/docs/turnstile?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile).
- **Not reCAPTCHA or hCaptcha.** Turnstile only.
- **No magic on a banned IP.** If the target has already blocked your IP range, get a better egress first. A valid token on a burned network still gets refused.

## API

### `await solve_turnstile(page, api_key=None, proxy=None, sitekey=None, timeout=180.0, use_existing=True, sitekey_wait=10.0)`

Get a valid Turnstile token onto a Camoufox `page` and inject it. Returns the token.

- `page`: a Camoufox (Playwright async) `Page` on a Turnstile-gated URL.
- `api_key`: Peak key (`pk_...`). Falls back to `PEAK_API_KEY`.
- `proxy`: optional proxy handed to Peak, e.g. `http://user:pass@host:port`. Use the same egress as the browser. With a proxy the call goes out as `turnstiletask`, without one as `turnstiletaskproxyless`. Both bill the same rate.
- `sitekey`: skip the DOM read and use this sitekey.
- `timeout`: seconds to wait on Peak.
- `use_existing`: if `True` (default), return a token Camoufox already earned instead of paying for a solve.
- `sitekey_wait`: seconds to keep looking for the widget before raising. `0` checks once.

### `await watch_turnstile(target)`

Record `turnstile.render()` callbacks on a page or a browser context. Call it before `goto`.

### `await read_sitekey(page, wait=0)`

Return the Turnstile sitekey on the page, or `None`. It checks `.cf-turnstile[data-sitekey]`, any `[data-sitekey]`, a `challenges.cloudflare.com` iframe the DOM can see, then the page's frame list. `wait` is how many seconds to keep looking.

### `sitekey_from_src(src)`

Pull the sitekey out of a Turnstile iframe URL. Reads the path form Cloudflare uses now (`.../rch/<id>/0x4AAA.../auto/...`) and the older `?sitekey=` form.

### `await existing_token(page)`

Return the token in `cf-turnstile-response` if Camoufox already passed the widget, else `None`.

### `await inject_token(page, token)`

Write `token` into the response field(s), then fire the widget's `data-callback` and every callback `watch_turnstile` recorded. Returns `True` if a callback was found and called. Camoufox evaluates scripts in an isolated world, so the call reaches the page's own function through `mw:` (when you launched with `main_world_eval=True`) or through an inline `<script>` element.

### `request_token(sitekey, url, api_key=None, proxy=None, timeout=180.0)`

The raw, blocking Peak call, in case you want the token without a page. Returns the token string or raises `PeakError`.

## How it works

1. If `use_existing`, read `cf-turnstile-response`; a filled field means Camoufox already passed, so return that token and skip the solve.
2. Read the sitekey from a `data-sitekey` attribute, or from the widget's frame URL when the site drew it with `turnstile.render()`. The lookup repeats for up to `sitekey_wait` seconds, since the frame shows up a moment after `goto` returns.
3. Call Peak `POST https://api.peak.fo/solve` with the `sitekey` and `url: page.url`, authenticated with `X-API-Key`. With a `proxy` the body carries `task_type: "turnstiletask"` and the proxy. Without one it carries `task_type: "turnstiletaskproxyless"`. Peak returns `{"success": true, "data": {"token": "..."}}`.
4. Inject the token into every `cf-turnstile-response` field (creating a hidden input if the widget hasn't rendered one).
5. Fire the widget's `data-callback`, and the `turnstile.render()` callbacks recorded by `watch_turnstile`, so the host page's success handler runs. Camoufox runs `page.evaluate` in an isolated world: the DOM is shared and the page's globals are not, so `window.onSuccess` does not exist there. The package tries Camoufox's `mw:` main-world prefix first, which needs `AsyncCamoufox(main_world_eval=True)`, then an inline `<script>` element, which needs no flag but loses to a Content-Security-Policy that forbids inline scripts.

The solve call blocks, so the async path runs it in a worker thread and never stalls the browser's event loop.

## Troubleshooting

The errors this package raises are strings you can grep for. Each one, and the three failures that show up after a solve, has a longer write-up on the Peak blog.

- **`PeakError: No Turnstile sitekey on the page. Has the widget rendered yet?` on a page that plainly shows the widget (0.1.3 and earlier).** Those versions looked for `data-sitekey` and for an iframe with `?sitekey=` in its `src`. A widget drawn with `turnstile.render()` has neither: the iframe is in a closed shadow root and the key is a path segment of its URL. 0.1.3 raised this on Peak's own demo page. 0.1.4 reads the key from the frame list. Reinstall from the repo.
- **`PeakError: Peak HTTP 400: {"success":false,"error":"Missing required fields: sitekey, url, proxy","error_code":"missing_fields"}`** Versions before 0.1.3 sent `turnstiletask` on every call. Peak requires a proxy for that task, so each call without `proxy=` failed, and that includes the quickstart. 0.1.3 sends `turnstiletaskproxyless` when you pass no proxy. Reinstall from the repo.
- **The token is in the field and the page's callback never ran (before 0.1.3).** Camoufox evaluates scripts in an isolated world, and the old injection looked for the `data-callback` function there. `inject_token` returned `False` on every Camoufox page. 0.1.3 calls the function in the page's own world. We checked it on Camoufox with a real Peak solve: 773-character token, field filled, callback fired, 1.4 seconds.
- **`inject_token` still returns `False` on a page with a strict Content-Security-Policy.** A policy that forbids inline scripts blocks the `<script>` route. Launch with `AsyncCamoufox(main_world_eval=True)` and the package uses the `mw:` route, which the policy does not touch.
- **`PeakError: No Turnstile sitekey on the page after 10s.`** `read_sitekey` looked for `data-sitekey` attributes and a `challenges.cloudflare.com` frame for the whole `sitekey_wait` and found none. Either the page has no Turnstile widget yet (it sits behind a click, a tab, or a later step of the form), or the site loads it from a host other than `challenges.cloudflare.com`. Trigger the step that shows the widget and call again, raise `sitekey_wait`, or pass `sitekey=` by hand. [How to find a Cloudflare Turnstile sitekey](https://blog.peak.fo/how-to-find-a-cloudflare-turnstile-sitekey/) shows the DevTools route and the places sites hide it.
- **`PeakError: No Peak API key.`** Neither `api_key=` nor `PEAK_API_KEY` was set. Keys start with `pk_`; the free one comes from the [dashboard](https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile).
- **`PeakError: Peak HTTP 403`.** Versions before commit `e0b9bb7` sent the solve call without a `User-Agent`, and Cloudflare in front of `api.peak.fo` refused it. Reinstall from the repo and the header is set for you.
- **`solve_turnstile` returned a token but the page never reacted.** The site passed its success handler to `turnstile.render()`, and nothing recorded it. Call `await watch_turnstile(page)` before `goto` (see the section above). If you did and it still fails, the site's Content-Security-Policy is blocking the inline script: launch with `AsyncCamoufox(main_world_eval=True)`. With no callback at all on the page, the hidden input holds the token and you submit the form yourself. [cf-turnstile-response is empty](https://blog.peak.fo/cf-turnstile-response-empty/) covers the ordering mistakes behind an empty field, and [the cf-turnstile-response token explained](https://blog.peak.fo/the-cf-turnstile-response-token-explained/) covers what the server does with the token once it arrives.
- **Camoufox passed the widget on its own, then the next request got a 403.** That is a different wall. A Turnstile token satisfies a widget on a form. A 403 interstitial wants a `cf_clearance` cookie from the 5-second challenge, which is Peak's `cloudflare5stask`, not this package. [Turnstile token vs cookie](https://blog.peak.fo/cloudflare-turnstile-token-vs-cookie/) tells the two apart, [Cloudflare Turnstile 403](https://blog.peak.fo/cloudflare-turnstile-403-scraper-fix/) walks through the fix, and [the Cloudflare 5-second challenge explained](https://blog.peak.fo/the-cloudflare-5-second-challenge-explained/) covers the interstitial itself.
- **The widget shows an error code** such as 110200, 300030 or 600010. [Cloudflare Turnstile error codes](https://blog.peak.fo/cloudflare-turnstile-error-codes/) groups them by what failed, from a domain missing on the sitekey's allowlist to a challenge run that died inside the iframe.

Two longer reads for this stack: [How to scrape Cloudflare-protected sites without getting blocked](https://blog.peak.fo/how-to-scrape-cloudflare-protected-sites-without-getting-blocked/) (also on [Hashnode](https://peakfo.hashnode.dev/how-to-scrape-cloudflare-protected-sites-without-getting-blocked)) covers the IP and fingerprint side that decides whether Camoufox passes on its own, and the [2026 Turnstile developer guide](https://blog.peak.fo/how-to-solve-cloudflare-turnstile-in-2026-dev-guide/) covers the token flow end to end.

## Powered by Peak

This uses [Peak](https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile), a solver built for Cloudflare Turnstile and the 5-second challenge.

- **[$0.90 per 1,000](https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile#pricing)** successful Turnstile solves, down to **$0.35 at volume**.
- **Pay only for successes.** A failed solve is not billed.
- **About 1,000 free solves** to start, no card.

→ [Get a free API key](https://peak.fo/?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile) · [Turnstile docs](https://peak.fo/docs/turnstile?utm_source=github&utm_medium=readme&utm_campaign=packages&utm_content=camoufox-turnstile)

## Related

Same pattern for other stacks: [playwright-turnstile](https://github.com/CircuitSavage/playwright-turnstile) · [patchright-turnstile](https://github.com/CircuitSavage/patchright-turnstile) · [nodriver-turnstile](https://github.com/CircuitSavage/nodriver-turnstile) · [pydoll-turnstile](https://github.com/CircuitSavage/pydoll-turnstile) · [drissionpage-turnstile](https://github.com/CircuitSavage/drissionpage-turnstile) · [selenium-turnstile](https://github.com/CircuitSavage/selenium-turnstile) · [botasaurus-turnstile](https://github.com/CircuitSavage/botasaurus-turnstile) · [scrapling-turnstile](https://github.com/CircuitSavage/scrapling-turnstile) · [crawlee-turnstile](https://github.com/CircuitSavage/crawlee-turnstile) · [puppeteer-extra-plugin-turnstile](https://github.com/CircuitSavage/puppeteer-extra-plugin-turnstile) · [browser-use-turnstile](https://github.com/CircuitSavage/browser-use-turnstile) · [scrapy-turnstile](https://github.com/CircuitSavage/scrapy-turnstile) · [turnstile-curl](https://github.com/CircuitSavage/turnstile-curl) · [cloudscraper-turnstile](https://github.com/CircuitSavage/cloudscraper-turnstile) · [crawl4ai-turnstile](https://github.com/CircuitSavage/crawl4ai-turnstile). Full list in [awesome-turnstile-solvers](https://github.com/CircuitSavage/awesome-turnstile-solvers).

If you want to know what the widget does before it hands out a token, [cloudflare-turnstile-reversed](https://github.com/CircuitSavage/cloudflare-turnstile-reversed) documents the challenge flow, the widget parameters and the fingerprinting it runs.

## Legitimate use

Built for automation, QA, and scraping public data. Respect each site's Terms of Service and `robots.txt`, and don't point it at credential-stuffing or other abuse. How you use it is on you.

## License

MIT. See [LICENSE](./LICENSE).
