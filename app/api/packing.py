# -*- coding: utf-8 -*-
"""T-101: Упаковочный лист (/api/packing/*)."""
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api._common import (
    XLSX_MEDIA,
    _parse_window400,
    article_tokens_service,
    get_db,
)
from app.services import excel_io, packing as packing_service

router = APIRouter()


@router.get("/packing/draft")
def api_packing_draft(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    target_days: int = Query(30, ge=1, le=365),
    wish: int = Query(0, ge=0),
    wish_step: str = Query(""),
    max_per_size: int = Query(0, ge=0),
    rehab_units: int = Query(0, ge=0),
    article_like: Optional[str] = Query(None),
    articles: Optional[str] = Query(None, description="CSV списка «Артикулы» (артикулы/баркоды/nmID/Ozon), как в детализациях"),
    cabinet_codes: Optional[str] = Query(None, description="CSV кодов связок"),
    include_ozon: int = Query(0),
    db: Session = Depends(get_db),
):
    try:
        if not date_from or not date_to:
            raise HTTPException(status_code=400, detail="Укажите период: date_from и date_to")
        from_, to_ = _parse_window400(date_from, date_to)
        codes = [c.strip() for c in (cabinet_codes or "").split(",") if c.strip()] or None
        tokens = article_tokens_service.split_tokens(articles)
        arts, matched = article_tokens_service.resolve_articles(db, tokens) \
            if tokens else (None, set())
        draft = packing_service.build_draft(
            db,
            date_from=from_,
            date_to=to_,
            target_days=target_days,
            wish=wish,
            wish_step=wish_step,
            max_per_size=max_per_size,
            rehab_units=rehab_units,
            article_like=article_like,
            articles=arts,
            cabinet_codes=codes,
            include_ozon=bool(include_ozon),
        )
        if tokens:
            up_all = {t.upper() for t in tokens}
            draft["articles"] = {
                "tokens": len(tokens),
                "matched": len(up_all & {m.upper() for m in matched}),
                "unmatched": sorted(up_all - {m.upper() for m in matched})[:50],
            }
        return draft
    except packing_service.PackingError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/packing/commit")
def api_packing_commit(payload: dict = Body(...), db: Session = Depends(get_db)):
    try:
        draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else payload
        return packing_service.commit_draft(db, draft)
    except packing_service.PackingError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/packing/history")
def api_packing_history(limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    return {"items": packing_service.list_packing_lists(db, limit=limit)}


@router.post("/packing/export")
def api_packing_export(payload: dict = Body(...)):
    """Скачать текущий черновик в Excel без списания остатков."""
    draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else payload
    cols = payload.get("cols") or None
    df = packing_service.export_draft_frame(draft, cols)
    buf = excel_io.df_to_excel_stream(df, "Упаковочный лист")
    label = "".join(ch for ch in str(draft.get("date_to") or "draft") if ch.isdigit() or ch == "-") or "draft"
    return StreamingResponse(
        buf,
        media_type=XLSX_MEDIA,
        headers={
            "Content-Disposition": f'attachment; filename="packing_{label}.xlsx"',
            "X-Count": str(len(df)),
        },
    )


@router.post("/packing/to-disk")
def api_packing_to_disk(payload: dict = Body(...), db: Session = Depends(get_db)):
    """Сохранить текущий черновик упаковочного листа в папку аналитики (диск/Google Drive)."""
    draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else payload
    if not isinstance(draft, dict) or not draft.get("items"):
        raise HTTPException(status_code=400, detail="Сначала сформируйте черновик упаковочного листа")
    from app.services import cabinets as cabinet_service

    info = cabinet_service.get_active() or cabinet_service.db_active_info(db)
    try:
        res = packing_service.export_draft_to_analytics(db, draft, info)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))
    return res

@router.get("/packing/{packing_id}")
def api_packing_get(packing_id: int, db: Session = Depends(get_db)):
    try:
        return packing_service.get_packing_list(db, packing_id)
    except packing_service.PackingError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/packing/{packing_id}/revert")
def api_packing_revert(packing_id: int, db: Session = Depends(get_db)):
    try:
        return packing_service.revert_packing_list(db, packing_id)
    except packing_service.PackingError as e:
        raise HTTPException(status_code=400, detail=str(e))
