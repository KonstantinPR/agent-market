# Карта API

<!-- Сгенерировано: python scripts/gen_api_map.py -- не редактировать руками. -->

Всего эндпоинтов `/api/*`: **208**, групп: **34**. Источник — реестр роутов FastAPI (`app.main:app`), поэтому список всегда совпадает с кодом.

Общий префикс и общие `Depends` заданы в `app/api/__init__.py`. Все ответы — JSON или файл (`StreamingResponse`/`FileResponse`); `response_model` сейчас почти не используется — схему смотреть в теле хендлера.

## Содержание

- [automation](#automation) — 28 шт.
- [batch](#batch) — 9 шт.
- [cabinet](#cabinet) — 8 шт.
- [cabinets](#cabinets) — 1 шт.
- [cards](#cards) — 1 шт.
- [custom-stock](#custom-stock) — 1 шт.
- [dashboard](#dashboard) — 2 шт.
- [export](#export) — 24 шт.
- [funnel](#funnel) — 1 шт.
- [import](#import) — 4 шт.
- [margin](#margin) — 4 шт.
- [ozon](#ozon) — 16 шт.
- [packing](#packing) — 7 шт.
- [prices](#prices) — 1 шт.
- [pricing](#pricing) — 10 шт.
- [pricing-ozon](#pricing-ozon) — 5 шт.
- [products](#products) — 6 шт.
- [progress](#progress) — 1 шт.
- [promo](#promo) — 6 шт.
- [pulls](#pulls) — 1 шт.
- [refresh](#refresh) — 5 шт.
- [refresh-all](#refresh-all) — 1 шт.
- [replenish](#replenish) — 2 шт.
- [sales](#sales) — 1 шт.
- [settings](#settings) — 5 шт.
- [spec-transfer](#spec-transfer) — 6 шт.
- [stocks](#stocks) — 1 шт.
- [storage-cost](#storage-cost) — 1 шт.
- [sync](#sync) — 1 шт.
- [system](#system) — 2 шт.
- [tickets](#tickets) — 12 шт.
- [warehouse](#warehouse) — 20 шт.
- [wb](#wb) — 11 шт.
- [yandex](#yandex) — 4 шт.

## automation

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/automation/barcodes/build` | `automation_barcodes_build` | ZIP с PNG-штрихкодами: bar_0001.png, bar_0002.png… |
| GET | `/api/automation/barcodes/catalog` | `automation_barcodes_catalog` | Штрихкоды из каталога: product_sizes.barcode; у товара без размеров — |
| POST | `/api/automation/barcodes/preview` | `automation_barcodes_preview` | Предпросмотр: первые MAX_PREVIEW кодов рендерятся в data-url PNG. |
| POST | `/api/automation/body/open/{job_id}` | `automation_body_open` | Открыть папку с результатом (режим «папка с исходниками»). |
| GET | `/api/automation/body/options` | `automation_body_options` | Варианты ретуши тела и настройки по умолчанию для вкладки. |
| POST | `/api/automation/body/start` | `automation_body_start` | Запускает ретушь: папка с исходниками и/или загруженные фото. |
| GET | `/api/automation/body/state/{job_id}` | `automation_body_state` |  |
| POST | `/api/automation/body/stop/{job_id}` | `automation_body_stop` |  |
| GET | `/api/automation/body/zip/{job_id}` | `automation_body_zip` |  |
| POST | `/api/automation/crop/build` | `automation_crop_build` | Кроп ZIP-ом. ``mode``: ``simple`` — обрезка по краям (как раньше), |
| POST | `/api/automation/face/etalons` | `automation_face_etalon_add` | Готовит свой эталон из загруженного фото (``etalon_prep.py``). |
| DELETE | `/api/automation/face/etalons/{etalon_id}` | `automation_face_etalon_delete` | Удаляет свой эталон (встроенные неудаляемы). |
| POST | `/api/automation/face/open/{job_id}` | `automation_face_open` | Открыть папку с результатом (режим «папка с исходниками»). |
| GET | `/api/automation/face/options` | `automation_face_options` | Варианты обработки, эталоны и настройки по умолчанию для вкладки. |
| POST | `/api/automation/face/start` | `automation_face_start` | Запускает обработку: папка с исходниками и/или загруженные фото. |
| GET | `/api/automation/face/state/{job_id}` | `automation_face_state` |  |
| POST | `/api/automation/face/stop/{job_id}` | `automation_face_stop` |  |
| GET | `/api/automation/face/zip/{job_id}` | `automation_face_zip` |  |
| POST | `/api/automation/foldering/build` | `automation_foldering_build` | Ставит сборку архива в фон. Возвращает {job_id} — опрашивать |
| GET | `/api/automation/foldering/build/{job_id}` | `automation_foldering_build_state` |  |
| GET | `/api/automation/foldering/build/{job_id}/download` | `automation_foldering_build_download` |  |
| POST | `/api/automation/foldering/preview` | `automation_foldering_preview` |  |
| POST | `/api/automation/names/download` | `automation_names_download` |  |
| POST | `/api/automation/names/multiply` | `automation_names_multiply` |  |
| POST | `/api/automation/names/rename/apply` | `automation_names_rename_apply` | Переименовать фото. План пересчитывается на сервере — проверки не обойти. |
| POST | `/api/automation/names/rename/preview` | `automation_names_rename_preview` | План «было → станет» без изменений на диске. |
| POST | `/api/automation/names/rename/undo` | `automation_names_rename_undo` | Вернуть имена из последнего журнала этой папки. |
| GET | `/api/automation/template` | `automation_template` | Excel-шаблон списка артикулов (Артикул + nm_id) с примерами строк. |

## batch

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/batch` | `api_batch_active` |  |
| GET | `/api/batch/actions` | `api_batch_actions` | Реестр массовых действий для меню (порядок, подписи, необратимость). |
| GET | `/api/batch/history` | `api_batch_history` | Последние прогоны «Массовых действий»: сводка для строки «Последняя загрузка». |
| POST | `/api/batch/preview` | `api_batch_preview` | Предпросмотр: сколько изменений уйдёт по каждой связке (без записи). |
| POST | `/api/batch/retry-failed` | `api_batch_retry_failed_last` | Dogruzka by latest batch run with failures. |
| POST | `/api/batch/run` | `api_batch_run` | Запускает массовый прогон. Коррекция цен требует confirmed=true. |
| GET | `/api/batch/{job_id}` | `api_batch_state` |  |
| GET | `/api/batch/{job_id}/minpromo/{cab_id}` | `api_batch_minpromo` | Скачать сгенерированный шаблон мин. цены автоакций по связке прогона. |
| POST | `/api/batch/{job_id}/retry-failed` | `api_batch_retry_failed` | Dogruzka: rerun only failed steps of this batch run. |

## cabinet

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/cabinet/current` | `api_cabinet_current` | Активная связка (по куке agent_cabinet). None — «как раньше» (public). |
| POST | `/api/cabinet/main` | `api_cabinet_main` | Главная связка для межсвязочного влияния цен. id=null — «без главной». |
| GET | `/api/cabinet/pricing-settings` | `api_pricing_settings_get` | Настройки автопилота цен активной связки (JSON) — {} если не заданы. |
| PUT | `/api/cabinet/pricing-settings` | `api_pricing_settings_put` | Сохраняет настройки автопилота цен за активной связкой. |
| POST | `/api/cabinet/pricing-settings/copy` | `api_pricing_settings_copy` | Копирует настройки автопилота текущей связки в другие связки. |
| POST | `/api/cabinet/select` | `api_cabinet_select` | Выбирает активную связку (кука agent_cabinet + last_cabinet_id). |
| GET | `/api/cabinet/{cabinet_id}/settings` | `api_cabinet_settings_get` | Ключи и параметры связки (значения замаскированы) — для формы в UI. |
| PUT | `/api/cabinet/{cabinet_id}/settings` | `api_cabinet_settings_put` | Сохраняет ключи связки: {creds:{key:value}, enabled?:bool}. |

## cabinets

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/cabinets` | `api_cabinets` | Список фирм со связками текущего пользователя (с признаком активной связки). |

## cards

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/cards` | `api_cards` | Сырые карточки маркетплейса (marketplace_cards): одна строка = размер/SKU. |

## custom-stock

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/custom-stock` | `api_custom_stock` |  |

## dashboard

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/dashboard` | `api_dashboard` | Обзор: KPI из детализаций + топы + дельты цены + склад + свежесть. |
| GET | `/api/dashboard/xyz` | `api_dashboard_xyz` | ABC/XYZ-анализ: стабильность спроса (X/Y/Z) + матрица ABC×XYZ. |

## export

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/export/dashboard` | `export_dashboard` | Дашборд одним Excel-файлом: KPI, топы, изменения цен, группы. |
| GET | `/api/export/margin/detail` | `export_margin_detail` |  |
| GET | `/api/export/margin/funnel` | `export_margin_funnel` |  |
| GET | `/api/export/margin/ozon-detail` | `export_margin_ozon_detail` |  |
| GET | `/api/export/ozon/accrual-rows` | `export_ozon_accrual_rows` |  |
| GET | `/api/export/ozon/buyout-rows` | `export_ozon_buyout_rows` | Экспорт сырых строк «Выкупов» Ozon в Excel. |
| GET | `/api/export/ozon/cashflow-rows` | `export_ozon_cashflow_rows` |  |
| GET | `/api/export/ozon/detail-rows` | `export_ozon_detail_rows` | Экспорт сырых строк «Детализации реализаций» Ozon в Excel. |
| GET | `/api/export/ozon/detail-summary` | `export_ozon_detail_summary` |  |
| GET | `/api/export/ozon/placement-rows` | `export_ozon_placement_rows` |  |
| GET | `/api/export/ozon/placement-summary` | `export_ozon_placement_summary` |  |
| GET | `/api/export/products` | `export_products` | Экспорт каталога «Наш склад → Товары» в Excel по видимым колонкам. |
| GET | `/api/export/replenish` | `export_replenish` | Excel-выгрузка «Потребности»: те же фильтры, что у таблицы. |
| GET | `/api/export/replenish/pdf` | `export_replenish_pdf` | Карточки потребности в PDF из строк таблицы (базовый режим). |
| POST | `/api/export/replenish/pdf` | `export_replenish_pdf_from_excel` | PDF из строк Excel-файла (дропзона в меню PDF). |
| GET | `/api/export/replenish/template` | `export_replenish_template` | Пустой Excel-шаблон «Потребности» для правок и дропзоны PDF ▾. |
| GET | `/api/export/sales` | `export_sales` |  |
| GET | `/api/export/wb/cards` | `export_wb_cards` | Экспорт карточек WB из БД (marketplace_cards) в Excel. |
| GET | `/api/export/wb/detail-rows` | `export_wb_detail_rows` | Экспорт сырых строк «Детализации продаж» WB (wb_detail_rows) в Excel. |
| GET | `/api/export/wb/detail-summary` | `export_wb_detail_summary` |  |
| GET | `/api/export/wb/funnel` | `export_wb_funnel` | Экспорт воронки продаж WB (funnel_metric) в Excel. |
| GET | `/api/export/wb/prices` | `export_wb_prices` | Экспорт текущих цен/скидок (price_snapshots) в Excel. |
| GET | `/api/export/wb/stock` | `export_wb_stock` | Экспорт остатков WB (последний срез stocks) в Excel. |
| GET | `/api/export/wb/storage` | `export_wb_storage` | Экспорт стоимости хранения WB (storage_costs) в Excel. |

## funnel

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/funnel` | `api_funnel` | Строки воронки продаж WB из funnel_metric. |

## import

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/import/cards` | `import_cards` | Загрузка карточек товара маркетплейса из Excel. |
| POST | `/api/import/custom-stock` | `import_custom_stock` |  |
| POST | `/api/import/net-cost` | `import_net_cost` | Обновляет себестоимость, ценность и поставщика товаров из файла каталога. |
| POST | `/api/import/products` | `import_products` |  |

## margin

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/margin/articles-import` | `api_margin_articles_import` | Excel со списком артикулов → токены для фильтра «Артикулы». |
| GET | `/api/margin/detail` | `api_margin_detail` | Прибыльность по Детализации Продаж WB напрямую из wb_detail_rows. |
| GET | `/api/margin/funnel` | `api_margin_funnel` | Прибыльность по Воронке Продаж WB (данные funnel_metric, оценка). |
| GET | `/api/margin/ozon-detail` | `api_margin_ozon_detail` | Прибыльность по Детализации Продаж Ozon напрямую из ozon_detail_rows. |

## ozon

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/ozon/accrual` | `ozon_accrual` | Начисления по товарам (аккруалы) Ozon за окно: /v1/finance/accrual/by-day. |
| GET | `/api/ozon/accrual-rows` | `api_ozon_accrual_rows` | Строки начислений Ozon (ozon_accruals) за окно + итоги по корзинам. |
| POST | `/api/ozon/buyout` | `ozon_buyout` |  |
| GET | `/api/ozon/buyout-rows` | `api_ozon_buyout_rows` | Сырые строки «Выкупов» Ozon (ozon_buyouts) с фильтром по артикулу. |
| POST | `/api/ozon/cards` | `ozon_cards` |  |
| POST | `/api/ozon/cashflow` | `ozon_cashflow` |  |
| GET | `/api/ozon/cashflow-rows` | `api_ozon_cashflow_rows` | Периоды «Движения средств» Ozon (ozon_cash_flows) за окно + итоги. |
| POST | `/api/ozon/detail` | `ozon_detail` |  |
| GET | `/api/ozon/detail-rows` | `api_ozon_detail_rows` | Сырые строки «Детализации реализаций» Ozon (ozon_detail_rows) с фильтрами. |
| GET | `/api/ozon/detail-summary` | `api_ozon_detail_summary` | Свод «Детализации реализаций» Ozon по артикулам (+ выкупы). |
| POST | `/api/ozon/placement` | `ozon_placement` |  |
| GET | `/api/ozon/placement-rows` | `api_ozon_placement_rows` | Сырые строки «Размещения (хранения)» Ozon (ozon_placements) с фильтрами. |
| GET | `/api/ozon/placement-summary` | `api_ozon_placement_summary` | Свод «Размещения (хранения)» Ozon по артикулам: дни, кол-во, объём, сумма. |
| POST | `/api/ozon/prices` | `ozon_prices` |  |
| POST | `/api/ozon/realization` | `ozon_realization` | Реализация за месяцы, покрывающие окно из шапки (или точный месяц). |
| POST | `/api/ozon/stock` | `ozon_stock` |  |

## packing

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/packing/commit` | `api_packing_commit` |  |
| GET | `/api/packing/draft` | `api_packing_draft` |  |
| POST | `/api/packing/export` | `api_packing_export` | Скачать текущий черновик в Excel без списания остатков. |
| GET | `/api/packing/history` | `api_packing_history` |  |
| POST | `/api/packing/to-disk` | `api_packing_to_disk` | Сохранить текущий черновик упаковочного листа в папку аналитики (диск/Google Drive). |
| GET | `/api/packing/{packing_id}` | `api_packing_get` |  |
| POST | `/api/packing/{packing_id}/revert` | `api_packing_revert` |  |

## prices

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/prices` | `api_prices` | Срез текущих цен/скидок из price_snapshots (последняя загрузка). |

## pricing

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/pricing/apply` | `pricing_apply` | Применяет скидки через WB API upload/task и пишет журнал price_changes. |
| GET | `/api/pricing/apply-history` | `pricing_apply_history` | T-101: снимки последних применений автопилота (история изменений). |
| POST | `/api/pricing/apply-min` | `pricing_apply_min` | Минимальные (break-even) цены в WB: где цена ниже пола, ставим пол/скидку 0%. |
| GET | `/api/pricing/defaults` | `pricing_defaults` |  |
| POST | `/api/pricing/export` | `pricing_export` | Рекомендации автопилота в Excel. Изменения в WB API НЕ вносятся. |
| GET | `/api/pricing/history` | `pricing_history` | Журнал решений автопилота (последние события). |
| GET | `/api/pricing/last-apply` | `pricing_last_apply` | Последнее применение автопилота по активной связке (плашка + зелёная строка). |
| POST | `/api/pricing/minpromo-export` | `pricing_minpromo_export` | Файл «Минимальные цены и блокировки для автоакций» WB (.xlsx). |
| GET | `/api/pricing/minpromo-status` | `pricing_minpromo_status` | Дата последней выгрузки шаблона автоакций и остаток 30-дневного срока. |
| POST | `/api/pricing/recommendations` | `pricing_recommendations` | Read-only расчёт рекомендаций по правилам R1-R10. body = настройки (перекрытие дефолтов). |

## pricing-ozon

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/pricing-ozon/apply` | `pricing_ozon_apply` | Применяет цены Ozon через /v1/product/import/prices и пишет журнал. |
| POST | `/api/pricing-ozon/apply-min` | `pricing_ozon_apply_min` | Минимальные (break-even) цены Ozon: где витрина ниже пола — поднимаем до пола. |
| GET | `/api/pricing-ozon/defaults` | `pricing_ozon_defaults` |  |
| POST | `/api/pricing-ozon/export` | `pricing_ozon_export` | Рекомендации автопилота Ozon в Excel. Изменения в Ozon API НЕ вносятся. |
| POST | `/api/pricing-ozon/recommendations` | `pricing_ozon_recommendations` | Read-only расчёт рекомендаций автопилота Ozon (по базовым артикулам). |

## products

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/products` | `api_products` | Каталог «Наш склад → Товары». |
| POST | `/api/products/preview` | `products_preview` | Пересчёт рекомендуемой (mode=recommended) или минимальной (mode=min) цены |
| GET | `/api/products/price-settings` | `products_price_settings` |  |
| POST | `/api/products/prices/apply` | `products_prices_apply` | Применяет рекомендуемые (mode=recommended) или минимальные (mode=min) цены |
| POST | `/api/products/refresh` | `products_refresh` | Обновляет общий каталог из карточек WB+Ozon (pull_catalog). |
| POST | `/api/products/replenishable` | `product_replenishable` | Переключает флаг «докупаемый» у товара (влияет на автопилот цен WB). |

## progress

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/progress` | `api_progress` | Прогресс текущей выкачки для зелёной строки состояния. |

## promo

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| DELETE | `/api/promo/limits` | `promo_limits_clear` | Удаляет все загруженные пороги акций. |
| GET | `/api/promo/limits` | `promo_limits_list` | Сводка загруженных порогов акций: акции, товары, даты, файл. |
| POST | `/api/promo/limits/import` | `promo_limits_import` | Импорт порогов участия «до N ₽» из Excel личного кабинета WB (T-76/R20). |
| DELETE | `/api/promo/limits/{promo_id}` | `promo_limits_clear_promo` | Удаляет пороги одной акции. |
| GET | `/api/promo/list` | `promo_list` | Сохранённые акции WB: актуальные и ближайшие (±90 дней), свежие сверху. |
| POST | `/api/promo/refresh` | `promo_refresh` | Обновление акций WB (wb_promotions) и их номенклатуры (planDiscount). |

## pulls

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/pulls` | `api_pulls` | Лог последних успешных загрузок из API маркетплейсов. |

## refresh

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/refresh` | `api_refresh_list` |  |
| POST | `/api/refresh` | `api_refresh` | Запускает фоновое обновление маркетплейса (wb\|ozon). Ошибки изолированы по видам. |
| GET | `/api/refresh/history` | `api_refresh_history` |  |
| POST | `/api/refresh/retry-failed` | `api_refresh_retry_failed` | «Дозагрузить недокачанное»: повторяет только упавшие виды выгрузки. |
| GET | `/api/refresh/{job_id}` | `api_refresh_state` |  |

## refresh-all

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/refresh-all` | `api_refresh_all` | «Обновить всё»: по очереди запускает обновление всех связок по их |

## replenish

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/replenish` | `api_replenish` | Потребность в товаре: спрос (детализации) + остатки (наш склад и МП). |
| POST | `/api/replenish/import-excel` | `replenish_import_excel` | Разбор Excel-файла с правками для PDF (дропзона в меню PDF). |

## sales

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/sales` | `api_sales` |  |

## settings

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/settings/storage` | `api_storage_settings_get` | Корни хранилищ, папки фирм и список ссылок проекта. |
| PUT | `/api/settings/storage` | `api_storage_settings_put` | Сохранить корни хранилищ и ссылки проекта. |
| PUT | `/api/settings/storage/company/{company_id}` | `api_storage_company_dir` | Подпапка аналитики фирмы внутри корня (companies.analytics_dir). |
| POST | `/api/settings/storage/products-sync` | `api_storage_products_sync` | T-82: обновить каталог (себестоимость/ценность) из products.xlsx. |
| DELETE | `/api/settings/storage/{key}` | `api_storage_settings_reset` | Сбросить настройку к дефолту: photos_root, analytics_root, products_file, reports_folder или links. |

## spec-transfer

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/spec-transfer/build` | `api_spec_transfer_build` | Заполнить шаблон и сохранить результат рядом с ним. |
| GET | `/api/spec-transfer/download` | `api_spec_transfer_download` | Скачать заполненный шаблон или отчёт. |
| GET | `/api/spec-transfer/folders` | `api_spec_transfer_folders` | Подпапки и xlsx-файлы — для выбора папки в интерфейсе. |
| POST | `/api/spec-transfer/preview` | `api_spec_transfer_preview` | Показать, что будет записано, ничего не записывая. |
| GET | `/api/spec-transfer/profiles` | `api_spec_transfer_profiles` | Доступные алгоритмы переноса (v1 — «Джинсы»). |
| POST | `/api/spec-transfer/scan` | `api_spec_transfer_scan` | Найти шаблон и спецификацию в папке, проверить совместимость. |

## stocks

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/stocks` | `api_stocks` |  |

## storage-cost

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/storage-cost` | `api_storage_cost` | Срез стоимости хранения WB из storage_costs (последняя загрузка). |

## sync

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/sync/{code}` | `api_sync` |  |

## system

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/system/reveal` | `api_system_reveal` | Открыть локальную папку в проводнике (только внутри хранилищ). |
| GET | `/api/system/size` | `api_system_size` | Размер файлов проекта (без venv/.git/кэшей/логов) и базы PostgreSQL. |

## tickets

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/tickets` | `api_tickets` | Очередь тикетов из TICKETS.md. |
| POST | `/api/tickets` | `api_tickets_create` | Создаёт тикет в «Открытые». |
| POST | `/api/tickets/draft` | `api_tickets_draft` | Сохраняет свободный текст из окна «Заметка» как черновик и выдаёт метку. |
| POST | `/api/tickets/{tid}/block` | `api_ticket_block` |  |
| POST | `/api/tickets/{tid}/close` | `api_ticket_close` |  |
| POST | `/api/tickets/{tid}/decline` | `api_ticket_decline` |  |
| POST | `/api/tickets/{tid}/discard` | `api_ticket_discard` | Отклоняет черновик: номер не переиспользуется. |
| POST | `/api/tickets/{tid}/draft` | `api_ticket_draft_update` | Обновляет текст черновика (кнопка «Редактировать» в «Мысли»). |
| POST | `/api/tickets/{tid}/promote` | `api_ticket_promote` | Превращает черновик в тикет (агент может уточнить заголовок/тело). |
| POST | `/api/tickets/{tid}/reopen` | `api_ticket_reopen` |  |
| POST | `/api/tickets/{tid}/start` | `api_ticket_start` |  |
| POST | `/api/tickets/{tid}/unblock` | `api_ticket_unblock` |  |

## warehouse

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| GET | `/api/warehouse/counterparties` | `api_cp_list` |  |
| POST | `/api/warehouse/counterparties` | `api_cp_save` |  |
| DELETE | `/api/warehouse/counterparties/{cp_id}` | `api_cp_delete` |  |
| GET | `/api/warehouse/docs` | `api_docs_list` |  |
| POST | `/api/warehouse/docs` | `api_doc_create` |  |
| DELETE | `/api/warehouse/docs/{doc_id}` | `api_doc_delete` |  |
| GET | `/api/warehouse/docs/{doc_id}/items` | `api_doc_items` |  |
| GET | `/api/warehouse/export/{kind}` | `api_wh_export` |  |
| POST | `/api/warehouse/fromdisk` | `api_wh_fromdisk` | Импорт всех .xlsx из папки «Наш склад/Приход или Отгрузка» на Диске. |
| POST | `/api/warehouse/import/counterparties` | `import_cp` |  |
| POST | `/api/warehouse/import/docs` | `import_docs` |  |
| POST | `/api/warehouse/paths/import` | `api_wh_paths_import` | Импортировать одну папку отправки. |
| POST | `/api/warehouse/paths/scan` | `api_wh_paths_scan` | Проверить папки в корне связки (без чтения Excel) и вернуть статусы. |
| GET | `/api/warehouse/paths/settings` | `api_wh_paths_settings` | Настройки импорта из папок + список дефолтных путей для селектора. |
| PUT | `/api/warehouse/paths/settings` | `api_wh_paths_settings_put` | Сохранить настройки импорта для связки. |
| GET | `/api/warehouse/shipment-cabinets` | `api_shipment_cabinets` | Связки, у которых есть отправки, + количество — для чекбокс-селектора. |
| GET | `/api/warehouse/shipment-items` | `api_shipment_items` | Товарный разрез отправок. |
| GET | `/api/warehouse/stock` | `api_stock` |  |
| POST | `/api/warehouse/todisk` | `api_wh_todisk` | Сформировать Excel и загрузить на Яндекс.Диск в папку <отчёты>/Наш склад. |
| GET | `/api/warehouse/turnover` | `api_turnover` |  |

## wb

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| POST | `/api/wb/cards` | `wb_cards` |  |
| POST | `/api/wb/detail` | `wb_detail` |  |
| GET | `/api/wb/detail-gaps` | `api_wb_detail_gaps` | Пропущенные (недогруженные) отчёты WB о продажах. |
| GET | `/api/wb/detail-rows` | `api_wb_detail_rows` | Сырые строки «Детализации продаж» WB (wb_detail_rows) с фильтрами и пагинацией. |
| GET | `/api/wb/detail-summary` | `api_wb_detail_summary` | Свод «Детализации продаж» WB по артикулам (сырые деньги операций, без маржи). |
| POST | `/api/wb/detail-upload` | `wb_detail_upload` | Ручная загрузка детализации продаж WB из Excel/zip (без finance-api, без лимита). |
| POST | `/api/wb/funnel` | `wb_funnel` |  |
| POST | `/api/wb/prices` | `wb_prices` |  |
| POST | `/api/wb/sales` | `wb_sales` |  |
| POST | `/api/wb/stock` | `wb_stock` |  |
| POST | `/api/wb/storage` | `wb_storage` |  |

## yandex

| Метод | Путь | Функция | Описание |
|---|---|---|---|
| DELETE | `/api/yandex/delete` | `yandex_delete` |  |
| GET | `/api/yandex/download` | `yandex_download` |  |
| GET | `/api/yandex/list` | `yandex_list` |  |
| POST | `/api/yandex/upload` | `yandex_upload` |  |
