"""Inkassa mini-ilovasi: /inkassa/app/ (statistika). Faqat ruxsat berilgan foydalanuvchilar."""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse, Response

from auth import AuthError, check_init_data

from . import bot as ink
from . import stats, store

router = APIRouter()
HTML = Path(__file__).with_name("app.html")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _tekshir(init_data: str | None) -> dict:
    try:
        u = check_init_data(init_data or "", ink.TOKEN)
    except AuthError as e:
        raise HTTPException(401, str(e))
    if not ink.ruxsat(u["id"]):
        raise HTTPException(403, "ruxsat yo'q")
    return u


def _oy(oy: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", oy or "")
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise HTTPException(400, "oy noto'g'ri")
    return int(m.group(1)), int(m.group(2))


def _fayl(data: bytes, nom: str) -> Response:
    return Response(data, media_type=XLSX,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(nom)}"})


@router.get("/inkassa/app")
def app_redirect():
    return RedirectResponse("/inkassa/app/")


@router.get("/inkassa/app/")
def app_page():
    return FileResponse(HTML, media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/inkassa/app/api/stats")
def api_stats(oy: str = Query(...), x_init_data: str | None = Header(default=None)):
    _tekshir(x_init_data)
    return stats.oylik(*_oy(oy))


@router.get("/inkassa/app/api/excel")
def api_excel(oy: str = Query(...), init: str = Query("")):
    _tekshir(init)
    y, m = _oy(oy)
    return _fayl(stats.excel(y, m), f"инкассация {y}-{m:02d}.xlsx")


@router.get("/inkassa/app/api/fayl")
def api_fayl(kun: str = Query(...), init: str = Query("")):
    _tekshir(init)
    try:
        d = datetime.strptime(kun, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "kun noto'g'ri")
    f = store.kun_fayli(d)
    if not f:
        raise HTTPException(404, "fayl yo'q")
    return _fayl(f[1], f[0])
