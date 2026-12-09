"""Telegram mini-ilova initData imzosini tekshirish.
https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

MAX_AGE = 7 * 24 * 3600


class AuthError(Exception):
    pass


def check_init_data(init_data: str, bot_token: str, max_age: int = MAX_AGE) -> dict:
    if not init_data or not bot_token:
        raise AuthError("initData yo'q")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop("hash", "")
    if not got:
        raise AuthError("hash yo'q")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, got):
        raise AuthError("imzo noto'g'ri")
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        raise AuthError("auth_date noto'g'ri")
    if max_age and time.time() - auth_date > max_age:
        raise AuthError("initData eskirgan")
    try:
        user = json.loads(pairs.get("user", "{}"))
    except ValueError:
        raise AuthError("user noto'g'ri")
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise AuthError("user yo'q")
    return user
