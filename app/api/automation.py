# -*- coding: utf-8 -*-
"""Раздел «Автоматизация»: фолдеринг фото, размножение имён, кроп, лица, штрихкоды."""

import json

from fastapi import Form
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.api._common import *  # noqa: F401,F403
from app.services import barcodes as barcode_service
from app.services import body_retouch as body_service
from app.services import face_retouch as face_service
from app.services import img_crop_center as center_service
from app.services import img_cropper as crop_service
from app.services import img_cutout as cutout_service
from app.services import img_foldering as foldering_service
from app.services import marking as marking_service
from app.services import names_multiply as names_service
from app.services import photo_rename as rename_service

router = APIRouter()

#: Колонки-кандидаты для артикула и nmID в загружаемом файле.
ARTICLE_COLS = ["Артикул товара", "Артикул", "article", "vendorCode", "Артикул поставщика"]
NM_COLS = ["Article_WB", "nm_id", "nmID", "nm", "Артикул WB"]


def _pick_col(df, candidates):
    low = {str(c).strip().lower(): c for c in df.columns}
    for cand in candidates:
        if cand.strip().lower() in low:
            return low[cand.strip().lower()]
    return None


def _parse_file(name: str, data: bytes) -> tuple[list[str], dict]:
    low = (name or "").lower()
    if low.endswith((".xlsx", ".xlsm")):
        df = excel_io.read_excel_bytes(data)
    elif low.endswith(".csv"):
        df = pd.read_csv(BytesIO(data), sep=None, engine="python")
    else:
        df = pd.read_csv(BytesIO(data), sep="\t", header=None, names=["article"])
    df.columns = [str(c).strip() for c in df.columns]
    art_col = _pick_col(df, ARTICLE_COLS) or df.columns[0]
    nm_col = _pick_col(df, NM_COLS)
    if nm_col is None and len(df.columns) >= 2 and art_col == df.columns[0]:
        nm_col = df.columns[1]

    arts: list[str] = []
    nm: dict[str, str] = {}
    for _, row in df.iterrows():
        art = str(row[art_col]).strip() if pd.notna(row[art_col]) else ""
        if not art or art.lower() in ("nan", "none"):
            continue
        arts.append(art)
        if nm_col is not None and pd.notna(row[nm_col]) and str(row[nm_col]).strip():
            nm[art.upper()] = str(row[nm_col]).strip()
    return arts, nm


async def _load_inputs(text: str, upfile) -> tuple[list[str], dict]:
    arts: list[str] = []
    nm: dict[str, str] = {}

    text = (text or "").strip()
    if text:
        if "\t" in text:
            for line in text.splitlines():
                parts = line.split("\t")
                if not parts or not parts[0].strip():
                    continue
                art = parts[0].strip()
                arts.append(art)
                if len(parts) > 1 and parts[1].strip():
                    nm[art.upper()] = parts[1].strip()
        else:
            for tok in text.replace(",", " ").split():
                tok = tok.strip()
                if tok:
                    arts.append(tok)

    if upfile is not None:
        data = await upfile.read()
        if data:
            f_arts, f_nm = _parse_file(upfile.filename or "", data)
            arts.extend(f_arts)
            nm.update(f_nm)
    return arts, nm


def _parse_barcodes_file(name: str, data: bytes) -> list[str]:
    """Файл с баркодами: txt/tsv — построчно (код целиком), csv/xlsx — первый столбец."""
    low = (name or "").lower()
    if low.endswith((".xlsx", ".xlsm")):
        df = excel_io.read_excel_bytes(data)
    elif low.endswith((".csv", ".tsv")):
        # T-116: файл кодов фирмы — 3 строки на код, внутри есть «,» «;» «"».
        # Не разбираем как CSV: склеиваем группы через GS как при импорте в БД.
        return marking_service.split_code_lines(
            data.decode("utf-8-sig", errors="replace"))
    else:
        # txt: каждая строка — цельный код; пробелы и запятые внутри кода сохраняются.
        text = data.decode("utf-8-sig", errors="replace")
        return [ln.strip() for ln in text.splitlines() if ln.strip()]

    codes: list[str] = []
    for v in df.iloc[:, 0].tolist():
        s = "" if v is None else str(v).strip()
        if s and s.lower() not in ("nan", "none"):
            codes.append(s)
    return codes


async def _load_barcodes(text: str, upfile) -> list[str]:
    """Коды из textarea и/или файла. textarea: строго построчно — код может
    содержать пробелы, запятые и прочие разделители (GS1/Честный знак)."""
    codes: list[str] = []
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    # T-116: 3 строки на код склеиваются через GS; одиночные строки остаются
    # как есть (старое поведение textarea не ломается).
    codes.extend(marking_service.split_code_lines(text))

    if upfile is not None:
        data = await upfile.read()
        if data:
            codes.extend(_parse_barcodes_file(upfile.filename or "", data))
    return codes


def _db_nm_map(db) -> dict:
    rows = db.execute(select(models.NmArticle.article, models.NmArticle.nm_id)).all()
    return {str(a).strip().upper(): str(n) for a, n in rows if a and n}


def _zip_response(buf, filename: str):
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------------------------------------------ шаблон


@router.get("/automation/template")
def automation_template():
    """Excel-шаблон списка артикулов (Артикул + nm_id) с примерами строк."""
    df = pd.DataFrame({
        "Артикул": ["WLP-117116-13", "WLP-117116-14"],
        "nm_id": ["123456789", "123456790"],
    })
    buf = excel_io.df_to_excel_stream(df, sheet_name="Шаблон")
    return StreamingResponse(
        buf,
        media_type=XLSX_MEDIA,
        headers={
            "Content-Disposition": 'attachment; filename="template.xlsx"',
            "X-Count": str(len(df)),
        },
    )


# ------------------------------------------------------------------ фолдеринг


def _parse_photo_pairs(raw: str):
    """``photo_pairs`` из формы: JSON-массив пар ``[[N, M], …]``.

    Пустая строка — замен нет. Мусор в элементах отбрасывает
    ``img_foldering.normalize_pairs``; невалидный JSON — 400.
    """
    s = (raw or "").strip()
    if not s:
        return None
    try:
        data = json.loads(s)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="photo_pairs: ожидается JSON-массив пар вида [[1, 3], [2, 4]]",
        )
    if not isinstance(data, list):
        raise HTTPException(
            status_code=400,
            detail="photo_pairs: ожидается JSON-массив пар вида [[1, 3], [2, 4]]",
        )
    return data


@router.post("/automation/foldering/preview")
async def automation_foldering_preview(
    articles: str = Form(""),
    file: UploadFile = File(None),
    marketplace: str = Form("WB"),
    is_replace: str = Form("ONLY_NEW"),
    order: str = Form("ASCENDING"),
    change_order: Optional[int] = Form(None),
    photo_pairs: str = Form(""),
    db: Session = Depends(get_db),
):
    arts, nm_extra = await _load_inputs(articles, file)
    if not arts:
        raise HTTPException(status_code=400, detail="Не переданы артикулы")

    mp = (marketplace or "WB").strip().upper()
    nm_map = {} if mp == "OZON" else _db_nm_map(db)
    nm_map.update(nm_extra)

    _entries, report = foldering_service.plan(
        arts, nm_map, mp, is_replace, order,
        photo_pairs=_parse_photo_pairs(photo_pairs), change_order=change_order)
    return report


@router.post("/automation/foldering/build")
async def automation_foldering_build(
    articles: str = Form(""),
    file: UploadFile = File(None),
    marketplace: str = Form("WB"),
    is_replace: str = Form("ONLY_NEW"),
    order: str = Form("ASCENDING"),
    leading_nulls: bool = Form(False),
    change_order: Optional[int] = Form(None),
    photo_pairs: str = Form(""),
    db: Session = Depends(get_db),
):
    """Ставит сборку архива в фон. Возвращает {job_id} — опрашивать
    GET /automation/foldering/build/{job_id}, готовое качать с .../download.
    Синхронная сборка упиралась в таймаут браузера на медленном чтении фото."""
    arts, nm_extra = await _load_inputs(articles, file)
    if not arts:
        raise HTTPException(status_code=400, detail="Не переданы артикулы")

    mp = (marketplace or "WB").strip().upper()
    nm_map = {} if mp == "OZON" else _db_nm_map(db)
    nm_map.update(nm_extra)

    return foldering_service.start_build_job(
        arts, nm_map, mp, is_replace, order,
        leading_nulls=leading_nulls, change_order=change_order,
        photo_pairs=_parse_photo_pairs(photo_pairs))


@router.get("/automation/foldering/build/{job_id}")
def automation_foldering_build_state(job_id: int):
    st = foldering_service.job_state(job_id)
    if st is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    return st


@router.get("/automation/foldering/build/{job_id}/download")
def automation_foldering_build_download(job_id: int):
    st = foldering_service.job_state(job_id)
    if st is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    if st.get("status") != "done":
        raise HTTPException(status_code=409,
                            detail=st.get("error") or "Архив ещё не готов")
    path = foldering_service.zip_path(job_id)
    if path is None or not path.exists():
        raise HTTPException(status_code=410, detail="Файл архива недоступен")
    return FileResponse(path, media_type="application/zip",
                        filename=st["filename"])


# ------------------------------------------------------------------ размножение имён


@router.post("/automation/names/multiply")
async def automation_names_multiply(
    articles: str = Form(""),
    file: UploadFile = File(None),
    multiply: int = Form(1),
    start_from: int = Form(1),
    upper: bool = Form(True),
):
    arts, _nm = await _load_inputs(articles, file)
    if not arts:
        raise HTTPException(status_code=400, detail="Не переданы артикулы")
    if multiply < 1:
        raise HTTPException(status_code=400, detail="«Сколько» должно быть ≥ 1")
    items = names_service.names_multiply(arts, multiply, start_from, upper=upper)
    return {"items": items, "count": len(items)}


@router.post("/automation/names/download")
async def automation_names_download(
    articles: str = Form(""),
    file: UploadFile = File(None),
    multiply: int = Form(1),
    start_from: int = Form(1),
    upper: bool = Form(True),
):
    arts, _nm = await _load_inputs(articles, file)
    if not arts:
        raise HTTPException(status_code=400, detail="Не переданы артикулы")
    if multiply < 1:
        raise HTTPException(status_code=400, detail="«Сколько» должно быть ≥ 1")
    items = names_service.names_multiply(arts, multiply, start_from, upper=upper)
    text = names_service.to_text(items)
    return Response(
        content=text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="names.txt"'},
    )


# ------------------------------------------------- переименование фото по именам


async def _rename_names(
    articles: str, upfile, multiply: int, start_from: int, upper: bool,
) -> list[str]:
    """Имена для переименования — ровно те, что показывает генератор."""
    arts, _nm = await _load_inputs(articles, upfile)
    if not arts:
        raise HTTPException(status_code=400, detail="Не переданы артикулы")
    if multiply < 1:
        raise HTTPException(status_code=400, detail="«Сколько» должно быть ≥ 1")
    return names_service.names_multiply(arts, multiply, start_from, upper=upper)


@router.post("/automation/names/rename/preview")
async def automation_names_rename_preview(
    folder: str = Form(""),
    articles: str = Form(""),
    file: UploadFile = File(None),
    multiply: int = Form(1),
    start_from: int = Form(1),
    upper: bool = Form(True),
):
    """План «было → станет» без изменений на диске.

    Папка верхнего уровня, фото в естественной сортировке имён, имена из
    генератора 1:1, расширение — родное. Расхождение количества, конфликты и
    запрещённые имена дают ``can_apply: false`` и список сообщений.
    """
    names = await _rename_names(articles, file, multiply, start_from, upper)
    plan = await run_in_threadpool(rename_service.build_plan, folder, names)
    plan["messages"] = rename_service.plan_messages(plan)
    return plan


@router.post("/automation/names/rename/apply")
async def automation_names_rename_apply(
    folder: str = Form(""),
    articles: str = Form(""),
    file: UploadFile = File(None),
    multiply: int = Form(1),
    start_from: int = Form(1),
    upper: bool = Form(True),
):
    """Переименовать фото. План пересчитывается на сервере — проверки не обойти."""
    names = await _rename_names(articles, file, multiply, start_from, upper)
    result = await run_in_threadpool(rename_service.apply_plan, folder, names)
    return result


@router.post("/automation/names/rename/undo")
def automation_names_rename_undo(folder: str = Form("")):
    """Вернуть имена из последнего журнала этой папки."""
    return rename_service.undo(folder)


# ------------------------------------------------------------------ кроп


@router.post("/automation/crop/build")
async def automation_crop_build(
    files: List[UploadFile] = File(default=[]),
    type_clothes: str = Form("Одежда по пояс"),
    articles: str = Form(""),
    mode: str = Form("simple"),
    margin: int = Form(cutout_service.DEFAULT_MARGIN),
    margin_y: Optional[int] = Form(None),
    margin_top: Optional[int] = Form(None),
    margin_bottom: Optional[int] = Form(None),
    white_sens: Optional[int] = Form(None),
    white_sens_top: Optional[int] = Form(None),
    white_sens_bottom: Optional[int] = Form(None),
):
    """Кроп ZIP-ом. ``mode``: ``simple`` — обрезка по краям (как раньше),
    ``cutout`` — вырезание силуэта нейросетью u2net, ``center`` — силуэт
    заливкой от центра кадра (без нейросети).

    ``margin`` — белое поле по бокам, ``margin_top``/``margin_bottom`` — сверху
    и снизу, % высоты канвы. ``margin_y`` — прежнее общее вертикальное поле:
    работает как запасное значение, если верх или низ не заданы отдельно.

    ``white_sens*`` — чувствительность к белому в режиме ``center``, %: насколько
    серый пиксель всё ещё фон. По умолчанию 9 % (порог 232, как раньше);
    отдельные ``white_sens_top``/``white_sens_bottom`` задают порог для верха и
    низа кадра — например, серый пол внизу перестаёт считаться границей силуэта.
    """
    if mode not in ("simple", "cutout", "center"):
        raise HTTPException(status_code=400, detail=f"Неизвестный режим кропа: {mode}")

    items: list[tuple[str, bytes]] = []
    for upf in files or []:
        data = await upf.read()
        if data:
            items.append((upf.filename or "image.jpg", data))

    arts, _nm = await _load_inputs(articles, None)
    index = photos_service.get_index()
    for art in arts:
        ap = index.get(art, allow_prefix=True)
        if not ap:
            continue
        for _num, path in ap.items:
            try:
                items.append((path.name, path.read_bytes()))
            except OSError:
                continue

    if not items:
        raise HTTPException(status_code=400, detail="Нет изображений для обработки")
    # Сегментация — секунда на фото и грузит CPU: в тредпул, чтобы не держать
    # event loop и остальные запросы на пачке из 20+ кадров.
    if mode == "cutout":
        try:
            buf = await run_in_threadpool(
                cutout_service.cutout_images, items, type_clothes, margin,
                margin_y, margin_top, margin_bottom,
            )
        except cutout_service.CutoutError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
    elif mode == "center":
        buf = await run_in_threadpool(
            center_service.center_crop_images, items, type_clothes, margin,
            margin_y, margin_top, margin_bottom,
            white_sens=white_sens, white_sens_top=white_sens_top,
            white_sens_bottom=white_sens_bottom,
        )
    else:
        buf = await run_in_threadpool(crop_service.crop_images, items, type_clothes)
    return _zip_response(buf, "crop.zip")


# ------------------------------------------------------------------ обработка лиц


@router.get("/automation/face/options")
def automation_face_options():
    """Варианты обработки, эталоны и настройки по умолчанию для вкладки."""
    return face_service.options()


@router.post("/automation/face/start")
async def automation_face_start(
    source_dir: str = Form(""),
    variant: str = Form(face_service.DEFAULT_VARIANT),
    reference: str = Form(""),
    files: List[UploadFile] = File(default=[]),
):
    """Запускает обработку: папка с исходниками и/или загруженные фото."""
    uploads: list[tuple[str, bytes]] = []
    for upf in files or []:
        data = await upf.read()
        if data:
            uploads.append((upf.filename or "image.jpg", data))
    try:
        return face_service.start_job(
            source_dir=source_dir, variant=variant, reference=reference,
            uploads=uploads)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/automation/face/state/{job_id}")
def automation_face_state(job_id: int):
    st = face_service.job_state(job_id)
    if st is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    return st


@router.get("/automation/face/zip/{job_id}")
def automation_face_zip(job_id: int):
    st = face_service.job_state(job_id)
    if st is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    if st.get("status") != "done":
        raise HTTPException(status_code=409,
                            detail=st.get("error") or "Архив ещё не готов")
    path = face_service.zip_path(job_id)
    if path is None or not path.exists():
        raise HTTPException(status_code=410, detail="Файл архива недоступен")
    return FileResponse(path, media_type="application/zip",
                        filename=st["filename"])


@router.post("/automation/face/stop/{job_id}")
def automation_face_stop(job_id: int):
    if face_service.job_state(job_id) is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    return {"stopped": face_service.stop_job(job_id)}


@router.post("/automation/face/open/{job_id}")
def automation_face_open(job_id: int):
    """Открыть папку с результатом (режим «папка с исходниками»)."""
    if face_service.job_state(job_id) is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    if not face_service.open_folder(job_id):
        raise HTTPException(status_code=409, detail="Папка с результатом недоступна")
    return {"opened": True}


@router.post("/automation/face/etalons")
async def automation_face_etalon_add(
    file: UploadFile = File(...),
    name: str = Form(""),
):
    """Готовит свой эталон из загруженного фото (``etalon_prep.py``)."""
    data = await file.read()
    try:
        return face_service.create_etalon(file.filename or "", data, name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/automation/face/etalons/{etalon_id}")
def automation_face_etalon_delete(etalon_id: str):
    """Удаляет свой эталон (встроенные неудаляемы)."""
    try:
        face_service.delete_etalon(etalon_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"deleted": True}


# -------------------------------------------------------------- ретушь тела


@router.get("/automation/body/options")
def automation_body_options():
    """Варианты ретуши тела и настройки по умолчанию для вкладки."""
    return body_service.options()


@router.post("/automation/body/start")
async def automation_body_start(
    source_dir: str = Form(""),
    variant: str = Form(body_service.DEFAULT_VARIANT),
    match: int = Form(1),
    files: List[UploadFile] = File(default=[]),
):
    """Запускает ретушь: папка с исходниками и/или загруженные фото."""
    uploads: list[tuple[str, bytes]] = []
    for upf in files or []:
        data = await upf.read()
        if data:
            uploads.append((upf.filename or "image.jpg", data))
    try:
        return body_service.start_job(
            source_dir=source_dir, variant=variant, match=bool(match),
            uploads=uploads)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/automation/body/state/{job_id}")
def automation_body_state(job_id: int):
    st = body_service.job_state(job_id)
    if st is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    return st


@router.get("/automation/body/zip/{job_id}")
def automation_body_zip(job_id: int):
    st = body_service.job_state(job_id)
    if st is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    if st.get("status") != "done":
        raise HTTPException(status_code=409,
                            detail=st.get("error") or "Архив ещё не готов")
    path = body_service.zip_path(job_id)
    if path is None or not path.exists():
        raise HTTPException(status_code=410, detail="Файл архива недоступен")
    return FileResponse(path, media_type="application/zip",
                        filename=st["filename"])


@router.post("/automation/body/stop/{job_id}")
def automation_body_stop(job_id: int):
    if body_service.job_state(job_id) is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    return {"stopped": body_service.stop_job(job_id)}


@router.post("/automation/body/open/{job_id}")
def automation_body_open(job_id: int):
    """Открыть папку с результатом (режим «папка с исходниками»)."""
    if body_service.job_state(job_id) is None:
        raise HTTPException(status_code=404, detail="Задание не найдено")
    if not body_service.open_folder(job_id):
        raise HTTPException(status_code=409, detail="Папка с результатом недоступна")
    return {"opened": True}



# ------------------------------------------------------------------ штрихкоды


@router.post("/automation/barcodes/preview")
async def automation_barcodes_preview(
    codes: str = Form(""),
    kind: str = Form("code128"),
    note: str = Form(""),
    file: UploadFile = File(None),
):
    """Предпросмотр: первые MAX_PREVIEW кодов рендерятся в data-url PNG."""
    if kind not in barcode_service.KINDS:
        raise HTTPException(status_code=400, detail=f"Неизвестный тип штрихкода: {kind}")
    codes_list = await _load_barcodes(codes, file)
    if not codes_list:
        raise HTTPException(status_code=400, detail="Не переданы коды")

    rows = barcode_service.generate_batch(codes_list, kind, note.strip()[:120])
    items = [
        {
            "index": i,
            "code": r["code"],
            "ok": r["ok"],
            "error": r["error"],
            "kind": r["kind"],
            "data_url": barcode_service.to_data_url(r["png"]) if r["png"] else None,
        }
        for i, r in enumerate(rows, 1)
    ]
    return {
        "count": len(items),
        "ok_count": sum(1 for r in rows if r["ok"]),
        "truncated": len(items) > barcode_service.MAX_PREVIEW,
        "items": items,
    }


@router.post("/automation/barcodes/build")
async def automation_barcodes_build(
    codes: str = Form(""),
    kind: str = Form("code128"),
    note: str = Form(""),
    file: UploadFile = File(None),
):
    """ZIP с PNG-штрихкодами: bar_0001.png, bar_0002.png…"""
    if kind not in barcode_service.KINDS:
        raise HTTPException(status_code=400, detail=f"Неизвестный тип штрихкода: {kind}")
    codes_list = await _load_barcodes(codes, file)
    if not codes_list:
        raise HTTPException(status_code=400, detail="Не переданы коды")
    try:
        buf = barcode_service.build_zip(codes_list, kind, note.strip()[:120])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _zip_response(buf, f"barcodes_{kind}.zip")


@router.get("/automation/barcodes/catalog")
def automation_barcodes_catalog(
    articles: str = "",
    limit: int = 5000,
    db: Session = Depends(get_db),
):
    """Штрихкоды из каталога: product_sizes.barcode; у товара без размеров —
    fallback на products.barcode."""
    arts = [t.strip().upper() for t in (articles or "").replace(",", " ").split() if t.strip()]
    q = (
        select(
            models.Product.article,
            models.Product.barcode.label("product_barcode"),
            models.ProductSize.id.label("size_id"),
            models.ProductSize.size,
            models.ProductSize.barcode,
        )
        .outerjoin(models.ProductSize, models.ProductSize.article == models.Product.article)
        .order_by(models.Product.article, models.ProductSize.size)
    )
    if arts:
        q = q.where(models.Product.article.in_(arts))

    by_article: dict[str, dict] = {}
    for art, bc_product, size_id, size, bc_size in db.execute(q).all():
        info = by_article.setdefault(art, {"product": bc_product, "sizes": []})
        if size_id is not None:
            info["sizes"].append((size, bc_size))

    items: list[dict] = []
    truncated = False
    for art, info in by_article.items():
        rows = (
            [(size, bc) for size, bc in info["sizes"] if str(bc or "").strip()]
            if info["sizes"]
            else [("", info["product"])]
        )
        for size, bc in rows:
            barcode = str(bc or "").strip()
            if not barcode:
                continue
            if len(items) >= max(int(limit or 0), 1):
                truncated = True
                break
            items.append({"article": art, "size": size or "", "barcode": barcode})
    return {"items": items, "count": len(items), "truncated": truncated}
