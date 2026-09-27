# ZarinPal payment adapter

This service adapts ZarinPal's v4 payment API to Shop's payment contract at
`/api/zarinpal/v1`. It records the Mirza payment UID separately from the
ZarinPal authority and marks a payment successful only after verification.
Payment amounts are rial.

Copy `.env.example` to `.env` and set `ZARINPAL_MERCHANT_ID`. Add the public
callback origin in `PUBLIC_BASE_URL`. Health is available at
`/api/zarinpal/v1/health`; readiness returns unavailable until the merchant is
configured.

Run the adapter tests with `PYTHONPATH=. uv run --with-requirements
requirements-dev.txt pytest -q`.
