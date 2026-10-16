import os
import sqlite3
import uuid
from contextlib import closing
from importlib.metadata import version as package_version
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from app.tracing import install_tracing

NAME = "zarinpal"
BASE = (os.getenv("ZARINPAL_BASE_URL") or "https://api.zarinpal.com/pg/v4/payment").rstrip("/")
MERCHANT = os.getenv("ZARINPAL_MERCHANT_ID", "")
PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "https://getmirza.ir").rstrip("/")
DB = os.getenv("ZARINPAL_DB", "/data/zarinpal.sqlite3")
PREFIX = "/api/zarinpal/v1"
app = FastAPI(title="Mirza ZarinPal Payment Provider", version=package_version("mirza-zarinpal-ipg"), docs_url=f"{PREFIX}/docs", openapi_url=f"{PREFIX}/openapi.json")
install_tracing(app)


class PaymentRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    amount: int = Field(gt=0)
    callback_url: AnyHttpUrl
    description: str = Field(default="Mirza", max_length=500)
    phone: str | None = None
    email: str | None = None


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS payments (id TEXT PRIMARY KEY, provider_id TEXT, amount INTEGER, return_url TEXT, status TEXT, payment_url TEXT)")
    return conn


def configured() -> bool:
    return bool(BASE and MERCHANT and PUBLIC_BASE_URL)


def result_url(base: str, uid: str, success: bool) -> str:
    parsed = urlparse(base)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update({"success": str(success).lower(), "payment_id": uid})
    return urlunparse(parsed._replace(query=urlencode(query)))


@app.get(f"{PREFIX}/health")
async def health() -> dict[str, str]:
    return {"status": "up", "provider": NAME}


@app.get(f"{PREFIX}/ready")
async def ready() -> dict[str, str]:
    if not configured():
        raise HTTPException(status_code=503, detail="provider not configured")
    return {"status": "ready", "provider": NAME}


@app.post(f"{PREFIX}/payments")
async def create_payment(payload: PaymentRequest) -> dict[str, str | int]:
    if not configured():
        raise HTTPException(status_code=503, detail="provider not configured")
    uid = str(uuid.uuid4())
    provider_callback = f"{PUBLIC_BASE_URL}{PREFIX}/payments/{uid}/callback"
    request_data = {
        "merchant_id": MERCHANT,
        "amount": payload.amount,
        "description": payload.description,
        "callback_url": provider_callback,
        "metadata": {"mobile": payload.phone, "email": payload.email},
    }
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(f"{BASE}/request.json", json=request_data)
        response.raise_for_status()
        result = response.json()
    data = result.get("data", {})
    if data.get("code") != 100 or not isinstance(data.get("authority"), str):
        raise HTTPException(status_code=502, detail="ZarinPal did not create a payment")
    provider_id = data["authority"]
    payment_url = f"https://www.zarinpal.com/pg/StartPay/{provider_id}"
    with closing(db()) as conn:
        conn.execute("INSERT INTO payments VALUES (?,?,?,?,?,?)", (uid, provider_id, payload.amount, str(payload.callback_url), "PENDING", payment_url))
        conn.commit()
    return {"uid": uid, "status": "PENDING", "amount": payload.amount, "payment_url": payment_url, "callback_url": str(payload.callback_url)}


@app.get(f"{PREFIX}/payments/{{uid}}", response_model=None)
async def get_payment(uid: str) -> dict[str, str | int] | JSONResponse:
    with closing(db()) as conn:
        row = conn.execute("SELECT id,provider_id,amount,status,payment_url FROM payments WHERE id=?", (uid,)).fetchone()
    if row is None:
        return JSONResponse({"detail": "payment not found"}, status_code=404)
    return {"uid": row[0], "provider_id": row[1], "amount": row[2], "status": row[3], "payment_url": row[4]}


@app.get(f"{PREFIX}/payments/{{uid}}/start", response_model=None)
async def start_payment(uid: str) -> RedirectResponse | JSONResponse:
    with closing(db()) as conn:
        row = conn.execute("SELECT payment_url,status FROM payments WHERE id=?", (uid,)).fetchone()
    if row is None:
        return JSONResponse({"detail": "payment not found"}, status_code=404)
    if row[1] != "PENDING":
        raise HTTPException(status_code=409, detail="payment cannot be started")
    return RedirectResponse(row[0], status_code=303)


@app.get(f"{PREFIX}/payments/{{uid}}/callback", response_model=None)
async def payment_callback(uid: str, request: Request) -> RedirectResponse | JSONResponse:
    with closing(db()) as conn:
        row = conn.execute("SELECT provider_id,amount,return_url,status FROM payments WHERE id=?", (uid,)).fetchone()
    if row is None:
        return JSONResponse({"detail": "payment not found"}, status_code=404)
    if row[3] == "SUCCESS":
        return RedirectResponse(result_url(row[2], uid, True), status_code=303)
    authority = request.query_params.get("Authority", "")
    state = request.query_params.get("Status", "").upper()
    status_value = "FAILED"
    if state == "OK" and authority == row[0] and configured():
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(f"{BASE}/verify.json", json={"merchant_id": MERCHANT, "amount": row[1], "authority": authority})
            response.raise_for_status()
            result = response.json()
        data = result.get("data", {})
        if data.get("code") in (100, 101) and data.get("amount", row[1]) == row[1]:
            status_value = "SUCCESS"
    with closing(db()) as conn:
        conn.execute("UPDATE payments SET status=? WHERE id=?", (status_value, uid))
        conn.commit()
    return RedirectResponse(result_url(row[2], uid, status_value == "SUCCESS"), status_code=303)
