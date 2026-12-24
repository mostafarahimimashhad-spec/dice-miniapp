"""Secure Telegram Mini App API for the dice game."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import BOT_TOKEN, DB_PATH
from database import DB

app = FastAPI(title="Dice Mini App API", docs_url=None, redoc_url=None)
db = DB(DB_PATH)
with db.conn() as _conn:
    _conn.execute("""CREATE TABLE IF NOT EXISTS dice_webapp_rounds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        stake INTEGER NOT NULL,
        roll INTEGER NOT NULL,
        percent INTEGER NOT NULL,
        delta INTEGER NOT NULL,
        balance_after INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(request_id, user_id),
        FOREIGN KEY(user_id) REFERENCES users(user_id)
    )""")
BASE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE, "dice_miniapp")
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")

# Keep the existing game's exact payout table.
PERCENT = {1: -10, 2: -5, 3: 0, 4: 5, 5: 7, 6: 10}
MIN_STAKE = 10
MAX_STAKE = 10_000_000
INIT_DATA_MAX_AGE = 3600


class RollRequest(BaseModel):
    init_data: str = Field(min_length=1, max_length=8192)
    stake: int = Field(ge=MIN_STAKE, le=MAX_STAKE)
    request_id: str = Field(min_length=16, max_length=64)


class AuthRequest(BaseModel):
    init_data: str = Field(min_length=1, max_length=8192)


def validate_init_data(init_data: str) -> dict:
    if not BOT_TOKEN:
        raise HTTPException(503, "توکن ربات در سرور تنظیم نشده است.")
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        received_hash = pairs.pop("hash")
        auth_date = int(pairs["auth_date"])
        user = json.loads(pairs["user"])
    except Exception:
        raise HTTPException(401, "اطلاعات ورود تلگرام معتبر نیست.")
    if abs(int(time.time()) - auth_date) > INIT_DATA_MAX_AGE:
        raise HTTPException(401, "نشست تلگرام منقضی شده است؛ دوباره وارد شو.")
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise HTTPException(401, "اعتبارسنجی تلگرام ناموفق بود.")
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(401, "شناسه کاربر تلگرام پیدا نشد.")
    return user


@app.get("/")
def index():
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


@app.post("/api/me")
def me(body: AuthRequest):
    user = validate_init_data(body.init_data)
    uid = int(user["id"])
    with db.conn() as c:
        row = c.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
    if not row:
        raise HTTPException(403, "ابتدا در ربات دستور /start را اجرا کن.")
    return {"balance": int(row["balance"])}


@app.post("/api/roll")
def roll(body: RollRequest):
    user = validate_init_data(body.init_data)
    uid = int(user["id"])
    roll_value = secrets.randbelow(6) + 1
    percent = PERCENT[roll_value]
    delta = int(body.stake * percent / 100)
    now = db.now()
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute(
            "SELECT roll,percent,delta,balance_after,stake FROM dice_webapp_rounds WHERE request_id=? AND user_id=?",
            (body.request_id, uid),
        ).fetchone()
        if old:
            return {"roll": int(old["roll"]), "percent": int(old["percent"]),
                    "delta": int(old["delta"]), "balance": int(old["balance_after"]),
                    "stake": int(old["stake"]), "replayed": True}
        row = c.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
        if not row:
            raise HTTPException(403, "ابتدا در ربات دستور /start را اجرا کن.")
        before = int(row["balance"])
        if body.stake > before:
            raise HTTPException(400, "موجودی برای این مبلغ کافی نیست.")
        after = max(0, before + delta)
        delta = after - before
        c.execute("UPDATE users SET balance=? WHERE user_id=?", (after, uid))
        c.execute(
            "INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
            (uid, delta, "game:dice", f"webapp:{body.request_id}", after, now),
        )
        c.execute(
            "INSERT INTO dice_games(user_id,stake,roll,percent,delta,balance_after,created_at) VALUES(?,?,?,?,?,?,?)",
            (uid, body.stake, roll_value, percent, delta, after, now),
        )
        c.execute(
            """INSERT INTO dice_webapp_rounds
               (request_id,user_id,stake,roll,percent,delta,balance_after,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (body.request_id, uid, body.stake, roll_value, percent, delta, after, now),
        )
    return {"roll": roll_value, "percent": percent, "delta": delta, "balance": after,
            "stake": body.stake, "replayed": False}
