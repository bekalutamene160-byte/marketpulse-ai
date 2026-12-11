# NexaTech demo store

A **synthetic** WooCommerce-shaped shop used as the integration target for
MarketPulse AI Phase 14. It is not a real store: every product is fictional,
carries `is_demo_data = true` meta, and the storefront says so in plain text.

## What it provides

| Surface | Purpose |
| --- | --- |
| `GET /wp-json/wc/v3/products[/{id}]` | WooCommerce-v3-shaped catalogue API with HTTP Basic auth (`ck_nexatech_demo` / `cs_nexatech_demo`) |
| `GET /` storefront | clearly-labelled synthetic catalogue |
| `GET /admin` | opt-in, password-protected local admin: change a price, register webhooks, delivery log |
| signed webhooks | `POST` `product.updated` with `X-WC-Webhook-Topic`, `X-WC-Webhook-Delivery-ID`, `X-WC-Webhook-Signature` = `base64(HMAC-SHA256(raw body, secret))` and the `X-WC-Webhook-Timestamp` replay-window header |

State lives in `data/store_state.json` (created from seed on first run,
atomic writes). That file contains the registered webhook secrets — it is
git-ignored and must never be committed or shipped.

## Run it

```powershell
cd nexatech-store
uv sync
$env:NEXATECH_ADMIN_ENABLED = 'true'
$env:NEXATECH_ADMIN_PASSWORD = 'use-a-random-password-at-least-20-chars'
$env:NEXATECH_ADMIN_ALLOW_LOCAL_WEBHOOKS = 'true'
$env:NEXATECH_WEBHOOK_ALLOWED_HOSTS = '127.0.0.1,localhost,::1'
uv run uvicorn nexatech_store.main:app --port 8901
```

The storefront and authenticated WooCommerce-compatible read API work by default.
The admin is disabled unless all of `NEXATECH_ADMIN_ENABLED=true`, a strong
`NEXATECH_ADMIN_PASSWORD` (at least 20 characters), and the local-only webhook
settings are explicitly configured. Use HTTP Basic authentication with username
`admin`. For local webhook testing, set `NEXATECH_ADMIN_ALLOW_LOCAL_WEBHOOKS=true`
and `NEXATECH_WEBHOOK_ALLOWED_HOSTS=127.0.0.1,localhost,::1`.

The demo store deliberately accepts only configured loopback webhook destinations;
it is not a general-purpose webhook relay. Cross-origin admin mutations are rejected.
Public deployments should leave admin disabled. The full MarketPulse walkthrough
lives in `docs/LIVE_DEMO_GUIDE.md`.

## Test it

```bash
cd nexatech-store
uv run pytest
```

## Security notes

- The consumer key/secret are **demo fixtures**, fixed in code on purpose —
  never reuse them for a real store.
- The webhook secret is chosen by whoever registers the hook (paste the
  one-time secret MarketPulse shows when you approve the API source). The
  admin page masks it after registration.
- Admin controls are disabled by default, require a separately configured
  password, reject cross-origin mutations, and only deliver to configured
  loopback hosts. Never enable the admin on the public read-only demo.
- Delivery failures are logged honestly in the admin delivery log; the price
  change itself is still saved (the store owner changed it regardless).
