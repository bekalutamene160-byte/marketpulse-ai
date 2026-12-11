"""NexaTech demo store — the FastAPI app (storefront, WC-compatible API, admin).

Run:  uv run uvicorn nexatech_store.main:app --port 8901  (from nexatech-store/)

- ``GET  /``                        storefront, labelled SYNTHETIC DATA
- ``GET  /wp-json/wc/v3/products``      WooCommerce-style list (Basic auth)
- ``GET  /wp-json/wc/v3/products/{id}`` WooCommerce-style detail (Basic auth)
- ``GET  /admin``                   admin page (products, webhooks, log)
- ``POST /admin/webhooks``          register a webhook (URL + secret + topic)
- ``POST /admin/webhooks/{id}/delete``
- ``POST /admin/price-change``      change a price → signed webhook deliveries

The admin pages exist to simulate the shop OWNER changing a price in their
store admin (the §20 Phase 14 exit gate's trigger). Nothing here is
production shop code; it is the smallest faithful WooCommerce stand-in.
"""

from __future__ import annotations

import base64
import html
import hmac
import os
from typing import Any

import httpx
from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from nexatech_store.store import (
    ALLOWED_TOPICS,
    CONSUMER_KEY,
    CONSUMER_SECRET,
    DeliveryResult,
    Store,
)

app = FastAPI(title="NexaTech demo store", docs_url=None, redoc_url=None)
store = Store()

_PAGE_STYLE = """
  <style>
    :root { color-scheme: dark; }
    body { margin: 0; font-family: system-ui, sans-serif; background: #0b1120; color: #e2e8f0; }
    main { max-width: 880px; margin: 0 auto; padding: 24px 16px 64px; }
    h1 { font-size: 1.4rem; margin: 0 0 4px; }
    h2 { font-size: 1.05rem; margin: 28px 0 8px; color: #fbbf24; }
    .banner { border: 1px solid #f59e0b; background: #451a03; color: #fde68a;
              border-radius: 8px; padding: 10px 14px; margin: 14px 0; font-size: 0.9rem; }
    .card { border: 1px solid #334155; border-radius: 10px; padding: 14px 16px; margin: 10px 0; background: #0f172a; }
    .price { font-size: 1.15rem; font-weight: 600; color: #7dd3fc; }
    .muted { color: #94a3b8; font-size: 0.85rem; }
    code { background: #1e293b; padding: 1px 6px; border-radius: 4px; font-size: 0.85rem; }
    input, select { background: #1e293b; border: 1px solid #475569; color: #e2e8f0;
                    border-radius: 6px; padding: 6px 10px; font-size: 0.9rem; }
    button { background: #0284c7; border: 0; color: white; border-radius: 6px;
             padding: 7px 14px; font-size: 0.9rem; cursor: pointer; }
    button.danger { background: #b91c1c; }
    table { border-collapse: collapse; width: 100%; font-size: 0.85rem; }
    th, td { border-bottom: 1px solid #1e293b; text-align: left; padding: 6px 8px; }
    .ok { color: #4ade80; } .bad { color: #f87171; }
    form.inline { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin: 6px 0; }
    label { font-size: 0.85rem; color: #94a3b8; }
  </style>
"""


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{html.escape(title)}</title>{_PAGE_STYLE}</head>"
        f"<body><main>{body}</main></body></html>"
    )


def _banner() -> str:
    return (
        "<div class='banner'><strong>NexaTech demo store — SYNTHETIC DATA.</strong> "
        "This shop, its catalogue and every price are fictional demo fixtures for the "
        "MarketPulse AI integration exercise. Not a real store; not real products.</div>"
    )


def _check_basic_auth(request: Request) -> bool:
    header = request.headers.get("Authorization") or ""
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip()).decode()
        key, _, secret = decoded.partition(":")
    except Exception:  # noqa: BLE001 - malformed basic auth is just unauthorized
        return False
    # Constant-time compares: even a demo store does not leak credentials by timing.
    return hmac.compare_digest(key, CONSUMER_KEY) and hmac.compare_digest(secret, CONSUMER_SECRET)


def _require_admin(request: Request, *, state_change: bool = False) -> None:
    """Protect the demo-only admin surface; disabled unless explicitly enabled."""
    enabled = os.environ.get("NEXATECH_ADMIN_ENABLED", "false").lower() == "true"
    password = os.environ.get("NEXATECH_ADMIN_PASSWORD", "")
    if not enabled:
        raise HTTPException(status_code=404, detail="Not found")
    if len(password) < 20:
        raise HTTPException(status_code=503, detail="Demo admin is not configured securely")
    header = request.headers.get("Authorization", "")
    scheme = ""
    try:
        scheme, token = header.split(" ", 1)
        decoded = base64.b64decode(token, validate=True).decode("utf-8")
        username, separator, supplied = decoded.partition(":")
    except (ValueError, UnicodeDecodeError):
        username, separator, supplied = "", "", ""
    valid = (
        scheme.lower() == "basic"
        and bool(separator)
        and hmac.compare_digest(username, "admin")
        and hmac.compare_digest(supplied, password)
    )
    if not valid:
        raise HTTPException(
            status_code=401,
            detail="Admin authentication required",
            headers={"WWW-Authenticate": 'Basic realm="NexaTech demo admin"'},
        )
    if state_change:
        origin = request.headers.get("origin")
        expected = str(request.base_url).rstrip("/")
        if origin is None or origin.rstrip("/") != expected:
            raise HTTPException(status_code=403, detail="Cross-origin admin request rejected")


def _post_webhook(url: str, *, content: bytes, headers: dict[str, str], timeout: float) -> Any:
    """No redirects and no ambient proxy configuration for demo webhook delivery."""
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=timeout) as client:
        return client.post(url, content=content, headers=headers)


def _auth_error() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={
            "code": "woocommerce_rest_authentication_error",
            "message": "Incorrect or missing consumer key / consumer secret.",
            "data": {"status": 401},
        },
        headers={"WWW-Authenticate": "Basic"},
    )


# --- storefront ---------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def storefront() -> HTMLResponse:
    cards = []
    for product in store.products():
        cards.append(
            f"<div class='card'><strong>{html.escape(str(product['name']))}</strong> "
            f"<span class='muted'>SKU {html.escape(str(product['sku']))}</span><br>"
            f"<span class='price'>${html.escape(str(product['price']))}</span> "
            f"<span class='muted'>stock: {html.escape(str(product['stock_status']))}</span><br>"
            f"<span class='muted'>{html.escape(str(product['description']))}</span></div>"
        )
    return _page(
        "NexaTech demo store",
        f"<h1>NexaTech demo store</h1>{_banner()}{''.join(cards)}",
    )


# --- WooCommerce-compatible catalogue API --------------------------------------


def _wc_product(product: dict[str, object]) -> dict[str, object]:
    """The REST shape WooCommerce v3 exposes (the fields MarketPulse reads)."""
    return {
        "id": product["id"],
        "name": product["name"],
        "slug": str(product["permalink"]).strip("/").split("/")[-1],
        "permalink": product["permalink"],
        "description": product["description"],
        "sku": product["sku"],
        "price": product["price"],
        "regular_price": product["regular_price"],
        "stock_status": product["stock_status"],
        "attributes": product["attributes"],
        "meta_data": product["meta_data"],
        "status": "publish",
        "type": "simple",
    }


@app.get("/wp-json/wc/v3/products")
def wc_products(request: Request) -> Response:
    if not _check_basic_auth(request):
        return _auth_error()
    return JSONResponse([_wc_product(p) for p in store.products()])


@app.get("/wp-json/wc/v3/products/{product_id}")
def wc_product_detail(product_id: int, request: Request) -> Response:
    if not _check_basic_auth(request):
        return _auth_error()
    product = store.product(product_id)
    if product is None:
        return JSONResponse(
            status_code=404,
            content={
                "code": "woocommerce_rest_product_invalid_id",
                "message": "Invalid product ID.",
                "data": {"status": 404},
            },
        )
    return JSONResponse(_wc_product(product))


# --- admin ----------------------------------------------------------------------


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request) -> HTMLResponse:
    _require_admin(request)
    product_rows = []
    for product in store.products():
        product_rows.append(
            f"<div class='card'><strong>#{product['id']} {html.escape(str(product['name']))}</strong> "
            f"<span class='price'>${html.escape(str(product['price']))}</span>"
            f"<form class='inline' method='post' action='/admin/price-change'>"
            f"<input type='hidden' name='product_id' value='{product['id']}'>"
            f"<label>new price $</label>"
            f"<input name='price' value='{html.escape(str(product['price']))}' size='9' pattern='\\d+(\\.\\d{{1,2}})?' required> "
            f"<button type='submit'>Change price</button></form></div>"
        )
    hook_rows = []
    for hook in store.webhooks():
        secret_masked = hook["secret"][:3] + "…" + hook["secret"][-2:]
        hook_rows.append(
            f"<tr><td><code>{html.escape(hook['id'])}</code></td>"
            f"<td><code>{html.escape(hook['url'])}</code></td>"
            f"<td>{html.escape(hook['topic'])}</td>"
            f"<td class='muted'>{html.escape(secret_masked)}</td>"
            f"<td><form method='post' action='/admin/webhooks/{html.escape(hook['id'])}/delete'>"
            f"<button class='danger' type='submit'>Delete</button></form></td></tr>"
        )
    delivery_rows = []
    for entry in store.deliveries()[:20]:
        status_text = (
            f"<span class='ok'>HTTP {entry['response_status']}</span>"
            if entry["ok"]
            else f"<span class='bad'>{html.escape(str(entry['error'] or 'failed'))}</span>"
        )
        delivery_rows.append(
            f"<tr><td class='muted'>{html.escape(str(entry['at']))}</td>"
            f"<td><code>{html.escape(str(entry['delivery_id']))}</code></td>"
            f"<td>{html.escape(str(entry['topic']))}</td><td>{status_text}</td></tr>"
        )
    body = f"""
    <h1>NexaTech store admin (demo)</h1>{_banner()}
    <h2>Catalogue — change a price</h2>
    <p class='muted'>Saving a price delivers a signed <code>product.updated</code> webhook to
    every registered hook, exactly like WooCommerce does.</p>
    {''.join(product_rows)}
    <h2>Webhooks</h2>
    <!-- data-testid on the three controls: the labels here are plain text (no
         for/id), so the walkthrough's automated gate
         (frontend/e2e/walkthrough.spec.ts) targets these stable hooks instead. -->
    <form class='inline' method='post' action='/admin/webhooks'>
      <label>delivery URL</label>
      <input name='url' size='52' data-testid='webhook-url-input' placeholder='http://localhost:8000/api/v1/webhooks/woocommerce/&lt;source_id&gt;' required>
      <label>secret</label>
      <input name='secret' size='24' data-testid='webhook-secret-input' placeholder='the one-time webhook secret' required>
      <label>topic</label>
      <select name='topic' data-testid='webhook-topic-select'>{''.join(f"<option>{t}</option>" for t in ALLOWED_TOPICS)}</select>
      <button type='submit'>Register webhook</button>
    </form>
    <table><tr><th>id</th><th>delivery URL</th><th>topic</th><th>secret</th><th></th></tr>
    {''.join(hook_rows) or '<tr><td colspan=5 class=muted>No webhooks registered yet.</td></tr>'}</table>
    <h2>Delivery log (latest 20)</h2>
    <table><tr><th>when</th><th>delivery id</th><th>topic</th><th>result</th></tr>
    {''.join(delivery_rows) or '<tr><td colspan=4 class=muted>No deliveries yet.</td></tr>'}</table>
    """
    return _page("NexaTech admin", body)


@app.post("/admin/webhooks")
def register_webhook(
    request: Request,
    url: str = Form(...),
    secret: str = Form(...),
    topic: str = Form("product.updated"),
) -> Response:
    _require_admin(request, state_change=True)
    hook = store.register_webhook(url.strip(), secret.strip(), topic.strip())
    if hook is None:
        return _page(
            "Invalid webhook",
            f"<h1>Rejected</h1>{_banner()}<p>The URL must be http(s), the secret at least 8 "
            f"characters, and the topic one of {', '.join(ALLOWED_TOPICS)}.</p>"
            f"<p><a href='/admin'>Back to admin</a></p>",
        )
    return Response(status_code=303, headers={"Location": "/admin"})


@app.post("/admin/webhooks/{hook_id}/delete")
def delete_webhook(hook_id: str, request: Request) -> Response:
    _require_admin(request, state_change=True)
    store.delete_webhook(hook_id)
    return Response(status_code=303, headers={"Location": "/admin"})


@app.post("/admin/price-change")
def price_change(
    request: Request, product_id: int = Form(...), price: str = Form(...)
) -> Response:
    _require_admin(request, state_change=True)
    product = store.set_price(product_id, price.strip())
    if product is None:
        return _page(
            "Invalid price change",
            f"<h1>Rejected</h1>{_banner()}<p>The price must look like <code>1080.00</code> and "
            f"the product must exist.</p><p><a href='/admin'>Back to admin</a></p>",
        )
    results: list[DeliveryResult] = store.deliver_product_update(product, _post_webhook)
    rows = [
        f"<li><code>{html.escape(r.delivery_id)}</code> → <code>{html.escape(r.url)}</code> — "
        + (
            f"<span class='ok'>delivered (HTTP {r.response_status})</span>"
            if r.ok
            else f"<span class='bad'>FAILED: {html.escape(str(r.error))}</span>"
        )
        + "</li>"
        for r in results
    ]
    body = (
        f"<h1>Price saved</h1>{_banner()}"
        f"<p>#{product['id']} <strong>{html.escape(str(product['name']))}</strong> is now "
        f"<span class='price'>${html.escape(str(product['price']))}</span>.</p>"
        f"<h2>Webhook deliveries</h2><ul>{''.join(rows) or '<li class=muted>No webhooks registered — nothing was delivered.</li>'}</ul>"
        f"<p><a href='/admin'>Back to admin</a> · <a href='/'>Storefront</a></p>"
    )
    return _page("Price saved", body)


@app.get("/healthz")
def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok", "store": "nexatech-demo", "is_demo_data": True})
