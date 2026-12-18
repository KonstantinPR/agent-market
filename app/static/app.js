"use strict";

const $ = (s) => document.querySelector(s);
const MP_LABELS = { wb: "Wildberries", ozon: "Ozon", yandex: "Яндекс.Маркет" };
const MP_SHORT = { wb: "WB", ozon: "Ozon", yandex: "Яндекс.Маркет" };
const MP_COLORS = { wb: "#6f4bff", ozon: "#3b6cff", yandex: "#b59a3e" };
let currentTab = "dashboard";
const charts = {};

// ── Сравнение продаж между кабинетами (связками) ───────────────────────────
// Глобально включается галкой «Сравнение продаж между кабинетами» в списке
// связок; участие конкретной связки — её чекбокс data-compare. Страница
// собирает links= только из связок своего маркетплейса (WB — wb-связки,
// OZON — ozon; «Обзор» без выбранного МП — все отмеченные).
const CAB_COMPARE_KEY = "cab-compare";
const CAB_COMPARE_LINKS_KEY = "cab-compare-links";

function cabCompareOn() {
  return localStorage.getItem(CAB_COMPARE_KEY) === "1";
}

function cabCompareLinks() {
  try {
    return String(localStorage.getItem(CAB_COMPARE_LINKS_KEY) || "")
      .split(",").map((x) => parseInt(x, 10))
      .filter((x) => Number.isFinite(x) && x > 0);
  } catch (e) { return []; }
}

function cabToggleCompareLink(id, on) {
  const set = cabCompareLinks();
  let next = on
    ? (set.includes(id) ? set : set.concat([id]))
    : set.filter((x) => x !== id);
  localStorage.setItem(CAB_COMPARE_LINKS_KEY, next.join(","));
}

// Чистим выбор от id удалённых/отключённых связок, чтобы мусор не копился
// и «отмечено N» не расходилось с реальными связками.
function cabPruneCompareLinks() {
  const valid = new Set();
  for (const comp of (cabState.companies || [])) {
    for (const lk of (comp.links || [])) valid.add(lk.id);
  }
  const next = cabCompareLinks().filter((id) => valid.has(id));
  localStorage.setItem(CAB_COMPARE_LINKS_KEY, next.join(","));
}

// «Скрывать кабинеты без ключей» — настройка списка связок в дровере.
function cabHideNoKeys() {
  return localStorage.getItem("cab-hide-nokeys") === "1";
}

function _cabLinksFiltered(mp, force) {
  if (!force && !cabCompareOn()) return undefined;
  const ids = [];
  for (const comp of (cabState.companies || [])) {
    for (const lk of (comp.links || [])) {
      if (!mp || lk.marketplace === mp) ids.push(lk.id);
    }
  }
  if (ids.length < 2) return undefined;
  const chosen = cabCompareLinks();
  let picked = chosen.length ? ids.filter((id) => chosen.includes(id)) : ids.slice();
  if (picked.length < 2) {
    if (!force) return undefined;
    picked = ids.slice();
  }
  return picked.join(",");
}

function cabLinksAll(force) { return _cabLinksFiltered(null, force); }
function cabLinksFor(mp, force) { return _cabLinksFiltered(mp, force); }

const UI_VERSION = "255";
if (document.title) document.title = "Agent Market \u00B7 UI v" + UI_VERSION;

function fmt(n) {
  return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(n || 0);
}
function fmtMoney(n) {
  return fmt(Math.round(n || 0)) + " \u20BD";
}
function fmtMoney2(n) {
  return new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n || 0) + " \u20BD";
}
function fmtMoney4(n) {
  return new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 4, maximumFractionDigits: 4 }).format(n || 0) + " \u20BD";
}
function fmtVol(n) {
  return new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 3 }).format(n || 0);
}
function fmtFloat(n, d) {
  return new Intl.NumberFormat("ru-RU", { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 }).format(n || 0);
}
function fmtPct(n) {
  return (n == null || n === "" || isNaN(Number(n))) ? "—" : Number(n).toFixed(1) + "%";
}
function cls(n) { return Number(n) < 0 ? "neg" : "pos"; }

// Пользователь выделяет текст мышью (например, название колонки, чтобы скопировать).
// Клики по таблице/сворачиваемым заголовкам должны в этом случае молчать: иначе
// протяжка мышью заканчивается click'ом и сбрасывает выделение (сортировка,
// сворачивание секции, раскрытие ячейки ABC×XYZ).
function textSelected() {
  try {
    const sel = window.getSelection && window.getSelection();
    return !!(sel && !sel.isCollapsed && String(sel).trim());
  } catch (e) {
    return false;
  }
}

let busyDepth = 0;
function busyRun(fn) {
  const spin = document.getElementById("busySpinner");
  if (spin) spin.classList.remove("hidden");
  document.body.classList.add("busy");
  busyDepth++;
  // fn() вызываем уже внутри цепочки промисов. Иначе синхронный throw
  // вылетел бы до .finally(), и спиннер остался бы гореть навсегда.
  return Promise.resolve().then(fn)
    .catch((err) => { console.error("busyRun:", err); throw err; })
    .finally(() => {
      busyDepth--;
      if (busyDepth <= 0) {
        busyDepth = 0;
        if (spin) spin.classList.add("hidden");
        document.body.classList.remove("busy");
      }
    });
}

// -------------------------------------------------- прогресс длительных операций
// Синхронный fetch не присылает промежуточных данных, но бэкенд умеет отдавать
// этапы/проценты выкачки (app/services/progress.py): пока висит запрос, тикер
// раз в секунду опрашивает /api/progress?op=<X-Progress-Id> и пишет в строку
// состояния; без прогресса показывает прошедшее время. Последняя полученная
// строка остаётся (дополняется секундами) — нет мерцания при паузах между
// страницами. stop() ставит флаг: отложенные ответы не перезапишут финальный
// статус, который будет написан после остановки тикера.
function startProgress(msg, label) {
  const op = "op" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  const t0 = Date.now();
  let stopped = false;
  let lastText = "";
  if (msg) msg.textContent = label + "… (0 с)";
  const timer = setInterval(async () => {
    if (stopped || !msg) return;
    const sec = Math.round((Date.now() - t0) / 1000) + " с";
    let text = lastText ? lastText + " · " + sec : label + "… (" + sec + ")";
    try {
      const r = await fetch("/api/progress?op=" + encodeURIComponent(op));
      if (r.ok) {
        const j = await r.json();
        if (j && j.text) {
          lastText = j.text;
          text = lastText + " · " + sec;
        }
      }
    } catch (err) { /* нет сети/роута — остаёмся на прошедшем времени */ }
    if (stopped || !msg) return;
    msg.textContent = text;
  }, 1000);
  return { op, stop() { stopped = true; clearInterval(timer); } };
}

function writeDbStorage(api, kind) {
  const v = localStorage.getItem("write_db_" + api + "_" + kind);
  return v == null ? true : v === "1";
}
function setWriteDbStorage(api, kind, on) {
  localStorage.setItem("write_db_" + api + "_" + kind, on ? "1" : "0");
}
function initWriteDb() {
  document.querySelectorAll(".write-db").forEach((cb) => {
    cb.checked = writeDbStorage(cb.dataset.api, cb.dataset.kind);
    cb.addEventListener("change", () =>
      setWriteDbStorage(cb.dataset.api, cb.dataset.kind, cb.checked));
  });
}

// --------------------------------------------------- реестр localStorage
// Что приложение хранит в браузере пользователя. Единый список для людей и
// агентов: тест tests/unit/test_local_storage_manifest.py сверяет его с
// фактическими вызовами localStorage и storageKey в этом файле. Новый ключ —
// добавить с описанием (иначе тест упадёт), старый — не удалать, пока не
// вырезан код.
// Значение: точный ключ либо префикс с «*» (ключи вида base + суффикс).
const LS_KEYS = {
  "marginDetailArticles": "Список «Артикулы» на «Детализация Продаж WB» (JSON)",
  "marginOzonDetailArticles": "Список «Артикулы» на «Анализ Продаж OZON» (JSON)",
  "marginFunnelArticles": "Список «Артикулы» на «Воронка Продаж WB» (JSON)",
  "wbDetailArticles": "Список «Артикулы» на «Детализация продаж WB» (JSON)",
  "ozDetailArticles": "Список «Артикулы» на «Детализация реализаций Ozon» (JSON)",
  "pricingArticles": "Список «Артикулы» в «Цены» (JSON)",
  "replenishArticles": "Список «Артикулы» в «Потребность в товаре» (JSON)",
  "packingArticles": "Список «Артикулы» в «Упаковочном листе» (JSON)",
  "productArticles": "Список «Артикулы» в «Товарах» (JSON)",
  "wbCardsArticles": "Список «Артикулы» в карточках WB (JSON)",
  "ozCardsArticles": "Список «Артикулы» в карточках Ozon (JSON)",
  "wbStockArticles": "Список «Артикулы» в остатках WB (JSON)",
  "ozStockArticles": "Список «Артикулы» в остатках Ozon (JSON)",
  "wbFunnelArticles": "Список «Артикулы» в воронке WB API (JSON)",
  "wbSalesArticles": "Список «Артикулы» в продажах WB API (JSON)",
  "ozRealArticles": "Список «Артикулы» в реализации Ozon (JSON)",
  "wbPricesArticles": "Список «Артикулы» в ценах WB (JSON)",
  "ozPricesArticles": "Список «Артикулы» в ценах Ozon (JSON)",
  "wbStorageArticles": "Список «Артикулы» в хранении WB (JSON)",
  "ozPlacementArticles": "Список «Артикулы» в размещении Ozon (JSON)",
  "ozAccrualArticles": "Список «Артикулы» в начислениях Ozon (JSON)",
  "salesArticles": "Список «Артикулы» в разделе «Продажи» (JSON)",
  "daterange-preset:*": "Пресет периода для пары дат: daterange-preset:<id элемента>",
  "dash-group-by": "Обзор: группировка строк таблицы (prefix/article)",
  "dash-table": "Обзор: вид таблицы (profit/revenue/…)",
  "write_db_*": "«в БД» у кнопок скачивания: write_db_<api>_<kind>",
  "ozBySize:*": "режим «в разрезе размеров» Ozon-вкладок: ozBySize:<tab>",
  "dash-collapsed": "свёрнутые секции дашборда",
  "dash-order": "порядок секций дашборда",
  "replenishPdf": "параметры PDF вкладки «Потребность в товаре»",
  "cmpPeriodState": "режим и даты селектора «Сравнить ▾» детализаций (JSON по вкладкам)",
  "products_price_settings": "настройки цен в прайсе товаров",
  "pricing_settings": "настройки автопилота цен (JSON)",
  "pricing_hide_skip": "скрыть «держать»/«пропустить» в автопилоте",
  "pricing-wb-excluded-articles": "WB: артикулы, исключённые чекбоксом из «Применить» (JSON)",
  "pricing-wb-delta-shifts": "WB: ручные сдвиги дельты скидки по артикулам (JSON)",
  "pricing-like-filter": "Автопилот цен: сохранённый текст поиска по артикулу",
  "pricing_settings_visible": "меню «Настройки» автопилота развёрнуто",
  "pricing_open_groups": "раскрытые группы настроек автопилота (JSON)",
  "pricing-mp": "маркетплейс вкладки «Автопилот цен»: wb (по умолчанию) или oz",
  "cab-auto-refresh": "автообновление связок при старте приложения",
  "cab-compare": "сравнение продаж между кабинетами включено",
  "cab-compare-links": "связки, выбранные для сравнения продаж (id через запятую)",
  "cab-hide-nokeys": "скрывать в списке связки без ключей",
  "cab-sync-pricing": "настройки автопилота цен хранятся на каждый кабинет (синхронизация включена)",
  "whShipView": "«Отправки»: режим просмотра (docs — документы, items — товары списком, summary — сводно)",
  "whShipCabinets": "«Отправки»: выбранные связки — \"\" (текущая), \"all\" (все) или id через запятую",
  "whShipCollapse": "«Отправки»: сводка свёрнута по артикулам (1) или в разрезе артикул+размер (0)",
  "agent-fold-num": "«Фото для маркетплейса»: как менять номера фото (JSON: mode/swapN/pairs)",
  "agent-spec-tr-folder": "«Перенос спецификации»: последняя папка внутри корня спецификаций",
  "renamePhotosFolder": "«Размножить имена»: последняя папка с фото для переименования",
};
// «Вид таблицы»: storageKey каждой вкладки из registerColView (плюс "_<mode>"
// у режимных, например wbDetailCols_rows) — видимость, порядок, закрепление
// колонок. Ручное дублировение управляемое: тест сверяет список с registerColView.
const LS_COLVIEW_KEYS = [
  "dashLossCols", "dashPrefixCols", "dashPriceCols", "dashProfitCols",
  "marginDetailCols", "marginFunnelCols", "marginOzonDetailCols",
  "ozAccrualCols", "ozCardsCols", "ozCashflowCols", "ozDetailCols",
  "ozPlacementCols", "ozPricesCols", "ozRealCols", "ozStockCols",
  "pricingCols", "productsCols", "replenishCols", "whPackingCols", "whReceiptCols", "whShipmentCols",
  "wbCardsCols", "wbDetailCols", "wbFunnelCols", "wbPricesCols",
  "wbSalesCols", "wbStockCols", "wbStorageCols",
];

// «в разрезе размеров» OZON: по умолчанию отчёты сворачивают размеры в строку
// товара (базовый артикул). Переключатель стоит в тулбаре каждого раздела, где
// есть свод, и у каждого раздела своё состояние: маржа может быть по размерам,
// а размещение — по товарам. Сырые строки («Строками») всегда по карточкам,
// поэтому в этом режиме переключатель приглушается.
const OZ_BY_SIZE = {
  "margin-ozon-detail": "marginOzBySize",
  "oz-detail": "ozDetailBySize",
  "oz-placement": "ozPlacementBySize",
};
const ozBySizeKey = (tab) => "ozBySize:" + tab;
function ozBySize(tab) {
  return localStorage.getItem(ozBySizeKey(tab)) === "1";
}
function setOzBySize(tab, on) {
  localStorage.setItem(ozBySizeKey(tab), on ? "1" : "0");
}
// Добавляет by_size=1 к строке запроса, если у раздела включён режим по размерам.
function ozBySizeParam(tab, p) {
  return ozBySize(tab) ? (p ? p + "&by_size=1" : "?by_size=1") : p;
}
// Переключатель не действует в режиме «Строками» — гасим его вместе с label.
const OZ_BY_SIZE_RAW = {
  "oz-detail": "ozDetailRaw",
  "oz-placement": "ozPlacementRaw",
};
function syncOzBySizeDisabled() {
  document.querySelectorAll("[data-oz-size-for]").forEach((label) => {
    const tab = label.dataset.ozSizeFor;
    const el = document.getElementById(OZ_BY_SIZE[tab]);
    if (!el) return;
    const rawEl = document.getElementById(OZ_BY_SIZE_RAW[tab] || "");
    const off = !!(rawEl && rawEl.checked);
    el.disabled = off;
    label.classList.toggle("off", off);
  });
}
function initOzBySize() {
  Object.keys(OZ_BY_SIZE).forEach((tab) => {
    const el = document.getElementById(OZ_BY_SIZE[tab]);
    if (!el) return;
    el.checked = ozBySize(tab);
    el.addEventListener("change", () => {
      setOzBySize(tab, el.checked);
      if (currentTab === tab) loadTab(tab);
    });
  });
  syncOzBySizeDisabled();
}

function filters() {
  return {
    marketplace: $("#fMarketplace").value,
    date_from: $("#fFrom").value,
    date_to: $("#fTo").value,
  };
}

// Расширенный поиск: «*» — любая последовательность символов (в т.ч. пустая),
// всё остальное — буквально, регистр не важен. «abc*12*xyz» ищет именно в этом
// порядке. «^» в начале привязывает к началу строки, «$» в конце — к концу;
// внутри строки это обычные символы. Семантика совпадает с серверной
// (app/services/common.py).
const _LIKE_RE_CACHE = new Map();
function likeAnchors(query) {
  let body = String(query || "").trim();
  const start = body.startsWith("^");
  if (start) body = body.slice(1);
  const end = body.endsWith("$");
  if (end) body = body.slice(0, -1);
  return { body, start, end };
}
function likeRe(query) {
  const q = String(query || "").trim().toLowerCase();
  if (_LIKE_RE_CACHE.has(q)) return _LIKE_RE_CACHE.get(q);
  const { body, start, end } = likeAnchors(q);
  // экранируем всё (включая «*»), затем возвращаем «*» к любой последовательности
  const src = body
    .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    .replace(/\\\*/g, ".*");
  const re = new RegExp((start ? "^" : "") + src + (end ? "$" : ""));
  if (_LIKE_RE_CACHE.size > 200) _LIKE_RE_CACHE.clear();
  _LIKE_RE_CACHE.set(q, re);
  return re;
}

function likeMatch(haystack, query) {
  if (!likeAnchors(query).body) return true;
  return likeRe(query).test(String(haystack == null ? "" : haystack).toLowerCase());
}

// Поиск по нескольким полям. Без якорей поля склеиваются, как раньше (запрос
// может пересекать границу «артикул + название»); с якорями каждое поле
// проверяется отдельно, иначе «$» упирался бы в конец склейки.
function likeMatchFields(query, fields) {
  const list = (fields || []).map((f) => String(f == null ? "" : f));
  const { start, end } = likeAnchors(query);
  if (!start && !end) return likeMatch(list.join(" "), query);
  return list.some((f) => likeMatch(f, query));
}

function qs(params) {
  const usp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") usp.set(k, v);
  }
  const s = usp.toString();
  return s ? "?" + s : "";
}

// Любой запрос к API ограничен по времени. Без этого зависшее соединение
// держит «Применить» в состоянии «думает» неограниченно долго: счётчик
// busyDepth уменьшается только в finally(), который не наступит никогда.
const API_TIMEOUT_MS = 120000;
// Разделу «Автоматизация» обход папок с фото / сборка архива может занять дольше
// обычного запроса — там лимит выше.
const API_TIMEOUT_LONG_MS = 300000;

function apiSignal() {
  if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    return AbortSignal.timeout(API_TIMEOUT_MS);
  }
  return undefined;
}

function apiSignalLong() {
  if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    return AbortSignal.timeout(API_TIMEOUT_LONG_MS);
  }
  return undefined;
}

function apiErr(e) {
  if (e && e.name === "AbortError") {
    return new Error("Сервер не ответил за " + Math.round(API_TIMEOUT_MS / 1000) + " с");
  }
  return e;
}

async function api(path) {
  let resp;
  try {
    resp = await fetch("/api" + path, { signal: apiSignal() });
  } catch (e) {
    throw apiErr(e);
  }
  if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
  return resp.json();
}

// «Красивое» сообщение об ошибке API: из FastAPI {"detail": "..."} берём текст,
// а не сырой JSON. Сетевые/таймаут-ошибки — как есть.
function apiErrorMessage(err) {
  if (err && err.name === "AbortError") {
    return "Сервер не ответил за " + Math.round(API_TIMEOUT_MS / 1000) + " с. Попробуйте ещё раз.";
  }
  if (err && typeof err.message === "string") {
    const m = err.message.trim();
    if (m === "signal timed out" || m === "The operation was aborted.") {
      return "Сервер не ответил за " + Math.round(API_TIMEOUT_MS / 1000) + " с. Попробуйте ещё раз.";
    }
    try {
      const j = JSON.parse(m);
      if (j && typeof j.detail === "string") return j.detail;
      if (j && typeof j.detail === "object" && j.detail) return JSON.stringify(j.detail);
    } catch (e) { /* не json */ }
    return m;
  }
  return err ? String(err) : "Неизвестная ошибка";
}

async function apiPost(path, body) {
  let resp;
  try {
    resp = await fetch("/api" + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
      signal: apiSignal(),
    });
  } catch (e) {
    throw apiErr(e);
  }
  if (!resp.ok) {
    let detail = "";
    try {
      const j = await resp.json();
      detail = j.detail || "";
    } catch (e) { /* не Json */ }
    throw new Error(resp.status + " " + detail);
  }
  return resp.json();
}

async function apiPut(path, body) {
  let resp;
  try {
    resp = await fetch("/api" + path, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
      signal: apiSignal(),
    });
  } catch (e) {
    throw apiErr(e);
  }
  if (!resp.ok) {
    let detail = "";
    try {
      const j = await resp.json();
      detail = j.detail || "";
    } catch (e) { /* не Json */ }
    throw new Error(resp.status + " " + detail);
  }
  return resp.json();
}

// ── Фильтр по колонкам таблиц: один input под каждой колонкой ────────────────
// Значение хранится в объекте filters (ключ — k колонки). Числовые колонки —
// numMatch (диапазон «10..50», «>100», «<5», «=200», точное число), остальные —
// вхождение подстроки без учёта регистра.
function filterActive(headers, filters) {
  if (!filters) return false;
  for (const h of headers) if (String(filters[h.k] || "").trim()) return true;
  return false;
}
function rowPassesFilters(r, headers, filters) {
  for (const h of headers) {
    const raw = String(filters[h.k] || "").trim();
    if (!raw) continue;
    if (h.num) {
      if (!numMatch(r[h.k], raw)) return false;
    } else if (!String(r[h.k] == null ? "" : r[h.k]).toLowerCase().includes(raw.toLowerCase())) {
      return false;
    }
  }
  return true;
}
// Пересчёт «Итого» по отфильтрованному набору: форма серверного значения задаёт
// агрегат — число = сумма, {avg:…} = среднее (как в totCell). Если числовых
// значений нет — оставляем серверное значение; пустой набор строк — пусто.
function recomputeFooters(headers, footers, rows) {
  if (!footers) return footers;
  if (!rows.length) return {};
  const out = {};
  // Поля inline-сравнения живут второй строкой той же ячейки: их итоги тоже
  // пересчитываем по видимым строкам, иначе после фильтра «Итого» теряет
  // значения прошлых периодов (ключей `cmp<N>_*` нет среди колонок).
  const keys = [];
  for (const c of headers) {
    keys.push(c.k);
    if (c.cmp) for (const cc of c.cmp.cols) keys.push(cc.k);
  }
  for (const k of keys) {
    const base = footers[k];
    if (base == null) continue;
    let sum = 0, cnt = 0;
    for (const r of rows) {
      const n = Number(r[k]);
      if (r[k] != null && r[k] !== "" && isFinite(n)) { sum += n; cnt++; }
    }
    if (!cnt) { out[k] = base; continue; }
    out[k] = (typeof base === "object" && base !== null)
      ? Object.assign({}, base, { avg: sum / cnt })
      : sum;
  }
  return out;
}
function tableHeadHtml(headers, sort, filters, footers) {
  let h = "<thead><tr>";
  for (const c of headers) {
    let arrow = "";
    if (sort && sort.k === c.k) arrow = sort.dir === "asc" ? " \u25B2" : " \u25BC";
    const tip = c.tip ? ' data-tip="' + escapeHtml(c.tip) + '"' : "";
    // noSort — служебная колонка (например, чекбокс исключения из применения):
    // её заголовок не сортируется и может содержать готовый HTML (head).
    const sortCls = c.noSort ? "" : (c.num ? "num sortable" : "sortable");
    h += '<th data-k="' + c.k + '" class="' + (sortCls ? sortCls + " " : "") + (c.tdCls || "") +
      '"' + tip + (c.tip || c.noSort ? "" : ' title="Сортировать"') + ">" +
      (c.head != null ? c.head : c.label + arrow) + "</th>";
  }
  h += "</tr>";
  if (filters) {
    h += '<tr class="filter-row">';
    for (const c of headers) {
      // Служебные колонки с готовым HTML в шапке не получают фильтр: иначе
      // под полем «всем» появляется ещё одно поле и шапка выглядит сэндвичем.
      if (c.noFilter) {
        h += '<th class="filter-cell no-filter-cell"></th>';
        continue;
      }
      const ph = c.num ? "мин..макс" : "содержит…";
      const title = c.num
        ? "Диапазон «10..50», оператор «>100», «<5», «=200» или точное число"
        : "Текст, который должен содержаться в ячейке";
      h += '<th class="filter-cell' + (c.num ? " num" : "") + '">' +
        '<input class="filter-inp" data-k="' + c.k + '" type="text" value="' +
        escapeHtml(filters[c.k] || "") + '" placeholder="' + ph + '" title="' + title + '"></th>';
    }
    h += "</tr>";
  }
  if (footers) h += totalsRowHtml(headers, footers);
  return h + "</thead>";
}
function totalsRowHtml(headers, footers) {
  let h = '<tr class="totals-row">';
  for (let i = 0; i < headers.length; i++) {
    const c = headers[i];
    const v = footers[c.k];
    if (i === 0) {
      h += '<th class="totals"><b>ИТОГО</b></th>';
    } else if (v == null) {
      h += "<th class=\"totals\"></th>";
    } else {
      h += totCell(c, v, footers);
    }
  }
  return h + "</tr>";
}
function tbodyRowsHtml(headers, rows) {
  if (!rows.length) {
    return '<tr class="filter-empty"><td colspan="' + headers.length +
      '">Нет строк по фильтру</td></tr>';
  }
  let h = "";
  for (const r of rows) {
    h += "<tr>";
    // tdCls — класс ячейки из заголовка (T-81: cell-wrap для длинной «Причины»).
    for (const c of headers) h += '<td class="' + (c.num ? "num " : "") + (c.tdCls || "") + '">' + cmpBodyCell(c, r) + "</td>";
    h += "</tr>";
  }
  return h;
}
function table(headers, rows, sort, footers, filters, opts) {
  if (!rows.length && !(opts && opts.keepHead)) {
    return '<div class="empty">Нет данных за выбранный период</div>';
  }
  return "<table>" + tableHeadHtml(headers, sort, filters, footers) +
    "<tbody>" + tbodyRowsHtml(headers, rows) + "</tbody></table>";
}

// Ячейка строки «Итого»: v — число (сумма) или {avg: n, dp: decimals} (среднее;
// dp — знаков после запятой, если рендер колонки кастомный и fmtFloat не ясен).
function totCell(c, v, footers) {
  const avg = v && typeof v === "object" && typeof v.avg === "number" ? v.avg : null;
  const dp = v && typeof v === "object" && typeof v.dp === "number" ? v.dp : null;
  const n = avg !== null ? avg : v;
  const cls = "num totals" + (avg !== null ? " avg" : "");
  const attr = avg !== null ? ' title="Среднее по видимым строкам (по строкам, где значение есть)"' : "";
  const pre = avg !== null ? "≈ " : "";
  let s;
  if (c.render === cellFmts.money) s = fmtMoney(n);
  else if (c.render === cellFmts.moneyCls) s = fmtMoney(n);
  else if (c.render === cellFmts.moneyZero) s = n ? fmtMoney(n) : "—";
  else if (c.render === cellFmts.money2) s = fmtMoney2(n);
  else if (c.render === cellFmts.money4) s = fmtMoney4(n);
  else if (c.render === cellFmts.int) s = fmt(Math.round(n));
  else if (c.render === cellFmts.intZero) s = n ? fmt(Math.round(n)) : "—";
  else if (c.render === cellFmts.pct) s = fmtPct(n);
  else if (v && typeof v === "object" && v.pct) s = fmtPct(n);
  else if (dp == null) s = n == null ? "—" : fmt(Math.round(Number(n)));
  else s = n == null ? "—" : dp === 0 ? fmt(Math.round(n)) : fmtFloat(n, dp);
  let body = pre + s;
  let extra = "";
  if (c.cmp) {
    const res = cmpInlineHtml(c.cmp.field, c.cmp.cols, n, body, footers || {});
    body = res.cur;
    extra = res.prev;
  }
  return '<th class="' + cls + '"' + attr + '><b>' + body + "</b>" + extra + "</th>";
}

const cellFmts = {
  money: (v) => v == null ? "—" : fmtMoney(v),
  money2: (v) => v == null ? "—" : fmtMoney2(v),
  money4: (v) => v == null ? "—" : fmtMoney4(v),
  moneyCls: (v) => v == null ? "—" : `<span class="${cls(v)}">${fmtMoney(v)}</span>`,
  pct: (v) => v == null ? "—" : `<span class="${cls(v)}">${fmtPct(v)}</span>`,
  signedPct: (v) => v == null || v === "" || isNaN(Number(v)) ? "—"
    : `<span class="${Number(v) < 0 ? "neg" : "pos"}">${Number(v) > 0 ? "+" : ""}${fmtPct(v)}</span>`,
  int: (v) => v == null ? "—" : fmt(v),
  intZero: (v) => !v ? "—" : fmt(v),
  moneyZero: (v) => !v ? "—" : fmtMoney(v),
  moneyEst: (v, r) => r && r.net_cost_est
    ? '<span class="est" title="Себестоимость не задана — оценка">~' + fmtMoney(v) + "</span>"
    : fmtMoney(v),
  text: (v) => (v == null || v === "") ? "—" : v,
  // T-82: «Причина» в таблице — не длиннее 100 символов (по границе слова),
  // полный текст — в своей подсказке по наведению/фокусу (текст выделяется).
  // Полный текст по-прежнему приходит с сервера (reason до 500 символов).
  reasonShort: (v) => {
    if (v == null || v === "") return "—";
    const full = String(v);
    if (full.length <= 100) return escapeHtml(full);
    let cut = full.slice(0, 100);
    const sp = cut.lastIndexOf(" ");
    if (sp >= 60) cut = cut.slice(0, sp);
    const short = cut.replace(/[\s·,;:—–-]+$/u, "") + "…";
    return '<span class="reason-cell" tabindex="0" title="">' + escapeHtml(short) +
      '<span class="tip-text">' + escapeHtml(full) + "</span></span>";
  },
  tag: (v) => `<span class="tag ${v}">${MP_LABELS[v] || v}</span>`,
};

// ---- inline-сравнение периодов (T-75) ------------------------------------
// Поля, выбранные в «Сравнениях», показываются в своей же колонке: сверху

// последнее (текущее) значение периода, ниже серым — значение предыдущего
// периода. Цвет и треугольник — по направлению изменения к первому прошлому
// периоду, у которого есть значение: рост зелёный ▲, падение красное ▼.
// Остальные выбранные периоды видны в подсказке. Отдельные колонки
// `cmp<N>_<field>` в таблицу не добавляются (в Excel-выгрузке они остаются).
const CMP_INLINE_TRI_UP = "\u25B2";
const CMP_INLINE_TRI_DOWN = "\u25BC";
// Рост этих показателей — плохо: цвет инвертируется (расходы, отмены, возвраты).
const CMP_INLINE_BAD_UP = new Set(["cancelled", "cancel_sum", "return_rate"]);

// { поле: [колонки сравнения cmp1_…, cmp2_…] } из compare_meta.columns.
function cmpInlineCols(meta) {
  const groups = new Map();
  for (const c of (meta && meta.columns) || []) {
    const m = /^cmp\d+_(.+)$/.exec(c.k || "");
    if (!m || !m[1]) continue;
    if (!groups.has(m[1])) groups.set(m[1], []);
    groups.get(m[1]).push(c);
  }
  return groups;
}

// Число из значения ячейки: сервер отдаёт число, null или {avg} в итогах.
function cmpInlineNum(v) {
  if (v && typeof v === "object") v = typeof v.avg === "number" ? v.avg : null;
  if (v == null || v === "") return null;
  const n = Number(v);
  return isFinite(n) ? n : null;
}

function cmpInlineFmt(kind, v) {
  const n = cmpInlineNum(v);
  if (n == null) return "—";
  if (kind === "money") return fmtMoney(n);
  if (kind === "pct") return fmtPct(n);
  if (kind === "int") return fmt(n);
  return new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(n);
}

// Направление изменения: 1 — рост (зелёный), -1 — падение (красный), 0 — нет
// базы или значения не изменились. У расходных показателей (CMP_INLINE_BAD_UP)
// рост краснеет: дороже/больше отмен — хуже.
function cmpInlineDir(field, cur, base) {
  if (cur === null || base === null || cur === base) return 0;
  const up = cur > base;
  return up !== CMP_INLINE_BAD_UP.has(field) ? 1 : -1;
}

// cur — последнее (текущее) значение (готовый HTML рендера колонки) с
// треугольником; prev — вторая строка: значение предыдущего периода
// (ближайшего, у которого есть данные), без процентов.
function cmpInlineHtml(field, cols, curVal, curHtml, src) {
  const prev = (cols || []).map((c) => ({ col: c, val: src ? src[c.k] : null }));
  const nums = prev.map((p) => cmpInlineNum(p.val));
  const base = nums.find((v) => v !== null);
  const n = cmpInlineNum(curVal);
  const dir = cmpInlineDir(field, n, base === undefined ? null : base);
  const good = dir > 0 ? "pos" : (dir < 0 ? "neg" : "");
  const tri = dir > 0 ? CMP_INLINE_TRI_UP : (dir < 0 ? CMP_INLINE_TRI_DOWN : "");
  const cur = '<span class="cmp-cur' + (good ? " " + good : "") + '">'
    + (tri ? '<span class="cmp-tri">' + tri + "</span>" : "") + curHtml + "</span>";
  if (!prev.length) return { cur: cur, prev: "" };
  // Вторая строка — только ближайший прошлый период с данными.
  const shown = prev.find((p, i) => nums[i] !== null) || prev[0];
  const tip = prev.map((p) => (p.col.period_label || "прошлый период")
    + ": " + cmpInlineFmt(p.col.kind, p.val)
    + (p.col.available === false ? " (нет среза)" : "")).join("\n");
  const prevHtml = '<span class="cmp-prev" title="' + escapeHtml(tip) + '">'
    + cmpInlineFmt(shown.col.kind, shown.val) + "</span>";
  return { cur: cur, prev: prevHtml };
}

// Помечает заголовки, у которых есть значения прошлых периодов: тело ячейки
// и «Итого» дорисуют вторую строку (см. cmpInlineHtml).
function cmpInlineHeaders(headers, meta) {
  const groups = cmpInlineCols(meta);
  if (!groups.size) return headers;
  return headers.map((h) => {
    const cols = groups.get(h.k);
    if (!cols) return h;
    return Object.assign({}, h, { cmp: { field: h.k, cols: cols } });
  });
}

function cmpBodyCell(c, r) {
  const html = c.render(r[c.k], r);
  if (!c.cmp) return html;
  const res = cmpInlineHtml(c.cmp.field, c.cmp.cols, r[c.k], html, r);
  return res.cur + res.prev;
}

// Ключи колонок сравнения для выгрузки: в таблице они «спрятаны» в ячейку,
// но в Excel остаются отдельными колонками (как и раньше). Берём только поля,
// чьи колонки видны в «Вид таблицы».
function cmpExportKeys(headers, meta) {
  const groups = cmpInlineCols(meta);
  const out = [];
  for (const h of headers || []) {
    const cols = groups.get(h.k);
    if (!cols) continue;
    for (const c of cols) out.push(c.k);
  }
  return out;
}

function pagedTable(container, headers, rows, footers, pagerSel, pinned, opts) {
  opts = opts || {};
  if (!container._pt) container._pt = { limit: 100, showAll: false, sort: null, filters: {} };
  const st = container._pt;
  if (!st.filters) st.filters = {};
  st.headers = headers;
  st.rows = rows;
  st.footers = footers || null;
  st.pagerSel = pagerSel || null;
  st.pinned = pinned || null;
  st.footersFn = opts.footersFn || null;
  st.onFilter = opts.onFilter || null;
  // Текст пустого состояния: раздел может объяснить, почему строк нет
  // (например, «все строки скрыты фильтром»), вместо общего «нет данных».
  st.emptyText = opts.emptyText || "";
  if (opts.colviewTab) st.colviewTab = opts.colviewTab;
  if (!pagerSel && container.id) {
    const auto = document.getElementById(container.id + "Pager");
    if (auto) st.pagerSel = "#" + auto.id;
  }
  if (st.sort && !st.headers.some((x) => x.k === st.sort.k)) st.sort = null;
  // Сбрасываем фильтры по колонкам, которых больше нет (смена «Вида таблицы»).
  for (const k of Object.keys(st.filters)) {
    if (!st.headers.some((x) => x.k === k)) delete st.filters[k];
  }
  // У служебных колонок фильтр не рисуется — старое значение из localStorage
  // или предыдущего рендера больше не должно скрывать строки.
  for (const h of headers) if (h.noFilter) delete st.filters[h.k];
  const computeList = () => {
    let list = st.rows;
    if (st.sort) {
      const hd = st.headers.find((x) => x.k === st.sort.k);
      if (hd) {
        const k = st.sort.k;
        const dir = st.sort.dir === "asc" ? 1 : -1;
        list = st.rows.slice().sort((a, b) => {
          let cmp;
          if (hd.num) {
            cmp = (Number(a[k]) || 0) - (Number(b[k]) || 0);
          } else {
            cmp = String(a[k] == null ? "" : a[k]).localeCompare(
              String(b[k] == null ? "" : b[k]), "ru");
          }
          return cmp * dir;
        });
      }
    }
    if (filterActive(st.headers, st.filters)) {
      list = list.filter((r) => rowPassesFilters(r, st.headers, st.filters));
    }
    return list;
  };
  const footersForTable = (list) => {
    if (st.footersFn) return st.footersFn(list);
    if (!filterActive(st.headers, st.filters)) return st.footers;
    return recomputeFooters(st.headers, st.footers, list);
  };
  const pagerHostOf = () => (st.pagerSel ? document.querySelector(st.pagerSel) : null);
  const labelText = (list, visible) => {
    let s = "Показано " + fmt(visible.length) + " из " + fmt(list.length);
    if (filterActive(st.headers, st.filters) && list.length !== st.rows.length) {
      s += " · всего " + fmt(st.rows.length);
    }
    return s;
  };
  // Подпись кнопки «Загрузить все»: сколько строк ещё не показано и сколько всего.
  const pagerAllLabel = (list) =>
    "Загрузить все (" + fmt(Math.max(0, list.length - st.limit)) + " из " + fmt(list.length) + ")";
  // Sticky-смещения шапки: заголовок на 0, полоса фильтров под ним, «Итого» — ниже.
  const applyStickyRows = (wrap) => {
    const hdr = wrap.querySelector("thead tr:not(.totals-row):not(.filter-row)");
    const fr = wrap.querySelector("thead tr.filter-row");
    const tr = wrap.querySelector("thead tr.totals-row");
    const h = hdr ? hdr.offsetHeight : 0;
    if (fr) fr.querySelectorAll("th").forEach((th) => { th.style.top = h + "px"; });
    if (tr) {
      const fh = fr ? fr.offsetHeight : 0;
      tr.querySelectorAll("th").forEach((th) => { th.style.top = (h + fh) + "px"; });
    }
  };
  const paint = () => {
    // Сохраняем позицию прокрутки (горизонт. и вертик.), чтобы после
    // сортировки/перерисовки таблица не «улетала» в начало.
    const prevSc = container._pt && container._pt._sc ? container._pt._sc : { left: 0, top: 0 };
    container.innerHTML = "";
    const pagerHost = pagerHostOf();
    if (pagerHost) pagerHost.innerHTML = "";
    if (!st.rows || !st.rows.length) {
      setPagerInfo("");
      const div = document.createElement("div");
      div.className = "empty";
      div.textContent = st.emptyText || "Нет данных за выбранный период";
      container.innerHTML = "";
      container.appendChild(div);
      return;
    }
    const list = computeList();
    const visible = st.showAll ? list : list.slice(0, st.limit);
    const bar = document.createElement("div");
    bar.className = "pager";
    if (!st.showAll) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn pager-all";
      btn.title = "Показать все строки сразу, без постраничного лимита";
      // Кнопка сама сообщает, сколько строк ещё не показано и сколько всего:
      // отдельная подпись «Показано …» и поле «Показывать N» в тулбаре не нужны.
      btn.textContent = pagerAllLabel(list);
      bar.appendChild(btn);
      btn.addEventListener("click", () => {
        st.showAll = true;
        setPagerInfo("");
        paint();
      });
    }
    setPagerInfo(labelText(list, visible));
    (pagerHost || container).appendChild(bar);
    container.classList.add("paged");
    const tscroll = document.createElement("div");
    tscroll.className = "tscroll";
    const wrap = document.createElement("div");
    wrap.innerHTML = table(st.headers, visible, st.sort, footersForTable(list), st.filters, { keepHead: true });
    tscroll.appendChild(wrap);
    container.appendChild(tscroll);
    applyStickyRows(wrap);
    applyStickyCols(wrap, st.headers, st.pinned);
    // Возвращаем позицию прокрутки после пересборки DOM (до mountXBar,
    // чтобы нижний скроллбар синхронизировался с восстановленной позицией).
    const tsc = container.querySelector(".tscroll");
    if (tsc && prevSc.left) tsc.scrollLeft = prevSc.left;
    if (prevSc.top) container.scrollTop = prevSc.top;
    container._pt._sc = { left: tsc ? tsc.scrollLeft : 0, top: container.scrollTop };
    mountXBar(container, tscroll);
    if (st.onFilter) st.onFilter(list, st.rows);
    normalizeStatus();
    // Шапка пересобрана — возвращаем ручки перетаскивания (они живут в DOM,
    // а не в headers, поэтому после каждого paint их нужно создать заново).
    try { if (typeof _initHeaderColumnDrag === "function") _initHeaderColumnDrag(container); } catch(e){}
  };
  // Полная перерисовка таблицы (шапка + тело) — для перетаскивания колонок:
  // порядок меняется в colView, а без перерисовки DOM остаётся старым.
  st.repaint = paint;
  // Перерисовка только тела и «Итого» при вводе в фильтр — шапку (и фокус в
  // полосе фильтров) не трогаем, поэтому курсор не слетает.
  const refreshBody = () => {
    const wrap = container.querySelector(".tscroll > div");
    if (!wrap) { paint(); return; }
    const list = computeList();
    const visible = st.showAll ? list : list.slice(0, st.limit);
    const tb = wrap.querySelector("tbody");
    if (tb) tb.innerHTML = tbodyRowsHtml(st.headers, visible);
    const f = footersForTable(list);
    const oldTr = wrap.querySelector("thead tr.totals-row");
    if (oldTr && f) oldTr.outerHTML = totalsRowHtml(st.headers, f);
    const host = pagerHostOf() || container;
    setPagerInfo(labelText(list, visible));
    const btn = host.querySelector(".pager-all");
    if (btn) btn.textContent = pagerAllLabel(list);
    applyStickyRows(wrap);
    applyStickyCols(wrap, st.headers, st.pinned);
    try { if (typeof _initHeaderColumnDrag === "function") _initHeaderColumnDrag(container); } catch(e){}
    if (st.onFilter) st.onFilter(list, st.rows);
    normalizeStatus();
  };
  if (!container._bound) {
    container._bound = true;
    container.addEventListener("click", (ev) => {
      const th = ev.target.closest("th[data-k]");
      if (!th || !container._pt) return;
      // Выделяли текст заголовка — не сортируем (и не теряем выделение).
      if (textSelected()) return;
      const k = th.dataset.k;
      const hd = container._pt.headers.find((x) => x.k === k);
      if (hd && hd.noSort) return;
      const s = container._pt.sort;
      if (s && s.k === k) {
        s.dir = s.dir === "asc" ? "desc" : "asc";
      } else {
        container._pt.sort = { k, dir: "asc" };
      }
      paint();
    });
    container.addEventListener("input", (ev) => {
      const inp = ev.target.closest ? ev.target.closest("input.filter-inp") : null;
      if (!inp || !container._pt) return;
      container._pt.filters[inp.dataset.k] = inp.value;
      // Небольшая задержка: перерисовка тела + пересчёт sticky-колонок дешевле
      // не на каждый символ (фокус в input при этом сохраняется — шапку не трогаем).
      clearTimeout(container._pt._ft);
      container._pt._ft = setTimeout(refreshBody, 120);
    });
  }
  paint();
}

function applyStickyCols(wrap, headers, pinned) {
  if (!pinned || !pinned.length) return;
  const tableEl = wrap.querySelector("table");
  if (!tableEl) return;
  const idxs = pinned.map((k) => headers.findIndex((h) => h.k === k)).filter((i) => i >= 0);
  if (!idxs.length) return;
  tableEl.classList.add("stck");
  const firstRow = tableEl.querySelector("tbody tr");
  const headRow = tableEl.querySelector("thead tr:not(.totals-row)");
  let left = 0;
  for (const i of idxs) {
    const hc = headRow ? headRow.cells[i] : null;
    const bc = firstRow ? firstRow.cells[i] : null;
    const w = Math.max(hc ? hc.getBoundingClientRect().width : 0, bc ? bc.getBoundingClientRect().width : 0);
    for (const tr of tableEl.rows) {
      const cell = tr.cells[i];
      if (cell) {
        cell.classList.add("stck-col");
        cell.style.left = left + "px";
      }
    }
    left += Math.max(w, 8);
  }
}

function mountXBar(container, scroll) {
  let bar = container.querySelector(".t-xbar");
  if (!bar) {
    bar = document.createElement("div");
    bar.className = "t-xbar";
    bar.appendChild(document.createElement("div"));
    bar.addEventListener("scroll", () => { scroll.scrollLeft = bar.scrollLeft; });
    container.appendChild(bar);
  }
  const inner = bar.firstChild;
  const fit = () => {
    const over = scroll.scrollWidth > scroll.clientWidth + 1;
    bar.classList.toggle("x-null", !over);
    inner.style.width = Math.max(scroll.scrollWidth, scroll.clientWidth, 1) + "px";
  };
  bar.scrollLeft = scroll.scrollLeft;
  scroll.onscroll = () => { bar.scrollLeft = scroll.scrollLeft; };
  fit();
}

// Подсветка «пересечения» под курсором в таблицах: строка подсвечивается
// чистым CSS (tr:hover), столбец — классом hl-col на всех ячейках колонки
// (заголовок, «Итого» и тело; класс ставит JS-делегирование на document).
// Класс пересчитывается только при смене колонки — движение вверх-вниз по
// той же колонке DOM не трогает; на выходе из таблицы подсветка снимается.

function _colviewTabForContainer(container) {
  try {
    if (!container) return null;
    const pt = container._pt;
    if (pt && pt.colviewTab) return pt.colviewTab;
    const id = container.id || "";
    if (id === "marginFunnelTable") return "margin-funnel";
    if (id === "marginDetailTable") return "margin-detail";
    if (id === "marginOzonDetailTable") return "margin-ozon-detail";
    if (id === "salesTable") return null;
    if (id === "stocksTable") return null;
    if (id === "productsTable") return "products";
    if (id === "replenishTable") return "replenish";
    if (id === "pricingTable") return "pricing";
    if (id === "whSTable") return "wh-shipment";
    if (id === "wbFunnelTable") return "wb-funnel";
    if (id === "wbStockTable") return "wb-stock";
    if (id === "wbPricesTable") return "wb-prices";
    if (id === "ozStockTable") return "oz-stock";
    if (id === "ozPricesTable") return "oz-prices";
    if (id === "ozRealizationTable") return "oz-realization";
    if (id === "wbStorageTable") return "wb-storage";
    if (id === "wbSalesTable") return "wb-sales";
    if (id === "wbDetailTable") return "wb-detail";
    if (id === "ozDetailTable") return "oz-detail";
    if (id === "ozPlacementTable") return "oz-placement";
    if (id === "ozCashflowTable") return "oz-cashflow";
    if (id === "ozAccrualTable") return "oz-accrual";
    if (id === "dashTable") {
      const cfg = dashTableCfg ? dashTableCfg(dashTable) : null;
      return cfg ? cfg.colview : null;
    }
  } catch (e) {}
  return null;
}

function _initHeaderColumnDrag(container) {
  try {
    if (!container) return;
    // Ручка перетаскивания живёт в шапке, а не на самом th: так текст
    // заголовка остаётся выделяемым/копируемым (см. 74714ba).
    const tab0 = _colviewTabForContainer(container);
    const set0 = tab0 && colViewSet ? colViewSet(tab0) : null;
    const st0 = tab0 && colViewState ? colViewState(tab0) : null;
    if (set0 && st0) {
      const pin0 = st0.pin || [];
      container.querySelectorAll("thead tr:not(.filter-row):not(.totals-row) th[data-k]").forEach((th) => {
        const k = th.dataset.k;
        let grip = th.querySelector ? th.querySelector(".th-grip") : null;
        if (pin0.includes(k)) {
          if (grip && typeof grip.remove === "function") grip.remove();
          return;
        }
        if (!grip) {
          grip = document.createElement("span");
          grip.className = "th-grip";
          grip.draggable = true;
          grip.title = "Перетащить колонку";
          grip.textContent = "\u2630";
          grip.addEventListener("click", (e) => e.stopPropagation());
          th.insertBefore(grip, th.firstChild || null);
        }
      });
    }
    if (container._hdragBound) return;
    container._hdragBound = true;
    let dragKey = null;
    container.addEventListener("dragstart", (ev) => {
      const th = ev.target && ev.target.closest ? ev.target.closest("thead th[data-k]") : null;
      if (!th) return;
      // Нативный drag стартует только с ручки — иначе нельзя выделить текст.
      if (!ev.target.closest || !ev.target.closest(".th-grip")) return;
      const tr = th.parentElement;
      if (tr && (tr.classList.contains("filter-row") || tr.classList.contains("totals-row"))) return;
      const tab = _colviewTabForContainer(container);
      if (!tab) return;
      const set = colViewSet ? colViewSet(tab) : null;
      if (!set) return;
      const c = _COLVIEWS ? _COLVIEWS[tab] : null;
      if (c && c.pinnable) {
        const pin = (colViewState ? (colViewState(tab).pin || []) : []);
        if (pin.includes(th.dataset.k)) return;
      }
      dragKey = th.dataset.k;
      th.classList.add("th-dragging");
      try { ev.dataTransfer.setData("text/plain", dragKey); ev.dataTransfer.effectAllowed = "move"; } catch(e){}
    }, true);
    container.addEventListener("dragover", (ev) => {
      const th = ev.target && ev.target.closest ? ev.target.closest("thead th[data-k]") : null;
      if (!th || !dragKey) return;
      const tr = th.parentElement;
      if (tr && (tr.classList.contains("filter-row") || tr.classList.contains("totals-row"))) return;
      const tab = _colviewTabForContainer(container);
      if (!tab || dragKey === th.dataset.k) return;
      const set = colViewSet ? colViewSet(tab) : null;
      if (!set) return;
      const c = _COLVIEWS ? _COLVIEWS[tab] : null;
      if (c && c.pinnable) {
        const pin = (colViewState ? (colViewState(tab).pin || []) : []);
        if (pin.includes(th.dataset.k)) return;
      }
      const sameGrp = (a,b) => {
        const ta = set.optional && set.optional.some((o) => o.k === a);
        const tb = set.optional && set.optional.some((o) => o.k === b);
        if (ta !== tb) return false;
        const da = set.optional && set.optional.some((o) => o.k === a && o.dyn);
        const db = set.optional && set.optional.some((o) => o.k === b && o.dyn);
        if (da !== db) return false;
        if (!set.groups || !set.groups.length) return true;
        const gi = (kk) => { for (let i = 0; i < set.groups.length; i++) if (set.groups[i].keys.includes(kk)) return i; return -1; };
        const ia = gi(a), ib = gi(b);
        return ia !== -1 && ia === ib;
      };
      if (!sameGrp(dragKey, th.dataset.k)) return;
      ev.preventDefault();
      ev.stopPropagation();
      try { ev.dataTransfer.dropEffect = "move"; } catch(e){}
      container.querySelectorAll("thead th.th-drag-over, thead th.th-drag-over-left").forEach((x)=>{x.classList.remove("th-drag-over");x.classList.remove("th-drag-over-left");});
      const rect = th.getBoundingClientRect();
      if (ev.clientX < rect.left + rect.width/2) th.classList.add("th-drag-over-left");
      else th.classList.add("th-drag-over");
    }, true);
    container.addEventListener("drop", (ev) => {
      const th = ev.target && ev.target.closest ? ev.target.closest("thead th[data-k]") : null;
      if (!th || !dragKey) return;
      const tr = th.parentElement;
      if (tr && (tr.classList.contains("filter-row") || tr.classList.contains("totals-row"))) return;
      const tab = _colviewTabForContainer(container);
      if (!tab || dragKey === th.dataset.k) return;
      const set = colViewSet ? colViewSet(tab) : null;
      if (!set) return;
      const st2 = colViewState ? colViewState(tab) : null;
      if (!st2) return;
      const c = _COLVIEWS ? _COLVIEWS[tab] : null;
      if (c && c.pinnable) {
        const pin = (st2.pin || []);
        if (pin.includes(th.dataset.k)) return;
      }
      const sameGrp = (a,b) => {
        const ta = set.optional && set.optional.some((o) => o.k === a);
        const tb = set.optional && set.optional.some((o) => o.k === b);
        if (ta !== tb) return false;
        const da = set.optional && set.optional.some((o) => o.k === a && o.dyn);
        const db = set.optional && set.optional.some((o) => o.k === b && o.dyn);
        if (da !== db) return false;
        if (!set.groups || !set.groups.length) return true;
        const gi = (kk) => { for (let i = 0; i < set.groups.length; i++) if (set.groups[i].keys.includes(kk)) return i; return -1; };
        const ia = gi(a), ib = gi(b);
        return ia !== -1 && ia === ib;
      };
      if (!sameGrp(dragKey, th.dataset.k)) return;
      ev.preventDefault();
      ev.stopPropagation();
      const o = (st2.order || []).slice();
      const si = o.indexOf(dragKey);
      const ti = o.indexOf(th.dataset.k);
      if (si < 0 || ti < 0 || si === ti) return;
      o.splice(si, 1);
      let ni = o.indexOf(th.dataset.k);
      const rect = th.getBoundingClientRect();
      if (ev.clientX >= rect.left + rect.width/2) ni = ni + 1;
      o.splice(Math.max(0, Math.min(ni, o.length)), 0, dragKey);
      st2.order = o;
      if (colViewSave) colViewSave(tab, st2);
      container.querySelectorAll("thead th.th-drag-over, thead th.th-drag-over-left, thead th.th-dragging").forEach((x)=>{x.classList.remove("th-drag-over");x.classList.remove("th-drag-over-left");x.classList.remove("th-dragging");});
      dragKey = null;
      // colViewHeaders читает уже сохранённый порядок; незнакомые порядку
      // колонки (например, служебная колонка связи) оставляем в начале.
      if (container._pt && Array.isArray(container._pt.headers)) {
        const known = new Set(st2.order || []);
        const fixed = container._pt.headers.filter((h) => !known.has(h.k));
        container._pt.headers = fixed.concat(
          colViewHeaders(tab, container._pt.headers).filter((h) => known.has(h.k))
        );
        if (typeof container._pt.repaint === "function") {
          try { container._pt.repaint(); } catch (e) {}
        }
      }
    }, true);
    container.addEventListener("dragend", () => {
      container.querySelectorAll("thead th.th-drag-over, thead th.th-drag-over-left, thead th.th-dragging").forEach((x)=>{x.classList.remove("th-drag-over");x.classList.remove("th-drag-over-left");x.classList.remove("th-dragging");});
      dragKey = null;
    }, true);
  } catch(e){}
}

function initTableHover() {
  let prevTable = null, prevIdx = -1;
  let marked = [];
  const unmark = () => {
    for (const cell of marked) cell.classList.remove("hl-col");
    marked = [];
    prevTable = null;
    prevIdx = -1;
  };
  document.addEventListener("mouseover", (e) => {
    const td = e.target.closest ? e.target.closest("td") : null;
    const tbl = td ? td.closest("table") : null;
    if (!td || !tbl) { unmark(); return; }
    tbl.classList.add("data-hl");
    const idx = td.cellIndex;
    if (tbl === prevTable && idx === prevIdx) return;
    unmark();
    prevTable = tbl;
    prevIdx = idx;
    for (const tr of tbl.rows) {
      const cell = tr.cells[idx];
      if (cell) { cell.classList.add("hl-col"); marked.push(cell); }
    }
  });
  document.addEventListener("mouseout", (e) => { if (!e.relatedTarget) unmark(); });
}

function tabLike(id) {
  return $("#" + id) ? $("#" + id).value.trim() : "";
}

// T-69: единая подсказка к полям поиска. В placeholder у каждого поля был
// свой огрызок «* = любая часть, ^ = начало, $ = конец», но что значит
// «^S*MUTON$» — нигде не объяснялось. Здесь же говорим, что список
// «Артикулы ▾» складывается с поиском через «И» — но только в разделах,
// где такой список есть.
const SEARCH_TIP_BASE = "Поиск: «*» — любая часть, «^» в начале — с начала, "
  + "«$» в конце — с конца. Пример: ^S*MUTON$ — артикулы, которые начинаются "
  + "на S и заканчиваются на MUTON. Регистр не важен, «%», «_» и «.» — "
  + "обычные символы.";
const SEARCH_TIP_LIST = " Список «Артикулы ▾» складывается с поиском через «И»: "
  + "строка должна пройти оба фильтра.";

function initSearchTips() {
  document.querySelectorAll("input[placeholder]").forEach((el) => {
    const ph = String(el.getAttribute("placeholder") || "");
    if (!/(поиск|содержит)/i.test(ph)) return;
    const pane = el.closest("section.pane") || document;
    const withList = !!pane.querySelector('button[id$="Arts"]');
    const text = SEARCH_TIP_BASE + (withList ? SEARCH_TIP_LIST : "");
    el.title = el.title ? el.title + " " + text : text;
  });
}

// Отложенный запуск (debounce) — единая реализация вместо копий
// `clearTimeout(timer); timer = setTimeout(...)` в десятках обработчиков.
function debounceRun(fn, ms) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => { timer = null; fn(...args); }, ms || 400);
  };
}
// Ввод в фильтр вкладки: перезагружает её только пока вкладка активна.
// run не задан → обычная loadTab(tab).
function onTabInput(id, tab, run, ms) {
  const el = $("#" + id);
  if (!el) return;
  el.addEventListener("input", debounceRun(() => {
    if (currentTab === tab) (run ? run() : loadTab(tab));
  }, ms));
}
// Смена контрола (селект/чекбокс) вкладки — сразу, без задержки.
function onTabChange(id, tab, run) {
  const el = $("#" + id);
  if (!el) return;
  el.addEventListener("change", () => {
    if (currentTab === tab) (run ? run() : loadTab(tab));
  });
}

// Статус раздела — одна строка в шапке рядом с «Применить» (эталон: «Потребность
// в товаре»). Раньше зелёный текст жил в тулбаре каждой панели, из-за чего при
// переключении вкладок он оставался висеть уже в чужом разделе. Писатели статуса
// получают один элемент (statusEl/setStatus), длинный текст обрезается
// многоточием, полный — во всплывающей подсказке по data-tip.
const HEADER_MSG_MAX = 150;
function statusEl() {
  return document.getElementById("headerMsg");
}
// Информация пагинации («Показано X из Y») дописывается в ту же строку статуса,
// что и текст раздела: отдельная подпись в тулбаре больше не нужна. Хранится
// отдельно от базового текста, поэтому рендер раздела может свободно
// переписывать msg.textContent, а суффикс пересобирается здесь.
let _pagerInfo = "";
let _statusBase = null; // сырой (необрезанный) базовый текст статуса без суффикса
let _statusRendered = null; // последний текст, который мы сами записали в элемент
function pagerSuffixText() {
  return _pagerInfo
    ? (_pagerInfo.length > HEADER_MSG_MAX - 3 ? _pagerInfo.slice(0, HEADER_MSG_MAX - 3) + "…" : _pagerInfo)
    : "";
}
function setPagerInfo(text) {
  const el = statusEl();
  // Прежний суффикс пагинации — не часть базового текста: если в элементе ещё
  // лежит наш прошлый вывод, базу берём из _statusBase, а не из показанной строки.
  if (el && _statusRendered !== null && (el.textContent || "") === _statusRendered) {
    // ничего не делаем — база уже корректна
  } else if (el) {
    _statusBase = el.textContent || "";
  }
  _pagerInfo = String(text || "");
  normalizeStatus();
}
function normalizeStatus() {
  const el = statusEl();
  if (!el) return null;
  const cur = el.textContent || "";
  // Писатель мог заменить текст напрямую (msg.textContent = …) — тогда текущее
  // содержимое и есть новая база. Если же в элементе наш прошлый вывод, базу
  // (полную, необрезанную) берём из _statusBase.
  if (_statusRendered === null || cur !== _statusRendered) {
    _statusBase = cur;
  }
  const base = _statusBase == null ? "" : _statusBase;
  const suffix = pagerSuffixText();
  let full;
  let truncated = false;
  if (suffix) {
    const room = HEADER_MSG_MAX - suffix.length - 3;
    if (base.length > room) { truncated = true; full = base.slice(0, Math.max(0, room)) + "… · " + suffix; }
    else { full = base ? base + " · " + suffix : suffix; }
  } else if (base.length > HEADER_MSG_MAX) {
    truncated = true;
    full = base.slice(0, HEADER_MSG_MAX) + "…";
  } else {
    full = base;
  }
  // Пишем только при реальном изменении — иначе наблюдатель зациклится сам на себе.
  if (cur !== full) el.textContent = full;
  _statusRendered = full;
  if (truncated && base) el.dataset.tip = base;
  else if (el.dataset.tip) delete el.dataset.tip;
  return el;
}
function setStatus(text, opts) {
  const el = statusEl();
  if (!el) return null;
  _statusBase = String(text == null ? "" : text);
  el.textContent = _statusBase;
  el.classList.toggle("error", !!(opts && opts.error));
  return normalizeStatus();
}
function clearStatus() {
  const el = statusEl();
  if (!el) return;
  _pagerInfo = "";
  _statusBase = null;
  _statusRendered = null;
  el.textContent = "";
  delete el.dataset.tip;
  el.classList.remove("error");
}
// Писатели работают и через statusEl(), и прямыми msg.textContent = … —
// наблюдатель уравнивает обрезку и подсказку для обоих способов.
function initStatusWatch() {
  const el = statusEl();
  if (!el || typeof MutationObserver === "undefined") return;
  new MutationObserver(normalizeStatus).observe(el, {
    childList: true, characterData: true, subtree: true,
  });
}
// Почему в разделе пусто. Раньше текст был зашит в JS («период с данными:
// 2026-02-21 … 2026-08-30») и не зависел ни от окна, ни от базы — при смене
// периодов он продолжал называть одни и те же даты. Теперь API отдаёт факты:
// запрошенное окно (window) и реальное покрытие таблицы (detail_range).
function emptyPeriodReason(data, what, hint) {
  const w = data.window || {};
  const win = w.date_from && w.date_to ? w.date_from + " … " + w.date_to : "";
  const r = data.detail_range || {};
  const cover = r.date_from && r.date_to ? r.date_from + " … " + r.date_to : "";
  const tail = hint ? " " + hint : "";
  if (!r.rows || !cover) return "Пусто: " + what + " в базе нет" + tail;
  if (!win) return "Нет данных: " + what + ". Укажите период в шапке и нажмите «Применить».";
  return "Нет данных: " + what + " за " + win + " · в базе покрыто " + cover + "." + tail;
}
function ozEmptyReason(data) {
  return emptyPeriodReason(data, "детализации продаж Ozon",
    "Обновите детализацию: «Обновить базу» → OZON API ▸ Детализация продаж.");
}
// T-69: «0 строк» при двух фильтрах — это чаще всего пустое пересечение
// поиска по строке и списка «Артикулы ▾», а не «нет данных за период».
// Сервер складывает их через «И», поэтому называем оба условия и то, какое
// из них не нашло ничего — иначе пустая таблица выглядит как сбой загрузки.
function artsEmptyReason(like, info) {
  const q = String(like || "").trim();
  const tokens = Number((info && info.tokens) || 0);
  const matched = Number((info && info.matched) || 0);
  if (!q && !tokens) return "";
  const parts = [];
  if (q) parts.push("поиск «" + q + "»");
  if (tokens) parts.push("список «Артикулы» (" + fmt(matched) + " из " + fmt(tokens) + ")");
  let why;
  if (tokens && !matched) {
    why = " — ни одно значение списка не совпало с артикулами в базе";
  } else if (q && tokens) {
    why = " — пересечение пусто";
  } else if (q) {
    why = " — ничего не найдено";
  } else {
    why = " — по этому списку строк нет";
  }
  return "0 строк: " + parts.join(" + ") + why;
}
// Период, который реально анализирует раздел: даты из шапки. Отдельных полей
// «С/По» внутри панелей больше нет — иначе «Применить» менял шапку, а раздел
// продолжал считать по своему старому периоду (такое было в размещении, начислениях
// и движении средств Ozon).
function paneDates() {
  const f = filters();
  return { date_from: f.date_from || "", date_to: f.date_to || "" };
}

let _hdrTipEl = null, _hdrTipTimer = null, _hdrTipNode = null, _hdrTipHideTimer = null;
// Подсказки не должны мешать: показываем только если курсор задержался на
// элементе (дольше этой паузы), а клик по элементу подсказку сразу закрывает.
const HDR_TIP_SHOW_DELAY_MS = 1000;
// Подсказка должна давать себя прочитать и скопировать: не прячем её сразу,
// как только курсор сошёл с заголовка, — даём время доехать до самой подсказки
// (она ниже заголовка) и выделить текст внутри неё.
function _hdrTipInside(el) {
  return !!(_hdrTipEl && el && (el === _hdrTipEl || _hdrTipEl.contains(el)));
}
function _hdrTipHasSelection() {
  try {
    const sel = window.getSelection && window.getSelection();
    return !!(sel && !sel.isCollapsed && _hdrTipEl &&
      (sel.anchorNode === _hdrTipEl || _hdrTipEl.contains(sel.anchorNode)));
  } catch (e) {
    return false;
  }
}
function _cancelHdrTipHide() {
  clearTimeout(_hdrTipHideTimer);
  _hdrTipHideTimer = null;
}
function _scheduleHdrTipHide() {
  if (_hdrTipHasSelection()) return; // выделяют текст — не мешаем
  _cancelHdrTipHide();
  _hdrTipHideTimer = setTimeout(hideHeaderTip, 250);
}
// Единый вид подсказок: у кнопок/селекторов текст живёт в атрибуте title.
// При наведении временно переносим его в data-tip (иначе браузер показал бы
// ещё и свою «жёлтую» подсказку), а при скрытии возвращаем title обратно.
function _tipNodeFor(el) {
  if (!el || !el.closest) return null;
  const n = el.closest("[data-tip]");
  if (n) return n;
  const t = el.closest("[title]");
  if (!t) return null;
  const txt = t.getAttribute("title") || "";
  if (!txt.trim()) return null;
  t.dataset.tip = txt;
  t.dataset.tipFromTitle = "1";
  t.removeAttribute("title");
  return t;
}
function _restoreTipTitle(n) {
  if (!n || !n.dataset || n.dataset.tipFromTitle !== "1") return;
  if (!n.hasAttribute("title")) n.setAttribute("title", n.dataset.tip || "");
  delete n.dataset.tip;
  delete n.dataset.tipFromTitle;
}
function _placeHdrTip(n) {
  if (!_hdrTipEl || !n) return;
  const r = n.getBoundingClientRect();
  const iw = _hdrTipEl.offsetWidth || 360;
  const ih = _hdrTipEl.offsetHeight || 40;
  let x = r.left + r.width / 2 - iw / 2;
  x = Math.max(8, Math.min(x, window.innerWidth - iw - 8));
  // Default below. Flip above only when below doesn't fit and above does (or has more room).
  let y = r.bottom + 4;
  const spaceBelow = window.innerHeight - r.bottom - 8;
  const spaceAbove = r.top - 8;
  if (spaceBelow < ih + 4 && spaceAbove > spaceBelow) {
    y = r.top - ih - 6;
  }
  y = Math.max(8, Math.min(y, window.innerHeight - ih - 8));
  _hdrTipEl.style.left = x + "px";
  _hdrTipEl.style.top = y + "px";
}

function initTipFlip() {
  const SEL = ".tip, .reason-cell";
  function place(el) {
    if (!el) return;
    const r = el.getBoundingClientRect();
    const tip = el.querySelector(".tip-text");
    if (!tip) { el.classList.remove("tip-below"); return; }
    // tip is hidden (opacity 0) but laid out; use its offsetHeight
    const ih = tip.offsetHeight || 120;
    const spaceAbove = r.top - 8;
    const spaceBelow = window.innerHeight - r.bottom - 8;
    // Default is above. Flip below when there isn't enough room above but there is below (or below has more room).
    const needsBelow = spaceAbove < ih + 12 && spaceBelow > spaceAbove;
    el.classList.toggle("tip-below", needsBelow);
  }
  document.addEventListener("mouseover", (ev) => {
    const el = ev.target && ev.target.closest ? ev.target.closest(SEL) : null;
    if (el) place(el);
  });
  document.addEventListener("focusin", (ev) => {
    const el = ev.target && ev.target.closest ? ev.target.closest(SEL) : null;
    if (el) place(el);
  });
}

function initHeaderTip() {
  document.addEventListener("mouseover", (ev) => {
    if (_hdrTipInside(ev.target)) { _cancelHdrTipHide(); return; }
    const n = _tipNodeFor(ev.target);
    if (!n) {
      if (_hdrTipNode) _scheduleHdrTipHide();
      return;
    }
    _cancelHdrTipHide();
    if (_hdrTipNode === n) return;
    _restoreTipTitle(_hdrTipNode);
    _hdrTipNode = n;
    clearTimeout(_hdrTipTimer);
    const txt = n.dataset.tip || "";
    if (!txt.trim()) return;
    _hdrTipTimer = setTimeout(() => {
      if (!_hdrTipEl) {
        _hdrTipEl = document.createElement("div");
        _hdrTipEl.id = "hdrTip";
        document.body.appendChild(_hdrTipEl);
        _hdrTipEl.addEventListener("mouseover", _cancelHdrTipHide);
        _hdrTipEl.addEventListener("mouseout", (e) => {
          if (!_hdrTipInside(e.relatedTarget)) _scheduleHdrTipHide();
        });
      }
      _hdrTipEl.textContent = txt;
      _hdrTipEl.style.display = "block";
      _placeHdrTip(n);
    }, HDR_TIP_SHOW_DELAY_MS);
  });
  document.addEventListener("mouseout", (ev) => {
    const n = _tipNodeFor(ev.target);
    if (n && n === _hdrTipNode && !_hdrTipInside(ev.relatedTarget)) {
      _scheduleHdrTipHide();
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && _hdrTipEl &&
        _hdrTipEl.style.display === "block") hideHeaderTip();
  });
  // Клик мимо подсказки (в т.ч. по самому элементу-владельцу и после выделения
  // текста) закрывает её — подсказка не должна висеть поверх интерфейса.
  document.addEventListener("mousedown", (ev) => {
    if (!_hdrTipNode || _hdrTipInside(ev.target)) return;
    hideHeaderTip();
  });
  document.addEventListener("scroll", () => hideHeaderTip(), true);
  window.addEventListener("resize", () => hideHeaderTip());
}
function hideHeaderTip() {
  clearTimeout(_hdrTipTimer);
  _cancelHdrTipHide();
  _restoreTipTitle(_hdrTipNode);
  _hdrTipNode = null;
  if (_hdrTipEl) _hdrTipEl.style.display = "none";
}

async function loadTab(name) {
  const f = filters();
  await busyRun(() => loadTabInner(name, f));
}

// Ошибка загрузки вкладки — в статус шапки с классом error. Раньше в catch
// оставался только console.error: пользователь видел пустую/старую таблицу
// без единого объяснения.
function showLoadError(err) {
  const detail = err && err.message ? err.message : String(err);
  setStatus("Ошибка загрузки: " + detail, { error: true });
}

async function loadTabInner(name, f) {

  // Статус общий для всех разделов — гасим при каждом переключении вкладки,
  // иначе зелёная строка предыдущего раздела остаётся висеть в новом.
  clearStatus();
  try {
    if (name === "dashboard") await renderDashboard(qs(f));
    else if (name === "margin-funnel") {
      await renderMarginFunnel(qs({ date_from: f.date_from, date_to: f.date_to, article_like: tabLike("marginFunnelLike") || undefined, articles: funnelArtsMenu.param() || undefined, ...cmpQuery("margin-funnel"), links: cabLinksFor("wb") }));
    } else if (name === "margin-detail") {
      await renderMarginDetail(qs({ date_from: f.date_from, date_to: f.date_to, article_like: tabLike("marginDetailLike") || undefined, articles: marginArtsParam() || undefined, ...cmpQuery("margin-detail"), links: cabLinksFor("wb") }));
    } else if (name === "margin-ozon-detail") {
      await renderMarginOzonDetail(qs({ date_from: f.date_from, date_to: f.date_to, article_like: tabLike("marginOzonDetailLike") || undefined, articles: ozMarginArtsMenu.param() || undefined, ...cmpQuery("margin-ozon-detail"), links: cabLinksFor("ozon") }));
    } else if (name === "sales") await renderSales(qs(f));
    else if (name === "stocks") await renderStocks(f.marketplace);
    else if (name === "products") await renderProducts();
    else if (name === "wh-cp") await renderWhCp();
    else if (name === "wh-receipt") await renderWhDocs("receipt", "whRTable", "headerMsg", "whRDetail");
    else if (name === "wh-shipment") await renderWhShipments();
    else if (name === "wh-packing") await renderPackingTab();
    else if (name === "replenish") await renderReplenish();
    else if (name === "pricing") await renderPricing(false);
    else if (name === "wb-cards" || name === "oz-cards") await renderCards(name);
    else if (name === "wb-funnel") await renderWbFunnel();
    else if (name === "wb-stock") await renderWbStocks();
    else if (name === "wb-prices") await renderWbPrices();
    else if (name === "wb-storage") await renderWbStorage();
    else if (name === "wb-sales") await renderWbSales();
    else if (name === "wb-detail") await renderWbDetail();
    else if (name === "oz-stock") await renderOzStocks();
    else if (name === "oz-prices") await renderOzPrices();
    else if (name === "oz-realization") await renderOzSales();
    else if (name === "oz-detail") await renderOzDetail();
    else if (name === "oz-placement") await renderOzPlacement();
    else if (name === "oz-cashflow") await renderOzCashflow();
    else if (name === "oz-accrual") await renderOzAccrual();
    else if (name === "yandex") await renderYandexFiles();
    else if (name === "tickets") await renderTickets();
    else if (name === "automation-foldering") await renderAutomationFoldering();
    else if (name === "automation-names") await renderAutomationNames();
    else if (name === "automation-crop") await renderAutomationCrop();
    else if (name === "automation-faces") await renderAutomationFaces();
    else if (name === "automation-body") await renderAutomationBody();
    else if (name === "automation-barcodes") await renderAutomationBarcodes();
    else if (name === "automation-spec-transfer") await renderAutomationSpecTransfer();
  } catch (err) {
    console.error("loadTab error:", err);
    showLoadError(err);
  }
}

function setChart(id, cfg) {
  if (charts[id]) { charts[id].destroy(); }
  charts[id] = new Chart($("#" + id), cfg);
}

let dashData = null;

function dashQuery() {
  const from = $("#dashFrom") && $("#dashFrom").value
    ? $("#dashFrom").value : $("#fFrom").value;
  const to = $("#dashTo") && $("#dashTo").value
    ? $("#dashTo").value : $("#fTo").value;
  const q = { date_from: from, date_to: to, group_by: dashGroupBy };
  const mp = $("#dashMarketplace").value;
  if (mp) q.marketplace = mp;
  if ($("#dashCompare").checked) q.compare = 1;
  // Период сравнения для графиков (Сравнить ▾): compare=1 + режим/даты.
  const cmp = cmpQuery("dashboard");
  if (cmp.compare) { q.compare = 1; Object.assign(q, cmp); }
  const dim = $("#chartADim") ? $("#chartADim").value : "mp";
  const links = dim === "cab"
    ? (mp ? cabLinksFor(mp, true) : cabLinksAll(true))
    : cabLinksAll();
  if (links) q.links = links;
  return q;
}

const DASH_COLLAPSED_KEY = "dash-collapsed";
const DASH_ORDER_KEY = "dash-order";

function dashCollapsedIds() {
  try {
    return (localStorage.getItem(DASH_COLLAPSED_KEY) || "").split(",").filter(Boolean);
  } catch (e) { return []; }
}

function initDashCollapse() {
  const saved = dashCollapsedIds();
  document.querySelectorAll("[data-csec]").forEach((sec) => {
    const on = saved.includes(sec.dataset.csec);
    sec.classList.toggle("collapsed", on);
    const head = sec.querySelector(".dash-sec-title");
    if (head) head.setAttribute("aria-expanded", on ? "false" : "true");
  });
  restoreDashOrder();
}

function toggleDashSection(sec) {
  const id = sec.dataset.csec;
  const collapsed = !sec.classList.contains("collapsed");
  sec.classList.toggle("collapsed", collapsed);
  const head = sec.querySelector(".dash-sec-title");
  if (head) head.setAttribute("aria-expanded", String(!collapsed));
  let saved = dashCollapsedIds();
  if (collapsed) {
    if (!saved.includes(id)) saved.push(id);
  } else {
    saved = saved.filter((x) => x !== id);
  }
  try { localStorage.setItem(DASH_COLLAPSED_KEY, saved.join(",")); } catch (e) {}
}

function dashOrderIds() {
  try {
    return (localStorage.getItem(DASH_ORDER_KEY) || "").split(",").filter(Boolean);
  } catch (e) { return []; }
}

function saveDashOrder() {
  const order = Array.from(document.querySelectorAll("#tab-dashboard [data-csec]"))
    .map((s) => s.dataset.csec);
  try { localStorage.setItem(DASH_ORDER_KEY, order.join(",")); } catch (e) {}
}

function restoreDashOrder() {
  const want = dashOrderIds();
  if (!want.length) return;
  const pane = document.querySelector("#tab-dashboard");
  if (!pane) return;
  const secs = Array.from(pane.querySelectorAll("[data-csec]"));
  const by = {};
  secs.forEach((s) => { by[s.dataset.csec] = s; });
  let prev = document.querySelector("#tab-dashboard .dash-hero") || null;
  for (const id of want) {
    if (!by[id]) continue;
    pane.insertBefore(by[id], prev ? prev.nextSibling : pane.firstChild);
    prev = by[id];
  }
}

function initDashDrag() {
  const pane = document.querySelector("#tab-dashboard");
  if (!pane) return;
  let dragged = null;
  pane.addEventListener("dragstart", (ev) => {
    const h = ev.target.closest(".dash-drag");
    if (!h) return;
    const sec = h.closest("[data-csec]");
    if (!sec) return;
    dragged = sec;
    ev.dataTransfer.effectAllowed = "move";
    ev.dataTransfer.setData("text/plain", sec.dataset.csec || "");
    sec.classList.add("dragging");
  });
  pane.addEventListener("dragend", () => {
    if (dragged) dragged.classList.remove("dragging");
    dragged = null;
    pane.querySelectorAll("[data-csec]").forEach((s) => s.classList.remove("drag-over"));
  });
  pane.addEventListener("dragover", (ev) => {
    if (!dragged) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = "move";
    const target = ev.target.closest("[data-csec]");
    if (target && target !== dragged) target.classList.add("drag-over");
  });
  pane.addEventListener("drop", (ev) => {
    if (!dragged) return;
    ev.preventDefault();
    const target = ev.target.closest("[data-csec]");
    if (target && target !== dragged) {
      const rect = target.getBoundingClientRect();
      const before = ev.clientY < rect.top + rect.height / 2;
      pane.insertBefore(dragged, before ? target : target.nextSibling);
      saveDashOrder();
    }
    dragged.classList.remove("dragging");
    dragged = null;
    pane.querySelectorAll("[data-csec]").forEach((s) => s.classList.remove("drag-over"));
  });
}

const dashTag = (v) => (v == null || v === "")
  ? "—"
  : `<span class="tag">${String(v).split(",").map((x) => MP_LABELS[x.trim()] || x.trim()).join(" + ")}</span>`;
const dashSigned = (v) => v == null ? "—"
  : `<span class="${cls(v)}">${v > 0 ? "+" : ""}${fmtMoney(v)}</span>`;
const dashSignedPct = (v) => v == null || v === "" || isNaN(Number(v)) ? "—"
  : `<span class="${cls(v)}">${v > 0 ? "+" : ""}${fmtPct(v)}</span>`;

const dashHeaders = {
  tops: [
    { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул поставщика. Строка = артикул по всем выбранным МП сразу: если товар продавался и на WB, и на Ozon, будет одна строка."},
    { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование из каталога товаров; если оно пустое — берётся из строки детализации продаж."},
    { k: "marketplace", label: "МП", num: true, render: dashTag , tip: "Список маркетплейсов, где артикул продавался в периоде. У Ozon строка — это товар, артикулы размеров свёрнуты в один."},
    { k: "sells", label: "Продано, шт", num: true, render: cellFmts.int , tip: "Количество проданных за период за вычетом возвратов (нетто) — одинаково для WB и Ozon."},
    { k: "revenue", label: "Выручка", num: true, render: cellFmts.money , tip: "Сумма реализации за период: WB — retailAmount, Ozon — цена продавца × количество; у обоих возвраты вычтены."},
    { k: "income", label: "Доход", num: true, render: cellFmts.money , tip: "К перечислению от маркетплейса. У WB это forPay, у Ozon — income: у Ozon комиссия и услуги уже вычтены, у WB нет."},
    { k: "margin", label: "Прибыль", num: true, render: cellFmts.moneyCls , tip: "Прибыль = к перечислению − расходы МП (логистика, хранение, услуги) − себестоимость × продано. Сумма по всем МП артикула."},
    { k: "margin_per_one", label: "Прибыль/шт", num: true, render: cellFmts.moneyCls , tip: "Прибыль ÷ проданное количество, ₽/шт. Если продаж не было — 0."},
    { k: "margin_pct", label: "Рентаб. продаж, %", num: true, render: cellFmts.pct , tip: "Рентабельность продаж (ROS): прибыль ÷ выручка × 100."},
    { k: "margin_roi_pct", label: "Рентаб. затрат, %", num: true, render: cellFmts.pct , tip: "Рентабельность затрат (ROI): прибыль ÷ (выручка − прибыль) × 100 — сколько прибыли на каждый вложенный рубль."},
  ],
  price: [
    { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул поставщика. Сравниваются только те артикулы, которые продавались и в текущем, и в предыдущем окне."},
    { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование товара из детализации текущего периода."},
    { k: "avg", label: "Цена сейчас, ₽", num: true, render: cellFmts.money2 , tip: "Средняя цена продажи за текущее окно: сумма реализации ÷ количество проданных. У Ozon считается по базовому артикулу товара."},
    { k: "avg_prev", label: "Цена прош. пер., ₽", num: true, render: cellFmts.money2 , tip: "Та же средняя цена, но за предыдущее окно той же длительности."},
    { k: "delta_ru", label: "Δ, ₽", num: true, render: dashSigned , tip: "Текущая средняя цена минус прошлая, ₽. Плюс — подорожал, минус — подешевел."},
    { k: "delta_pct", label: "Δ, %", num: true, render: dashSignedPct , tip: "Изменение цены к прошлому окну в процентах. По этой величине формируются оба топа: подорожавшие и подешевевшие."},
    { k: "margin", label: "Прибыль", num: true, render: cellFmts.moneyCls , tip: "Прибыль артикула за текущий период из детализации: показывает, что даёт новая цена. Пусто, если артикула нет в сводке."},
  ],
  prefix: [
    { k: "prefix", label: "Группа", render: cellFmts.text , tip: "Группа товаров по выбранному признаку: префиксы артикулов (SHK→SH, SOHO-FRNT отдельно от SOHO), поставщик, ценовой сегмент, рентабельность, ABC по выручке или маркетплейс. Признак меняется селектором «Прибыльность по группам»."},
    { k: "sample", label: "Артикулы (примеры)", render: cellFmts.text , tip: "До пяти артикулов группы с наибольшей выручкой — чтобы понять, какие именно товары в неё попали."},
    { k: "articles", label: "Товаров", num: true, render: cellFmts.int , tip: "Сколько артикулов попало в группу. Товары без продаж в периоде в подсчёт не идут."},
    { k: "sells", label: "Продано, шт", num: true, render: cellFmts.int , tip: "Сумма проданных единиц (нетто, минус возвраты) по всем артикулам группы за период."},
    { k: "revenue", label: "Выручка", num: true, render: cellFmts.money , tip: "Сумма реализации по артикулам группы за период."},
    { k: "income", label: "Доход", num: true, render: cellFmts.money , tip: "Сумма «к перечислению» по артикулам группы."},
    { k: "margin", label: "Прибыль", num: true, render: cellFmts.moneyCls , tip: "Суммарная прибыль группы. Группы отсортированы по ней по убыванию."},
    { k: "margin_per_one", label: "Прибыль/шт", num: true, render: cellFmts.moneyCls , tip: "Прибыль группы ÷ проданное количество, ₽/шт."},
    { k: "margin_pct", label: "Рентаб. продаж, %", num: true, render: cellFmts.pct , tip: "Рентабельность продаж группы: прибыль ÷ выручка × 100."},
    { k: "margin_roi_pct", label: "Рентаб. затрат, %", num: true, render: cellFmts.pct , tip: "Рентабельность затрат группы: прибыль ÷ (выручка − прибыль) × 100."},
  ],
};

function dashTotals(rows, meta) {
  if (!rows || !rows.length) return null;
  const sum = (k) => rows.reduce((a, r) => a + (Number(r[k]) || 0), 0);
  const sells = sum("sells");
  const income = sum("income");
  const margin = sum("margin");
  const revenue = sum("revenue");
  const t = {
    sells,
    returns_qty: sum("returns_qty"),
    revenue,
    income,
    margin,
    articles: sum("articles"),
    margin_per_one: sells ? { avg: margin / sells } : null,
    margin_pct: revenue ? { avg: margin / revenue * 100 } : null,
    margin_roi_pct: (revenue - margin) > 0 ? { avg: margin / (revenue - margin) * 100 } : null,
  };
  Object.keys(t).forEach((k) => { if (t[k] == null) delete t[k]; });
  // T-105: прошлый период в «Итого» — суммы по строкам и те же средние, что
  // и для текущего периода (прибыль/шт, ROS, ROI считаются из сумм строк).
  const cols = (meta && meta.columns) || [];
  if (cols.length) {
    const cmpSum = (k) => rows.reduce((a, r) => a + (cmpInlineNum(r["cmp1_" + k]) || 0), 0);
    for (const c of cols) {
      if (c.k !== "cmp1_margin" && c.k !== "cmp1_revenue" && c.k !== "cmp1_sells") {
        if (c.totals !== "avg") {
          const v = rows.reduce((a, r) => {
            const n = cmpInlineNum(r[c.k]);
            return n == null ? a : a + n;
          }, 0);
          t[c.k] = v;
        }
      }
    }
    const pSells = cmpSum("sells");
    const pRevenue = cmpSum("revenue");
    const pMargin = cmpSum("margin");
    const hasCol = (k) => cols.some((c) => c.k === k);
    if (hasCol("cmp1_margin_per_one")) {
      t.cmp1_margin_per_one = pSells ? { avg: pMargin / pSells } : null;
    }
    if (hasCol("cmp1_margin_pct")) {
      t.cmp1_margin_pct = pRevenue ? { avg: pMargin / pRevenue * 100 } : null;
    }
    if (hasCol("cmp1_margin_roi_pct")) {
      t.cmp1_margin_roi_pct = (pRevenue - pMargin) > 0
        ? { avg: pMargin / (pRevenue - pMargin) * 100 } : null;
    }
    Object.keys(t).forEach((k) => { if (t[k] == null) delete t[k]; });
  }
  return t;
}

function paintDashColviewTable(containerId, baseHeaders, rows, count, tab, showTotals, cmpMeta) {
  let headers = colViewHeaders(tab, baseHeaders);
  // Метаданные сравнения есть только при включённом «Сравнить»: вторая
  // строка ячейки (значение прошлого периода) и треугольник рисуются тем же
  // кодом, что в «Детализации Продаж WB» (T-75/T-105).
  if (cmpMeta) headers = cmpInlineHeaders(headers, cmpMeta);
  const footers = showTotals === false ? null : dashTotals(rows, cmpMeta);
  pagedTable($("#" + containerId), headers, rows, footers, null, colViewPinKeys(tab));
  const cnt = $("#" + containerId + "Count");
  if (cnt) cnt.textContent = count ? "· " + fmt(count) : "";
}

// Пояснения к KPI-карточкам дашборда (общие для WB и Ozon). Показываются
// по наведению на «?» рядом с подписью. Базы расчёта — как в _kpi_row.
const KPI_HELP = {
  revenue: "Выручка (₽) — сумма реализации за период: WB — retailAmount, "
    + "Ozon — цена продавца × количество; у обоих возвраты вычтены. Это оборот, "
    + "а не деньги «на руки».",
  income: "Доход (₽) — «к перечислению» от маркетплейса. У WB это forPay — "
    + "комиссия ещё НЕ вычтена; у Ozon — income, где комиссия и услуги уже вычтены. "
    + "Не путать с выручкой.",
  margin: "Прибыль (₽) — что осталось после расходов МП и себестоимости: "
    + "Доход − логистика − хранение − прочие услуги − себестоимость × продано.",
  margin_gross: "Маржа до себестоимости (₽) — Доход за вычетом расходов маркетплейса "
    + "(логистика, хранение, услуги), но ещё БЕЗ себестоимости товара. Показывает, "
    + "сколько даёт торговля до закупки.",
  margin_pct: "Рентабельность продаж (ROS, %) = Прибыль ÷ Выручка × 100: сколько копеек "
    + "прибыли с каждого рубля оборота. Единая база (выручка) во всех разделах.",
  margin_roi_pct: "Рентабельность затрат (ROI, %) = Прибыль ÷ Затраты × 100, где затраты — "
    + "всё вложенное: себестоимость проданного + расходы МП (= Выручка − Прибыль). "
    + "Сколько прибыли на каждый вложенный рубль.",
  margin_per_one: "Прибыль на единицу (₽/шт) = Прибыль ÷ проданное количество. "
    + "Средний заработок с одной проданной штуки.",
  sells: "Продано, шт — нетто: проданное количество за вычетом возвратов (у WB и Ozon "
    + "считается одинаково). Возвраты показаны отдельной строкой.",
  returns_qty: "Возвраты, шт — вернувшиеся единицы за период. В скобках доля возвратов = "
    + "возвраты ÷ (продано + возвраты) × 100.",
  articles: "Товаров — число уникальных артикулов (nmId) с продажами в периоде.",
  quantity_full: "Остаток, шт — товар на складах маркетплейса по последнему срезу "
    + "стоков на конец периода (quantityFull).",
  in_way: "В пути, шт — количество в поставке, ещё не принятое на склад, "
    + "по последнему срезу.",
  value: "Оценка остатка, ₽ — себестоимость × количество на складе. Товары без "
    + "себестоимости в сумму не входят.",
  date: "Срез — дата последнего среза стоков, по которому взяты цифры.",
  avg_cost: "Средняя себестоимость, ₽/шт = оценка остатка ÷ остаток на складе. "
    + "Считается только по товарам с известной себестоимостью.",
  in_way_value: "Оценка в пути, ₽ = средняя себестоимость × количество в поставке. "
    + "Сколько денег «заморожено» в ещё не принятом товаре.",
  value_unknown: "Без себестоимости, арт. — артикулы в срезе, для которых в "
    + "каталоге не заполнена себестоимость: их стоимость в оценке не учтена.",
  empty_articles: "Нулевой остаток, арт. — артикулы, у которых на складе 0 шт "
    + "(товар закончился или ещё не принят).",
  sold: "Продано за период, шт — нетто-продажи по маркетплейсу за выбранное окно. "
    + "База для расчёта запаса в днях.",
  coverage_days: "Запас, дней = остаток ÷ средние продажи в день за окно. "
    + "Сколько дней хватит текущего склада при том же темпе продаж.",
  snapshot_age_days: "Возраст среза, дней — сколько дней прошло от даты среза "
    + "стоков до конца выбранного периода. Больше 1–2 дней — данные устарели.",
};

function kpiHelpTip(key, lbl) {
  const text = key && KPI_HELP[key];
  if (!text) return "";
  return `<span class="tip" tabindex="0" role="tooltip" aria-label="Пояснение: ${escapeHtml(lbl)}">?`
    + `<span class="tip-text">${text}</span></span>`;
}

function paintDashKpis(k) {
  const showCompare = $("#dashCompare").checked && k.compare;
  const cards = [k.total, ...k.per_mp];
  $("#dashKpis").innerHTML = cards.map((c) => {
    const mpc = c.marketplace || "";
    const label = c.owner || (mpc ? MP_LABELS[mpc] : "Итого");
    const ret = c.returns_qty || 0;
    const retRate = (ret + (c.sells || 0)) > 0
      ? Math.round(ret / (ret + (c.sells || 0)) * 1000) / 10 : 0;
    const cell = (lbl, val, extraCls, valCls, key) => `
      <div class="kpi-cell">
        <div class="kpi-label">${lbl}${kpiHelpTip(key, lbl)}</div>
        <div class="kpi-val ${extraCls || ""} ${valCls || ""}">${val}</div>
      </div>`;
    let html = `
      <div class="kpi-card ${mpc}" ${mpc ? `style="border-left-color:${MP_COLORS[mpc]}"` : ""}>
        <div class="kpi-card-title">${label}</div>
        <div class="kpi-card-grid">
          ${cell("Выручка", fmtMoney(c.revenue), "", "", "revenue")}
          ${cell("Доход", fmtMoney(c.income), "", "", "income")}
          ${cell("Прибыль", fmtMoney(c.margin), cls(c.margin), "", "margin")}
          ${cell("Рентабельность продаж", fmtPct(c.margin_pct), cls(c.margin_pct), "", "margin_pct")}
          ${cell("Рентабельность затрат", fmtPct(c.margin_roi_pct), cls(c.margin_roi_pct), "", "margin_roi_pct")}
          ${cell("Маржа до себестоимости", fmtMoney(c.margin_gross != null ? c.margin_gross : 0), "", "", "margin_gross")}
          ${cell("Прибыль / шт", fmtMoney(c.margin_per_one), cls(c.margin_per_one), "small", "margin_per_one")}
          ${cell("Продано, шт", fmt(c.sells), "", "", "sells")}
          ${cell("Возвраты", ret ? `${fmt(ret)} (${fmtPct(retRate)})` : "0", "", "", "returns_qty")}
          ${cell("Товаров", fmt(c.articles), "", "", "articles")}
        </div>`;
    if (showCompare && !mpc) {
      const cmp = k.compare;
      html += `<div class="kpi-delta">
        <span class="kpi-delta-label">Δ к прошл. периоду</span>
        <span class="kvalue ${cls(cmp.delta_ru)}">${dashSigned(cmp.delta_ru)}</span>
        <span class="kvalue ${cls(cmp.delta_pct)}">${cmp.delta_pct == null ? "" : "(" + (cmp.delta_pct > 0 ? "+" : "") + fmtPct(cmp.delta_pct) + ")"}</span>
      </div>`;
    }
    return html + `</div>`;
  }).join("");
}

const DASH_METRICS = {
  revenue: { label: "Выручка", color: "#3b6cff" },
  income: { label: "Доход", color: "#1fae64" },
  profit: { label: "Прибыль", color: "#d18f00" },
};

// График А «Показатели»: разрез × показатель. Списки расширяемы — новые
// опции добавляются этим словарям, ничего в коде рендера менять не нужно.
const DASH_A_METRICS = {
  income: { label: "Доход", color: "#1fae64" },
  margin: { label: "Прибыль", color: "#6f4bff" },
  margin_gross: { label: "Маржа до себестоимости", color: "#d18f00" },
};

const DASH_PREFIX_COLORS = [
  "#6f4bff", "#3b6cff", "#1fae64", "#d18f00", "#e05cb6", "#00a5b8",
  "#8a5a2b", "#7f7f7f", "#b59a3e", "#e05252", "#2e7d32", "#1565c0",
];

const DASH_CAB_COLORS = [
  "#6f4bff", "#1fae64", "#d18f00", "#3b6cff", "#e05cb6", "#00a5b8",
  "#e05252", "#2e7d32", "#8a5a2b", "#1565c0", "#b59a3e", "#7f7f7f",
];

function dashCabColor(owner, owners) {
  const i = owners.indexOf(owner);
  return DASH_CAB_COLORS[(i < 0 ? 0 : i) % DASH_CAB_COLORS.length];
}

// Прошлый период на графиках сравнения: единый приглушённый серый.
const DASH_PREV_COLOR = "rgba(120, 120, 120, 0.55)";

// Признаки группировки товаров: общий выбор для таблицы «Прибыльность по
// группам» и графика «Показатели → По группам товаров».
const DASH_GROUPINGS = {
  prefix: "Группы артикулов",
  supplier: "Поставщик",
  price: "Ценовой сегмент",
  margin: "Рентабельность",
  abc: "ABC по выручке",
  xyz: "XYZ по стабильности спроса",
  marketplace: "Маркетплейс",
};
const DASH_GROUP_KEY = "dash-group-by";
let dashGroupBy = "prefix";

function dashChartA() {
  const dim = $("#chartADim") ? $("#chartADim").value : "mp";
  const metric = $("#chartAMetric") ? $("#chartAMetric").value : "income";
  const m = DASH_A_METRICS[metric] || DASH_A_METRICS.income;
  if (dim === "prefix") {
    const rows = (dashData && dashData.prefixes
      ? dashData.prefixes.rows : []).slice()
      .sort((a, b) => (Number(b[metric]) || 0) - (Number(a[metric]) || 0));
    const labels = rows.map((r) => (r.articles
      ? `${r.prefix} · ${r.articles} тов.` : r.prefix));
    const values = rows.map((r) => r[metric] || 0);
    const colors = rows.map((_, i) =>
      DASH_PREFIX_COLORS[i % DASH_PREFIX_COLORS.length]);
    return { labels, values, colors, m, groups: rows, horizontal: true };
  }
  if (dim === "cab") {
    const allRows = dashData && dashData.kpis ? dashData.kpis.per_mp : [];
    const rows = allRows.filter((x) => x.owner).slice()
      .sort((a, b) => (Number(b[metric]) || 0) - (Number(a[metric]) || 0));
    const owners = Array.from(new Set(rows.map((x) => x.owner)))
      .sort((a, b) => String(a).localeCompare(String(b), "ru"));
    const labels = rows.map((x) => x.owner);
    const values = rows.map((x) => x[metric] || 0);
    const colors = rows.map((x) => dashCabColor(x.owner, owners));
    const prevRows = ((dashData && dashData.per_marketplace_prev) || [])
      .filter((x) => x.owner);
    const prevByKey = new Map(prevRows.map((x) =>
      [(x.owner || "") + "|" + (x.marketplace || ""), x]));
    const prevValues = rows.map((x) => {
      const k = (x.owner || "") + "|" + (x.marketplace || "");
      return prevByKey.has(k) ? (prevByKey.get(k)[metric] || 0) : null;
    });
    const prevColors = rows.map((x) =>
      dashPrevColor(dashCabColor(x.owner, owners)));
    return { labels, values, colors, prevValues, prevColors,
             hasPrev: rows.length > 0 && prevRows.length > 0,
             m, empty: rows.length === 0, horizontal: true };
  }
  const rows = dashData && dashData.kpis ? dashData.kpis.per_mp : [];
  const labels = rows.map((x) => x.owner || MP_LABELS[x.marketplace] || x.marketplace);
  const values = rows.map((x) => x[metric] || 0);
  const colors = rows.map((x) => MP_COLORS[x.marketplace] || "#999");
  // Прошлый период — те же МП (матч по owner+marketplace), нет данных → null.
  const prevRows = (dashData && dashData.per_marketplace_prev) || [];
  const prevByKey = new Map(prevRows.map((x) =>
    [(x.owner || "") + "|" + (x.marketplace || ""), x]));
  const prevValues = rows.map((x) => {
    const k = (x.owner || "") + "|" + (x.marketplace || "");
    return prevByKey.has(k) ? (prevByKey.get(k)[metric] || 0) : null;
  });
  const prevColors = rows.map((x) => dashPrevColor(MP_COLORS[x.marketplace] || "#999"));
  return { labels, values, colors, prevValues, prevColors,
           hasPrev: prevRows.length > 0, m };
}

// #rrggbb → rgba(r,g,b,a); при некорректном вводе возвращает fallback.
function dashRgba(hex, alpha, fallback) {
  const h = String(hex || "").replace("#", "");
  if (h.length !== 6 || !/^[0-9a-fA-F]{6}$/.test(h)) return fallback;
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

// Приглушает цвет текущего периода для парного столбца «прошлый период».
function dashPrevColor(hex) {
  return dashRgba(hex, 0.45, DASH_PREV_COLOR);
}

function paintDashChartA() {
  const a = dashChartA();
  const horizontal = a.horizontal || a.labels.length > 6;
  const datasets = [{
    label: a.m.label,
    data: a.values,
    backgroundColor: a.colors,
    maxBarThickness: 56,
  }];
  if (a.hasPrev) {
    datasets.push({
      label: "Пред. период",
      data: a.prevValues,
      backgroundColor: a.prevColors,
      maxBarThickness: 56,
    });
  }
  setChart("chartMpIncome", {
    type: "bar",
    data: { labels: a.labels, datasets: datasets },
    options: chartOpts(a, horizontal),
  });
  const cap = $("#dashChartACap");
  const dim = $("#chartADim") ? $("#chartADim").value : "mp";
  if (cap) cap.textContent = a.m.label + (
    dim === "prefix" ? " по группам · " + (DASH_GROUPINGS[dashGroupBy] || "")
      : dim === "cab" ? " по связкам"
        : " по маркетплейсам");
}

function chartOpts(a, horizontal) {
  const groupAt = (items) => {
    const g = a.groups && items && items[0]
      ? a.groups[items[0].dataIndex] : null;
    return g || null;
  };
  const opts = {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { display: !!a.hasPrev },
      tooltip: {
        callbacks: {
          title: (items) => {
            const g = groupAt(items);
            return g ? "Группа: " + g.prefix : (items[0] ? items[0].label : "");
          },
          label: (ctx) => {
            const v = horizontal ? ctx.parsed.x : ctx.parsed.y;
            return `${a.m.label}: ${fmtMoney(v || 0)}`;
          },
          afterLabel: (ctx) => {
            const g = a.groups && a.groups[ctx.dataIndex];
            if (!g) return "";
            const parts = [];
            if (g.articles != null) parts.push("Товаров: " + g.articles);
            if (g.revenue != null) parts.push("Выручка: " + fmtMoney(g.revenue));
            parts.push("Прибыль: " + fmtMoney(g.margin || 0));
            if (g.sample) parts.push("Например: " + g.sample);
            return parts;
          },
        },
      },
    },
    scales: {
      x: { ticks: { autoSkip: false, maxRotation: horizontal ? 0 : 45 } },
      y: { ticks: { callback: (v) => fmtMoney(v) } },
    },
  };
  if (horizontal) {
    opts.indexAxis = "y";
    opts.scales.y.ticks.callback = undefined;
    opts.scales.x.ticks.callback = (v) => fmtMoney(v);
  }
  return opts;
}

function paintDashDailyChart(d) {
  const metric = $("#chartMetric") ? $("#chartMetric").value : "income";
  const gran = $("#chartGran") ? $("#chartGran").value : "week";
  const chartType = $("#chartType") ? $("#chartType").value : "area";
  const m = DASH_METRICS[metric] || DASH_METRICS.revenue;
  const rows = bucketDaily(d.daily, gran);
  const data = rows.map((x) => x[metric] || 0);
  // Вид графика: столбцы / прямая линия / кривая (сглаженная) / область (кривая с заливкой).
  const isLine = chartType === "line" || chartType === "smooth" || chartType === "area";
  const tension = chartType === "smooth" || chartType === "area" ? 0.35 : 0;
  const fill = chartType === "area";
  const cjsType = isLine ? "line" : "bar";
  const datasets = [];
  const ds = isLine
    ? { label: m.label, data, borderColor: m.color,
        backgroundColor: fill ? dashRgba(m.color, 0.25, m.color) : m.color,
        fill, tension, pointRadius: 2, borderWidth: 2 }
    : { label: m.label, data, backgroundColor: m.color, maxBarThickness: 32 };
  datasets.push(ds);
  // Прошлый период — наложением по индексу бакета (day N ↔ day N): обрезаем
  // прошлый ряд до длины текущего, чтобы столбцы/точки сравнивались 1:1.
  const prevRows = bucketDaily(d.daily_prev || [], gran);
  const hasPrev = prevRows.length > 0;
  if (hasPrev) {
    const prevData = rows.map((_, i) => prevRows[i] ? (prevRows[i][metric] || 0) : null);
    const pc = DASH_PREV_COLOR;
    datasets.push(isLine
      ? { label: "Пред. период", data: prevData, borderColor: pc, backgroundColor: pc,
          borderDash: [5, 4], fill: false, tension, pointRadius: 2, borderWidth: 2 }
      : { label: "Пред. период", data: prevData, backgroundColor: pc, maxBarThickness: 32 });
  }
  setChart("chartDaily", {
    type: cjsType,
    data: { labels: rows.map((r) => dashBucketLabel(r.date, gran)), datasets: datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: hasPrev } },
      scales: {
        x: { ticks: { maxTicksLimit: 14 } },
        y: { ticks: { callback: (v) => fmtMoney(v) } },
      },
      // Для area/smooth линии кривизна/заливка уже в dataset.
    },
  });
}

function dashWeekKey(dateStr) {
  const d = new Date(dateStr + "T00:00:00");
  const day = (d.getDay() + 6) % 7;
  const m = new Date(d);
  m.setDate(d.getDate() - day);
  return m.getFullYear() + "-" + String(m.getMonth() + 1).padStart(2, "0")
    + "-" + String(m.getDate()).padStart(2, "0");
}

function dashBucketLabel(key, gran) {
  const p = key.split("-");
  if (gran === "month") return p[1] + "." + p[0];
  return Number(p[2]) + "." + p[1];
}

function bucketDaily(rows, gran) {
  if (gran === "day") return rows;
  const map = new Map();
  for (const r of rows) {
    const key = gran === "week" ? dashWeekKey(r.date) : r.date.slice(0, 7);
    const b = map.get(key) || { date: key, revenue: 0, income: 0, sells: 0, profit: 0 };
    b.revenue += r.revenue;
    b.income += r.income;
    b.sells += r.sells;
    b.profit += r.profit;
    map.set(key, b);
  }
  return Array.from(map.values())
    .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
}

function paintDashCharts(d) {
  paintDashChartA();
  paintDashDailyChart(d);
  paintDashCompareCaption(d);
}

// Сумма показателя по ряду за весь период (для итогов в подписи графика).
function dashPeriodTotal(rows, metric) {
  return (rows || []).reduce((acc, r) => acc + (r[metric] || 0), 0);
}

// Подпись окна сравнения в заголовке «Динамика за период» (если включено)
// с итоговыми суммами текущего и предыдущего периодов.
function paintDashCompareCaption(d) {
  const cap = $("#dashChartBDailyCap");
  if (!cap) return;
  const cw = d && d.compare_window;
  const metric = $("#chartMetric") ? $("#chartMetric").value : "income";
  const m = DASH_METRICS[metric] || DASH_METRICS.income;
  let text = "Динамика за период";
  if (cw) {
    const cur = dashPeriodTotal(d.daily, metric);
    const prev = dashPeriodTotal(d.daily_prev, metric);
    text += " · сравнение с " + cw.from + "…" + cw.to
      + " · " + m.label + ": " + fmtMoney(cur) + " (было " + fmtMoney(prev) + ")";
  }
  cap.textContent = text;
}

function repaintDashCharts() {
  if (dashData) paintDashCharts(dashData);
}

function paintDashStocks(s) {
  const cell = (lbl, val, key) => `<div class="line"><span>${lbl}`
    + `${kpiHelpTip(key, lbl)}</span><span class="kvalue">${val}</span></div>`;
  const days = (v) => (v == null ? "—" : fmt(v));
  const codes = Object.keys(s);
  $("#dashStocks").innerHTML = codes.map((code) => {
    const st = s[code];
    const mpCode = st.code || code;
    const title = st.owner || MP_LABELS[mpCode] || mpCode || code;
    return `
      <div class="kpi ${code}" style="border-left-color:${MP_COLORS[mpCode] || "#999"}">
        <div class="title">${escapeHtml(title)}</div>
        <div class="lines">
          ${cell("Остаток, шт", fmt(st.quantity_full), "quantity_full")}
          ${cell("В пути, шт", fmt(st.in_way), "in_way")}
          ${cell("Оценка, ₽", fmtMoney(st.value), "value")}
          ${cell("Оценка в пути, ₽", fmtMoney(st.in_way_value), "in_way_value")}
          ${cell("Средняя себест., ₽/шт", fmtMoney(st.avg_cost), "avg_cost")}
          ${cell("Товаров", fmt(st.articles), "articles")}
          ${cell("С нулевым остатком, арт.", fmt(st.empty_articles), "empty_articles")}
          ${cell("Без себестоимости, арт.", fmt(st.value_unknown), "value_unknown")}
          ${cell("Продано за период, шт", fmt(st.sold), "sold")}
          ${cell("Запас, дней", days(st.coverage_days), "coverage_days")}
          ${cell("Возраст среза, дней", days(st.snapshot_age_days), "snapshot_age_days")}
          ${cell("Срез", st.date || "—", "date")}
        </div>
      </div>`;
  }).join("") || '<div class="empty">Остатков нет за период</div>';
}

const FRESH_HELP = "Свежесть загрузок: когда последний раз успешно обновлялся "
  + "источник. «Загружено» — строк получено от API/из файла, «в БД» — сколько "
  + "строк сохранено после обработки. «Окно» — период, за который тянулись данные.";

function paintDashFreshness(rows) {
  const esc = (v) => escapeHtml(v == null ? "" : String(v));
  $("#dashFresh").innerHTML = rows.length ? rows.map((r) => {
    const meta = [];
    if (r.rows != null) meta.push("загружено " + fmt(r.rows));
    if (r.db_rows != null) meta.push("в БД " + fmt(r.db_rows));
    if (r.window) meta.push("окно: " + r.window);
    const tip = FRESH_HELP + (r.last_success_at
      ? " Последний успех: " + r.last_success_at + "." : "");
    return `
    <div class="fresh-row" title="${esc(tip)}">
      <span class="tag ${esc(r.api)}">${esc(MP_LABELS[r.api] || r.api)}</span>
      <span class="fresh-kind">${esc(r.kind)}</span>
      <span class="fresh-time">${r.last_success_at ? esc(r.last_success_at.slice(0, 16)) : "—"}</span>
      <span class="fresh-meta">${esc(meta.join(" · "))}</span>
    </div>`;
  }).join("") : '<div class="empty">Загрузок не было</div>';
}

// ---------------------------------------------------------------- Обзор: одна
// таблица + кнопки переключения. Каждая «кнопка» — отдельный вид со своими
// колонками (свой «Вид таблицы»), но рисуется в общем контейнере #dashTable.
const DASH_TABLES = [
  { key: "profit", colview: "dash-profit", headers: "tops", totals: true },
  { key: "loss", colview: "dash-loss", headers: "tops", totals: true },
  { key: "price-up", colview: "dash-price", headers: "price", totals: false },
  { key: "price-down", colview: "dash-price", headers: "price", totals: false },
  { key: "groups", colview: "dash-prefix", headers: "prefix", totals: true },
];
const DASH_TABLE_KEY = "dash-table";
let dashTable = "profit";

function dashTableCfg(key) {
  return DASH_TABLES.find((t) => t.key === key) || DASH_TABLES[0];
}

function dashTableSource(key) {
  if (!dashData) return null;
  if (key === "profit") return dashData.tops.profit;
  if (key === "loss") return dashData.tops.loss;
  if (key === "price-up") return dashData.price.up;
  if (key === "price-down") return dashData.price.down;
  return dashData.prefixes;
}

function dashGroupByLabel() {
  return DASH_GROUPINGS[dashGroupBy] || DASH_GROUPINGS.prefix;
}

function dashMarkOwned(rows) {
  if (!cabLinksAll()) return rows || [];
  return (rows || []).map((r) => r.owner
    ? Object.assign({}, r, { name: (r.name ? r.name + " \u00b7 " : "") + r.owner })
    : r);
}

function paintDashTable() {
  if (!dashData) return;
  const cfg = dashTableCfg(dashTable);
  const src = dashTableSource(cfg.key);
  if (!src) return;
  // T-105: у «Прибыльности по группам» при включённом сравнении периодов
  // показываем значения прошлого периода второй строкой (как в детализации).
  const cmpMeta = cfg.key === "groups" ? (src.compare_meta || null) : null;
  paintDashColviewTable("dashTable", dashHeaders[cfg.headers],
    dashMarkOwned(src.rows), src.count, cfg.colview, cfg.totals, cmpMeta);
  document.querySelectorAll("#dashTableTabs [data-dashtable]").forEach((b) => {
    const on = b.dataset.dashtable === cfg.key;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
}

function setDashTable(key) {
  if (!DASH_TABLES.some((t) => t.key === key)) key = "profit";
  dashTable = key;
  try { localStorage.setItem(DASH_TABLE_KEY, key); } catch (e) { /* ignore */ }
  const c = $("#dashTable");
  if (c) c._pt = null;              // сброс страницы/сортировки/фильтров чужой таблицы
  const panel = $("#dashActiveViewPanel");
  if (panel) panel.classList.add("hidden");
  paintDashTable();
}

function initDashTabs() {
  const box = $("#dashTableTabs");
  if (!box) return;
  try {
    const saved = localStorage.getItem(DASH_TABLE_KEY);
    if (saved && DASH_TABLES.some((t) => t.key === saved)) dashTable = saved;
  } catch (e) { /* ignore */ }
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-dashtable]");
    if (b) setDashTable(b.dataset.dashtable);
  });
}

function initDashGroupBy() {
  const sel = $("#dashGroupBy");
  try {
    const saved = localStorage.getItem(DASH_GROUP_KEY);
    if (saved && DASH_GROUPINGS[saved]) dashGroupBy = saved;
  } catch (e) { /* ignore */ }
  if (!sel) return;
  sel.value = dashGroupBy;
  sel.addEventListener("change", () => {
    dashGroupBy = DASH_GROUPINGS[sel.value] ? sel.value : "prefix";
    try { localStorage.setItem(DASH_GROUP_KEY, dashGroupBy); } catch (e) { /* ignore */ }
    dashTable = "groups";
    try { localStorage.setItem(DASH_TABLE_KEY, dashTable); } catch (e) { /* ignore */ }
    const c = $("#dashTable");
    if (c) c._pt = null;
    loadTab("dashboard");
  });
}

function initDashViewMenu() {
  const btn = $("#btndashActiveView");
  const menu = $("#dashActiveViewMenu");
  if (!btn || !menu) return;
  menu.addEventListener("click", (e) => e.stopPropagation());
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const panel = $("#dashActiveViewPanel");
    if (!panel) return;
    const wasHidden = panel.classList.contains("hidden");
    for (const t of Object.keys(_COLVIEWS)) {
      const p = $("#" + viewPanelId(t));
      if (p) p.classList.add("hidden");
    }
    if (wasHidden) {
      buildColViewMenu(dashTableCfg(dashTable).colview);
      panel.classList.remove("hidden");
    }
  });
}

async function renderDashboard() {
  dashData = await api("/dashboard" + qs(dashQuery()));
  paintDashKpis(dashData.kpis);
  paintDashCharts(dashData);
  paintDashTable();
  paintDashStocks(dashData.stocks);
  paintDashFreshness(dashData.freshness);
  const exp = $("#exportDashboard");
  if (exp) exp.href = "/api/export/dashboard" + qs(dashQuery());
  await renderDashXyz();
}

// ----------------------------------------------------- ABC/XYZ-анализ
// Классы стабильности спроса (XYZ): X — стабильный, Y — умеренные колебания,
// Z — скачки, NEW — «Новинка» (мало активных месяцев в окне). Цвета классов
// одни и те же в матрице, на графиках и в легенде.
const XYZ_CLASS_COLORS = {
  X: "#2f9e44", Y: "#f0b429", Z: "#e03131", NEW: "#868e96",
};
const XYZ_CLASS_LABELS = {
  X: "X — стабильный спрос",
  Y: "Y — умеренные колебания",
  Z: "Z — скачки спроса",
  NEW: "Новинка — мало истории",
};
const XYZ_CLASS_ORDER = ["X", "Y", "Z", "NEW"];
const ABC_ROW_LABELS = {
  A: "A — первые 80 % выручки",
  B: "B — 80–95 % выручки",
  C: "C — остальное",
};
// Спрос считается по WB (помесячной детализации Ozon нет) — это видно в подписи.
const XYZ_MARKETPLACE = "WB";

function dashXyzQuery() {
  const q = dashQuery();
  // Группировка таблицы и режим сравнения периодов к XYZ-разделу отношения не имеют.
  delete q.group_by;
  delete q.compare;
  delete q.compare_mode;
  delete q.compare_from;
  delete q.compare_to;
  const sel = $("#dashXyzMinActive");
  if (sel && sel.value) {
    q.min_active_months = sel.value;
  }
  return q;
}

// Компактная сумма: 74к ₽ / 1,2 млн ₽ (в ячейках матрицы места мало).
function fmtMoneyShort(n) {
  const v = Number(n) || 0;
  const a = Math.abs(v);
  if (a >= 1e6) return (v / 1e6).toFixed(1).replace(".", ",") + " млн ₽";
  if (a >= 1e3) return Math.round(v / 1e3) + "к ₽";
  return Math.round(v) + " ₽";
}

function xyzClassShort(code) {
  return code === "NEW" ? "Новинка" : (code || "");
}

// Матрица ABC × XYZ: строки A/B/C, столбцы X/Y/Z/«Новинка». В ячейке —
// артикулов, выручка и её доля; заливка — интенсивность по выручке.
function xyzMatrixHtml(d) {
  const m = d.matrix || {};
  const cells = m.cells || [];
  const abcRows = m.abc_rows || ["A", "B", "C"];
  const xyzCols = m.xyz_cols || ["X", "Y", "Z", "NEW"];
  const byKey = {};
  cells.forEach((c) => { byKey[c.abc + "|" + c.xyz] = c; });
  const posTotal = cells.reduce((s, c) => s + Math.max(0, c.revenue || 0), 0);
  const maxRev = cells.reduce((s, c) => Math.max(s, c.revenue || 0), 0);
  const cellHtml = (c, extra, abc, xyz) => {
    const rev = c.revenue || 0;
    const share = posTotal ? Math.max(0, rev) / posTotal * 100 : 0;
    const rel = maxRev ? Math.max(0, rev) / maxRev : 0;
    const bg = rev < 0
      ? "rgba(224, 49, 49, 0.14)"
      : "rgba(13, 110, 253, " + (0.05 + 0.4 * rel).toFixed(3) + ")";
    const tip = fmt(c.articles || 0) + " арт. · выручка " + fmtMoney(rev)
      + " · прибыль " + fmtMoney(c.margin || 0)
      + (posTotal ? " · " + share.toFixed(1) + " % выручки" : "");
    const cls = "xyz-cell" + (extra || "");
    const data = abc && xyz ? ' data-abc="' + abc + '" data-xyz="' + xyz + '"' : "";
    return '<td class="' + cls + '" style="background:' + bg
      + '" title="' + tip + '"' + data + '>'
      + '<span class="xyz-cell-n">' + fmt(c.articles || 0) + "</span>"
      + '<span class="xyz-cell-r">' + fmtMoneyShort(rev) + "</span>"
      + '<span class="xyz-cell-s">' + (posTotal ? share.toFixed(1) + " %" : "—") + "</span>"
      + "</td>";
  };
  let h = '<table class="xyz-matrix"><thead><tr><th class="xyz-corner">ABC \\ XYZ</th>';
  xyzCols.forEach((x) => {
    h += '<th class="xyz-col" title="' + (XYZ_CLASS_LABELS[x] || x) + '">'
      + xyzClassShort(x) + "</th>";
  });
  h += '<th class="xyz-col">Итого</th></tr></thead><tbody>';
  abcRows.forEach((a) => {
    const rowCells = xyzCols.map((x) => byKey[a + "|" + x]
      || { articles: 0, revenue: 0, margin: 0 });
    const rowArt = rowCells.reduce((s, c) => s + (c.articles || 0), 0);
    const rowRev = rowCells.reduce((s, c) => s + (c.revenue || 0), 0);
    h += '<tr><th class="xyz-row" title="' + (ABC_ROW_LABELS[a] || a) + '">' + a + "</th>";
    rowCells.forEach((c, idx) => { h += cellHtml(c, "", a, xyzCols[idx]); });
    h += cellHtml({ articles: rowArt, revenue: rowRev, margin: 0 }, " xyz-total");
    h += "</tr>";
  });
  const totArt = cells.reduce((s, c) => s + (c.articles || 0), 0);
  const totRev = cells.reduce((s, c) => s + (c.revenue || 0), 0);
  h += '<tr class="xyz-sum"><th>Итого</th>';
  xyzCols.forEach((x) => {
    const col = cells.filter((c) => c.xyz === x);
    h += cellHtml({
      articles: col.reduce((s, c) => s + (c.articles || 0), 0),
      revenue: col.reduce((s, c) => s + (c.revenue || 0), 0),
      margin: col.reduce((s, c) => s + (c.margin || 0), 0),
    }, " xyz-total");
  });
  h += cellHtml({ articles: totArt, revenue: totRev, margin: 0 }, " xyz-total") + "</tr>";
  h += "</tbody></table>";
  return h;
}

// Свод по классам XYZ: артикулов, выручка, прибыль.
function xyzClassStats(d) {
  const by = {};
  XYZ_CLASS_ORDER.forEach((c) => { by[c] = { articles: 0, revenue: 0, margin: 0 }; });
  (d.rows || []).forEach((r) => {
    const c = by[r.xyz_class] ? r.xyz_class : "NEW";
    by[c].articles += 1;
    by[c].revenue += r.revenue || 0;
    by[c].margin += r.margin || 0;
  });
  return by;
}

// «Спрос по классам»: столбцы — сколько артикулов в каждом классе,
// в подсказке — выручка и прибыль класса.
function paintDashXyzClasses(d) {
  const by = xyzClassStats(d);
  setChart("chartXyzClasses", {
    type: "bar",
    data: {
      labels: XYZ_CLASS_ORDER.map(xyzClassShort),
      datasets: [{
        label: "Артикулов",
        data: XYZ_CLASS_ORDER.map((c) => by[c].articles),
        backgroundColor: XYZ_CLASS_ORDER.map((c) => XYZ_CLASS_COLORS[c]),
        maxBarThickness: 56,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (it) => {
              const c = XYZ_CLASS_ORDER[it.dataIndex];
              const b = by[c];
              return "Артикулов: " + fmt(b.articles)
                + " · выручка " + fmtMoney(b.revenue)
                + " · прибыль " + fmtMoney(b.margin);
            },
          },
        },
      },
      scales: {
        x: { ticks: { maxTicksLimit: 8 } },
        y: { ticks: { callback: (v) => fmt(v) } },
      },
    },
  });
}

// «Выручка по ABC»: столбцы — выручка классов A/B/C, линия — накопленная
// доля (Парето). Ось долей — справа.
function paintDashXyzAbc(d) {
  const m = d.matrix || {};
  const cells = m.cells || [];
  const abcRows = m.abc_rows || ["A", "B", "C"];
  const data = abcRows.map((a) => {
    const sub = cells.filter((c) => c.abc === a);
    return {
      abc: a,
      revenue: sub.reduce((s, c) => s + (c.revenue || 0), 0),
      articles: sub.reduce((s, c) => s + (c.articles || 0), 0),
    };
  });
  const total = data.reduce((s, x) => s + Math.max(0, x.revenue), 0);
  let acc = 0;
  const cum = data.map((x) => {
    acc += Math.max(0, x.revenue);
    return total ? Math.round(acc / total * 1000) / 10 : 0;
  });
  setChart("chartXyzAbc", {
    type: "bar",
    data: {
      labels: data.map((x) => x.abc),
      datasets: [
        {
          label: "Выручка",
          data: data.map((x) => x.revenue),
          backgroundColor: ["#e8590c", "#f0b429", "#868e96"],
          maxBarThickness: 56,
          order: 2,
        },
        {
          type: "line",
          label: "Накопленная доля, %",
          data: cum,
          borderColor: "#1c7ed6",
          backgroundColor: "#1c7ed6",
          yAxisID: "y1",
          tension: 0.2,
          pointRadius: 4,
          borderWidth: 2,
          order: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: true },
        tooltip: {
          callbacks: {
            label: (it) => {
              if (it.dataset.type === "line") return it.label + ": " + (it.parsed.y || 0) + " %";
              const x = data[it.dataIndex];
              return "Выручка: " + fmtMoney(x.revenue)
                + " · артикулов: " + fmt(x.articles);
            },
          },
        },
      },
      scales: {
        x: { ticks: { maxTicksLimit: 8 } },
        y: { ticks: { callback: (v) => fmtMoney(v) } },
        y1: { position: "right", min: 0, max: 100, ticks: { callback: (v) => v + " %" } },
      },
    },
  });
}

// «Стабильность vs объём»: X — средний месячный объём, Y — коэффициент
// вариации, цвет — класс. Новинки (мало истории) не рисуем: у них CV
// посчитан по 1–5 месяцам и точки только засоряют график.
function paintDashXyzScatter(d) {
  const rows = (d.rows || []).filter((r) => r.xyz_class && r.xyz_class !== "NEW");
  const datasets = ["X", "Y", "Z"].map((c) => ({
    label: c,
    data: rows.filter((r) => r.xyz_class === c)
      .map((r) => ({ x: r.avg_month_qty || 0, y: r.cv_pct || 0 })),
    backgroundColor: dashRgba(XYZ_CLASS_COLORS[c], 0.6, XYZ_CLASS_COLORS[c]),
    borderColor: XYZ_CLASS_COLORS[c],
    pointRadius: 3.5,
    pointHoverRadius: 6,
  })).filter((ds) => ds.data.length);
  setChart("chartXyzScatter", {
    type: "scatter",
    data: { datasets: datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: true },
        tooltip: {
          callbacks: {
            label: (it) => "Объём: " + fmtVol(it.parsed.x) + " шт/мес · CV: "
              + fmtPct(it.parsed.y),
          },
        },
      },
      scales: {
        x: {
          title: { display: true, text: "Средний объём, шт/мес" },
          ticks: { callback: (v) => fmtVol(v) },
        },
        y: {
          title: { display: true, text: "Коэффициент вариации, %" },
          ticks: { callback: (v) => v + " %" },
        },
      },
    },
  });
}

// Подпись под заголовком раздела: окно, пороги и что именно посчитано.
function dashXyzNoteText(meta) {
  const parts = [];
  if (meta.note) parts.push(meta.note);
  if (meta.window_months) {
    parts.push("Спрос — по окну " + meta.window_months + " мес (" + (meta.date_from || "")
      + " … " + (meta.date_to || "") + "), " + XYZ_MARKETPLACE + ".");
  }
  if (meta.min_active_months) {
    parts.push("Класс X/Y/Z — с " + meta.min_active_months + " активными месяцами; "
      + "пороги CV: X ≤ " + fmtPct(meta.x_cv_threshold) + ", Y ≤ "
      + fmtPct(meta.y_cv_threshold) + ".");
  }
  parts.push("Выручка и прибыль — за выбранный период, ABC — по ней.");
  return parts.join(" ");
}

async function renderDashXyz() {
  const mx = $("#dashXyzMatrix");
  if (!mx) return;
  const note = $("#dashXyzNote");
  const cnt = $("#dashXyzCount");
  let d;
  try {
    d = await api("/dashboard/xyz" + qs(dashXyzQuery()));
  } catch (err) {
    mx.innerHTML = '<div class="xyz-empty">Не удалось построить ABC/XYZ-анализ: '
      + apiErrorMessage(err) + "</div>";
    if (note) note.textContent = "";
    if (cnt) cnt.textContent = "";
    return;
  }
  const meta = d.meta || {};
  const rows = d.rows || [];
  _dashXyzData = d;
  _dashXyzRows = rows;
  if (note) note.textContent = dashXyzNoteText(meta);
  if (cnt) cnt.textContent = rows.length ? fmt(rows.length) + " арт." : "";
  if (!rows.length) {
    mx.innerHTML = '<div class="xyz-empty">Нет данных о продажах за выбранный период.</div>';
    return;
  }
  mx.innerHTML = xyzMatrixHtml(d);
  paintDashXyzClasses(d);
  paintDashXyzAbc(d);
  paintDashXyzScatter(d);
}

const marginHeaders = [
{ k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул поставщика (vendorCode) из строк детализации продаж WB. Артикулы разных размеров агрегируются в одну строку."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , tip: "Код номенклатуры WB (nmId) из строки детализации — по нему товар ищется в каталогах WB."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование из каталога товаров; при пустом каталоге — из строки детализации."},
  { k: "sells",   label: "Продано, шт", num: true, render: cellFmts.int , tip: "Количество проданных за период. Возвраты вычитаются со знаком минус, поэтому значение может быть нулём или отрицательным."},
  { k: "returns_qty", label: "Возвращено, шт", num: true, render: cellFmts.int , tip: "Единиц, возвращённых покупателями: строки детализации с типом документа «Возврат». Уже учтено в «Продано» со знаком минус."},
  { k: "stock_qty", label: "Остаток, шт", num: true, render: cellFmts.int, tip: "По последнему срезу стоков на конец периода (≤ date_to)" },
  { k: "stock_total", label: "Остаток всего, шт", num: true, render: cellFmts.int, tip: "Всего на складах WB по последнему срезу стоков" },
  { k: "stock_in_way", label: "В пути, шт", num: true, render: cellFmts.int, tip: "Ожидается поставкой по последнему срезу стоков" },
  { k: "revenue", label: "Выручка", num: true, render: cellFmts.money , tip: "Реализация (retailAmount) за период. Возвраты вычитаются со знаком минус, поэтому возвращённый товар уменьшает выручку."},
  { k: "commission", label: "Комиссия", num: true, render: cellFmts.moneyCls , tip: "Комиссия КВВ за период с учётом знака возврата. Справочно: из прибыли не вычитается — уже сидит в «к перечислению»."},
  { k: "logistics", label: "Логистика", num: true, render: cellFmts.moneyCls , tip: "Логистика целиком (туда + обратно). Расход остаётся расходом даже по возвращённому товару."},
  { k: "logistics_qty", label: "Логистика, шт", num: true, render: cellFmts.int , tip: "Сколько штук товаров покатали туда и обратно: сумма «Количество доставок» и «Количество возврата» из детализации WB за период."},
  { k: "logistics_out", label: "Логистика туда", num: true, render: cellFmts.moneyCls, tip: "Доставка покупателю (строки Продажа)" },
  { k: "logistics_in", label: "Логистика обратно", num: true, render: cellFmts.moneyCls, tip: "Обратная доставка (строки Возврат)" },
  { k: "storage", label: "Хранение (оц)", num: true, render: cellFmts.moneyCls, tip: "Безартикульные платы WB разнесены по «объём × тариф × остаток»" },
  { k: "services", label: "Услуги", num: true, render: cellFmts.moneyCls , tip: "Прочие удержания WB: штрафы, удержания, доплаты и перерасчёт логистики. В безартикульных строках разносятся по весу статьи."},
  { k: "income",  label: "К перечислению за товар", num: true, render: cellFmts.money , tip: "forPay за период с учётом знака возвратов: поле «К перечислению Продавцу за реализованный Товар» из детализации WB. Это НЕ итоговая сумма к перечислению — из неё ещё вычитаются логистика, хранение, услуги и возмещения."},
  { k: "payout_total", label: "Итого к перечислению", num: true, render: cellFmts.money , tip: "Ближайший аналог «Итого к перечислению» из сводки WB: «К перечислению за товар» − логистика − хранение (оц) − услуги − возмещения ПВЗ − платёжные услуги. От «Маржи до себестоимости» отличается двумя последними вычетами; не равен банковскому зачислению (есть задержка выплат)."},
  { k: "net_cost", label: "Себестоимость", num: true, render: cellFmts.money , tip: "Себестоимость единицы из каталога: сначала по артикулу, иначе по баркоду строки детализации. Нет в каталоге — значение по умолчанию, строка помечается как оценка."},
  { k: "value", label: "Ценность", num: true, render: cellFmts.money , tip: "Ценность единицы (pure_value) из каталога товаров (import products.xlsx). Отношение ценность/себестоимость влияет на решение автопилота цен: чем ценнее товар, тем меньше скидка при снижении."},
  { k: "supplier", label: "Поставщик", render: cellFmts.text , tip: "Поставщик товара из каталога (колонка «Поставщик» файла products.xlsx)."},
  { k: "margin_gross", label: "Маржа, до себестоимости", num: true, render: cellFmts.moneyCls , tip: "«К перечислению за товар» − логистика − хранение (оц) − услуги. Показывает прибыль до списания себестоимости проданного; возмещения ПВЗ и платёжные услуги здесь ещё не вычтены."},
  { k: "margin",  label: "Прибыль", num: true, render: cellFmts.moneyCls , tip: "Маржа до себестоимости − себестоимость × проданное. Себестоимость списывается только за проданное, за возвращённое — нет."},
  { k: "margin_per_one", label: "Прибыль на ед.", num: true, render: cellFmts.moneyCls , tip: "Прибыль ÷ проданное количество, ₽/шт."},
  { k: "margin_pct", label: "Прибыль, %", num: true, render: cellFmts.pct , tip: "Рентабельность продаж (ROS): прибыль ÷ выручка (реализация) × 100."},
  { k: "margin_roi_pct", label: "Рентаб. затрат, %", num: true, render: cellFmts.pct , tip: "Рентабельность затрат (ROI): прибыль ÷ (выручка − прибыль) × 100 — сколько прибыли на каждый вложенный рубль."},
  { k: "margin_pct_income", label: "Прибыль % (к перечисл.)", num: true, render: cellFmts.pct , tip: "Рентабельность: прибыль ÷ к перечислению × 100. База — доход после всех удержаний."},
  { k: "commission_per_one", label: "Комиссия/ед.", num: true, render: cellFmts.moneyCls , tip: "Комиссия КВВ, делённая на количество проданных, ₽/шт."},
  { k: "logistics_per_one", label: "Логистика/ед.", num: true, render: cellFmts.moneyCls , tip: "Вся логистика (туда + обратно) ÷ проданное количество, ₽/шт."},
  { k: "logistics_out_per_one", label: "Логистика туда/ед.", num: true, render: cellFmts.moneyCls , tip: "Логистика туда ÷ проданное количество, ₽/шт."},
  { k: "logistics_in_per_one", label: "Логистика обратно/ед.", num: true, render: cellFmts.moneyCls , tip: "Логистика обратно ÷ проданное количество, ₽/шт. Высокая доля — сигнал о проблемах с качеством или размерной сеткой."},
  { k: "storage_per_one", label: "Хранение/ед.", num: true, render: cellFmts.moneyCls , tip: "Хранение (включая оценку безартикульных плат) ÷ проданное количество, ₽/шт."},
  { k: "income_per_one", label: "К перечисл./ед.", num: true, render: cellFmts.moneyCls , tip: "К перечислению ÷ проданное количество, ₽/шт — фактическая цена продажи, которая достанется продавцу."},
  { k: "revenue_per_one", label: "Средняя цена", num: true, render: cellFmts.moneyCls , tip: "Выручка ÷ проданное количество — средняя цена продажи, ₽/шт."},
  { k: "margin_gross_per_one", label: "Маржа до себест./ед.", num: true, render: cellFmts.moneyCls , tip: "Маржа до себестоимости (перечисление − расходы) ÷ проданное количество, ₽/шт."},
  { k: "return_rate", label: "Доля возвратов, %", num: true, render: cellFmts.pct , tip: "Возвраты ÷ (продажи + возвраты) × 100. Показывает качество товара и размерную сетку."},
  { k: "net_cost_est", label: "Себестоимость оценка", num: true, render: cellFmts.moneyEst , tip: "Себестоимость проданного, оценённая по воронке (поле net_cost_est). ~ перед суммой = каталожной себестоимости нет."},
  { k: "sells_pp", label: "Пред. период: Продано, шт", num: true, render: cellFmts.int , tip: "Продано за предыдущий период — видно при включённом сравнении периодов."},
  { k: "margin_pp", label: "Пред. период: Прибыль, руб", num: true, render: cellFmts.moneyCls , tip: "Прибыль за предыдущий период — видно при включённом сравнении периодов."},
  { k: "delta_ru", label: "Δ прибыли, руб", num: true, render: cellFmts.moneyCls , tip: "Текущая прибыль минус прибыль предыдущего периода, ₽."},
  { k: "delta_pct", label: "Δ прибыли, %", num: true, render: cellFmts.signedPct , tip: "Изменение прибыли к предыдущему периоду, %. Плюс = рост."},
];
// ----------------------------------------------------- «Анализ Продаж OZON» — при
// ----------------------------------------------------- маржинальности от детализации Ozon
const ozonMarginHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Базовый артикул товара Ozon: артикулы отдельных размеров свёрнуты в одну строку по умолчанию."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер, выделенный из артикула Ozon. Заполняется только в режиме «в разрезе размеров»."},
  { k: "sizes_count", label: "Размеров", num: true, render: cellFmts.int , tip: "Сколько разных размеров свёрнуто в строку товара. 1 — артикул без размера (безразмерный товар)."},
  { k: "offers_count", label: "Артикулов", num: true, render: cellFmts.int , tip: "Сколько карточек Ozon (offer_id) попало в строку товара."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , tip: "Код номенклатуры WB, подтянутый из карточек Ozon по совпадению vendor_code с offer_id. Пусто, если карточка не найдена."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование из каталога товаров по базовому артикулу; при пустом — из строки детализации Ozon."},
  { k: "sells", label: "Продано, шт", num: true, render: cellFmts.int , tip: "Нетто-продажи: количество из детализации за вычетом возвратов (как у WB). Возвраты — отдельной колонкой."},
  { k: "returns_qty", label: "Возвращено, шт", num: true, render: cellFmts.int , tip: "Возвраты (returnQty) за период. Уже вычтены из «Продано, шт» и из «К перечислению»."},
  { k: "postings", label: "Постинги", num: true, render: cellFmts.int , tip: "Сколько уникальных постингов (отгрузок) было у товара за период — косвенный признак частоты поставок."},
  { k: "revenue", label: "Выручка", num: true, render: cellFmts.money , tip: "Цена продавца × количество за вычетом возвратов (нетто), суммой по товару за период."},
  { k: "amount", label: "Сумма продажи", num: true, render: cellFmts.money , tip: "Поле amount отчёта Ozon: своя база начислений, может отличаться от выручки. Расхождение — признак разной учётной базы Ozon."},
  { k: "commission", label: "Комиссия", num: true, render: cellFmts.moneyCls , tip: "Комиссия Ozon, в отчёте идёт со знаком минус. Справочно: уже вычтена из «к перечислению», в прибыли не вычитается повторно."},
  { k: "services", label: "Услуги", num: true, render: cellFmts.moneyCls , tip: "Прочие услуги Ozon (standardFee), знак минус. Также справочно: уже учтены в «к перечислению»."},
  { k: "income", label: "К перечислению", num: true, render: cellFmts.money , tip: "Чистая сумма к перечислению Ozon с учётом возвратов. В расчёте прибыли берётся как есть — это база Ozon."},
  { k: "cashflow_est", label: "На р/с (оценка)", num: true, render: cellFmts.money , tip: "Доля фактически поступивших средств за окно, распределённая пропорционально «к перечислению». Показывает задержки выплат Ozon."},
  { k: "accrued_sale", label: "Начисл.: продажа", num: true, render: cellFmts.money , tip: "Начисления Ozon по корзине «sale» из отчёта начислений за окно: сколько начислено именно за продажу."},
  { k: "accrued_commission", label: "Начисл.: комиссия", num: true, render: cellFmts.moneyCls , tip: "Начисления «commission» — комиссия Ozon (отрицательное значение = удержание)."},
  { k: "accrued_logistics", label: "Начисл.: логистика", num: true, render: cellFmts.moneyCls , tip: "Начисления «logistics» — логистика Ozon за окно, знак минус."},
  { k: "accrued_services", label: "Начисл.: услуги", num: true, render: cellFmts.moneyCls , tip: "Начисления «services» — услуги Ozon (в том числе хранение/размещение), знак минус."},
  { k: "accrued_other", label: "Начисл.: прочее", num: true, render: cellFmts.moneyCls , tip: "Начисления «other» (NON_ITEM) — расходы без привязки к карточке товара, целиком на строку."},
  { k: "accrued_net", label: "На р/с (нач.)", num: true, render: cellFmts.money , tip: "Сумма всех начислений по артикулу: столько Ozon реально перечислит. Считается точнее, чем детализация продаж."},
  { k: "accrued_diff", label: "Δ нач. vs дет.", num: true, render: cellFmts.moneyCls , tip: "Начисления минус (к перечислению + услуги). Ненулевое расхождение = детализация за период неполная."},
  { k: "margin_accrued", label: "Прибыль (нач.)", num: true, render: cellFmts.moneyCls , tip: "Прибыль по начислениям = начисления на р/с − себестоимость × продано. Пусто, если по артикулу начислений не было."},
  { k: "has_detail", label: "Детализация", render: (v) => v ? "да" : "нет" , tip: "Есть ли строки детализации продаж по товару за окно. «нет» — доверять можно только начислениям."},
  { k: "storage", label: "Хранение", num: true, render: cellFmts.moneyCls , tip: "Стоимость размещения за период по отчёту Ozon, хранится со знаком минус. В прибыли прибавляется, то есть уменьшает её как расход."},
  { k: "net_cost", label: "Себестоимость", num: true, render: cellFmts.money , tip: "Себестоимость единицы: ищем по базовому артикулу, затем по артикулу размера, затем по баркоду строки. Нет в каталоге — значение по умолчанию, строка помечена как оценка."},
  { k: "margin", label: "Прибыль", num: true, render: cellFmts.moneyCls , tip: "К перечислению + хранение (минус) − себестоимость × нетто-продажи. Себестоимость списывается за нетто (выкупленное), возвраты уже в перечислении."},
  { k: "margin_per_one", label: "Прибыль на ед.", num: true, render: cellFmts.moneyCls , tip: "Прибыль ÷ нетто-продажи, ₽/шт — заработок с фактически выкупленной штуки."},
  { k: "margin_pct", label: "Прибыль, %", num: true, render: cellFmts.pct , tip: "Рентабельность продаж (ROS): прибыль ÷ выручка (нетто) × 100."},
  { k: "margin_roi_pct", label: "Рентаб. затрат, %", num: true, render: cellFmts.pct , tip: "Рентабельность затрат (ROI): прибыль ÷ (выручка − прибыль) × 100 — прибыль на каждый вложенный рубль."},
  { k: "commission_per_one", label: "Комиссия/ед.", num: true, render: cellFmts.moneyCls , tip: "Комиссия Ozon ÷ нетто-продажи, ₽/шт."},
  { k: "services_per_one", label: "Услуги/ед.", num: true, render: cellFmts.moneyCls , tip: "Услуги Ozon ÷ нетто-продажи, ₽/шт."},
  { k: "income_per_one", label: "К перечисл./ед.", num: true, render: cellFmts.moneyCls , tip: "К перечислению ÷ нетто-продажи, ₽/шт."},
  { k: "revenue_per_one", label: "Средняя цена", num: true, render: cellFmts.moneyCls , tip: "Выручка (нетто) ÷ нетто-продажи — средняя цена продажи, ₽/шт."},
  { k: "return_rate", label: "Доля возвратов, %", num: true, render: cellFmts.pct , tip: "Возвраты ÷ (продажи + возвраты) × 100 за период."},
  { k: "accrued_coverage", label: "Есть начисления", render: (v) => v ? "да" : "нет" , tip: "1/0: есть ли по артикулу строки отчёта начислений Ozon за окно. Без них «Прибыль (нач.)» пустая."},
  { k: "margin_gross", label: "Маржа, до себестоимости, руб", num: true, render: cellFmts.moneyCls , tip: "К перечислению + хранение (минус) — прибыль до списания себестоимости."},
  { k: "net_cost_est", label: "Себестоимость оценка", num: true, render: cellFmts.moneyEst , tip: "Себестоимость проданного, оценённая по воронке (net_cost_est). ~ = каталожной себестоимости нет."},
  { k: "storage_per_one", label: "Хранение на ед., руб", num: true, render: cellFmts.moneyCls , tip: "Стоимость размещения ÷ гросс-продажи, ₽/шт."},
  { k: "sells_pp", label: "Пред. период: Продано, шт", num: true, render: cellFmts.int , tip: "Гросс-продажи за предыдущий период — видно при включённом сравнении периодов."},
  { k: "margin_pp", label: "Пред. период: Прибыль, руб", num: true, render: cellFmts.moneyCls , tip: "Прибыль за предыдущий период — видно при включённом сравнении периодов."},
  { k: "delta_ru", label: "Δ прибыли, руб", num: true, render: cellFmts.moneyCls , tip: "Текущая прибыль минус прибыль предыдущего периода, ₽."},
  { k: "delta_pct", label: "Δ прибыли, %", num: true, render: cellFmts.signedPct , tip: "Изменение прибыли к предыдущему периоду, %. Плюс = рост."},
];
// ----------------------------------------------------- «Вид таблицы» — единый механизм
// Для каждого таба регистрируется набор настраиваемых колонок (headers и режимы).
// Наборы колонок, подписи и флаги по умолчанию (def) приходят из единого источника
// app/static/columns.json (см. loadColViews): localStorage хранит только
// пользовательские отклонения — { колонка: true/false, order, pin }.
// Состояние живёт в localStorage под ключом `<storageKey>[_<mode>]`.
const _COLVIEWS = {};
// Динамические колонки (напр. сравнение периодов у «Детализации Продаж WB»):
// рендер таблицы регистрирует их перед отрисовкой — тогда они попадают в
// «Вид таблицы», в порядок/итоги и в экспорт как обычные необязательные колонки.
const _COLVIEW_DYN = {};
function setColViewDyn(tab, headers) {
  _COLVIEW_DYN[tab] = (headers || []).map((h) => ({
    k: h.k, label: h.label, def: true, dyn: true,
  }));
}
// columns.json — мастер колонок (наборы/def/группы/Excel-словари). null до fetch.
let COLS = null;
async function loadColViews() {
  try {
    const r = await fetch("/static/columns.json", { cache: "no-store" });
    if (r.ok) COLS = await r.json();
  } catch (e) { COLS = null; }
}
function registerColView(tab, cfg) { _COLVIEWS[tab] = cfg; }
function ccTab(tab) {
  const [head, ...rest] = tab.split("-");
  return head + rest.map((s) => s[0].toUpperCase() + s.slice(1)).join("");
}
// Обзор: все таблицы живут в одном контейнере с переключателем, поэтому у
// четырёх «видов» дашборда общие кнопка/меню/панель «Вид таблицы».
const _DASH_VIEW_IDS = {
  btn: "btndashActiveView", menu: "dashActiveViewMenu", panel: "dashActiveViewPanel",
};
const _VIEW_OVERRIDE = {};
for (const t of ["dash-profit", "dash-loss", "dash-price", "dash-prefix"]) {
  _VIEW_OVERRIDE[t] = _DASH_VIEW_IDS;
}
function viewBtnId(tab) {
  return _VIEW_OVERRIDE[tab] ? _VIEW_OVERRIDE[tab].btn : "btn" + ccTab(tab) + "View";
}
function viewMenuId(tab) {
  return _VIEW_OVERRIDE[tab] ? _VIEW_OVERRIDE[tab].menu : ccTab(tab) + "ViewMenu";
}
function viewPanelId(tab) {
  return _VIEW_OVERRIDE[tab] ? _VIEW_OVERRIDE[tab].panel : ccTab(tab) + "ViewPanel";
}
// Текст фильтра в панели «Вид таблицы» — по вкладке, переживает перерисовку панели.
const _COLVIEW_FILTER = {};
function setColViewFilter(tab, q) {
  _COLVIEW_FILTER[tab] = q || "";
  applyColViewFilter(tab);
}
// Скрывает строки панели, не подходящие под фильтр (перерисовку не делаем,
// иначе при наборе теряется фокус в поле). Семантика «*» — как в общем поиске.
function applyColViewFilter(tab) {
  const panel = $("#" + viewPanelId(tab));
  if (!panel) return;
  const q = _COLVIEW_FILTER[tab] || "";
  const hit = (s) => !q || likeMatch(s || "", q);
  for (const row of panel.querySelectorAll(":scope > .colview-row")) {
    row.style.display = hit(row.dataset.lbl) ? "" : "none";
  }
  let any = false;
  for (const grp of panel.querySelectorAll(".colview-grp")) {
    const titleHit = hit(grp.dataset.lbl);
    let gAny = false;
    for (const row of grp.querySelectorAll(".colview-row")) {
      const vis = titleHit || hit(row.dataset.lbl);
      row.style.display = vis ? "" : "none";
      if (vis) gAny = true;
    }
    grp.style.display = gAny ? "" : "none";
    if (gAny) any = true;
  }
  // разделители секций лишние, пока фильтр активен
  for (const hr of panel.querySelectorAll("hr")) hr.style.display = q ? "none" : "";
  const empty = panel.querySelector(".colview-filter-empty");
  if (empty) {
    const visRows = panel.querySelectorAll(":scope > .colview-row");
    let shown = any;
    for (const r of visRows) if (r.style.display !== "none") { shown = true; break; }
    empty.hidden = !q || shown;
  }
}
// Колонки прежнего (однопериодного) сравнения: у «Детализации Продаж WB» они
// остаются в headers только как совместимость со старым ответом API. В «Вид
// таблицы» их не показываем — иначе рядом с секцией «Сравнения» висят пустые
// дубли, а «Показать все» включает несуществующие колонки.
const _LEGACY_CMP_COLS = new Set(["sells_pp", "margin_pp", "delta_ru", "delta_pct"]);
function colViewSet(tab, modeHint) {
  const c = _COLVIEWS[tab];
  if (!c) return null;
  const mode = modeHint || (c.mode ? c.mode() : "default");
  const set = c.sets ? c.sets[mode] : { headers: c.headers };
  if (!set) return null;
  const legacyCmp = tab === "margin-detail"
    ? (k) => _LEGACY_CMP_COLS.has(k) : () => false;
  // optional/группы — из columns.json; до fetch (или без него) все колонки видимы.
  const tm = (COLS && COLS.tabs[tab] && COLS.tabs[tab].modes[mode]) || null;
  const optional = (tm
    ? tm.columns.map((x) => ({ k: x.k, label: x.label, def: x.def }))
    : set.headers.map((h) => ({ k: h.k, label: h.label, def: true })))
    .filter((o) => !legacyCmp(o.k));
  // Динамические колонки текущего рендера — как обычные необязательные.
  const dyn = _COLVIEW_DYN[tab] || [];
  const baseHeaders = set.headers.filter((h) => !legacyCmp(h.k));
  const headers = dyn.length
    ? baseHeaders.concat(dyn.map((d) => ({ k: d.k, label: d.label })))
    : baseHeaders;
  return {
    key: c.storageKey + (c.mode ? "_" + mode : ""),
    headers,
    optional: optional.concat(dyn),
    groups: (COLS && COLS.tabs[tab] && COLS.tabs[tab].groups) || [],
  };
}
function colViewState(tab, modeHint) {
  const set = colViewSet(tab, modeHint);
  if (!set) return null;
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(set.key)); } catch (e) { saved = null; }
  if (!saved || typeof saved !== "object") saved = {};
  // Миграция: колонка статуса Потребности в панели переименована status → status_label
  // (предыдущие сохранения с «status» не должны теряться).
  if (tab === "replenish" && "status" in saved && !("status_label" in saved)) {
    saved.status_label = saved.status;
    delete saved.status;
  }
  const modeNow = modeHint || ((_COLVIEWS[tab] && _COLVIEWS[tab].mode)
    ? _COLVIEWS[tab].mode() : "default");
  const st = {};
  for (const o of set.optional) st[o.k] = (o.k in saved) ? !!saved[o.k] : !!o.def;
  st.pin = Array.isArray(saved.pin)
    ? saved.pin.filter((k) => set.headers.some((h) => h.k === k))
    : set.headers.filter((h) => h.pinned).map((h) => h.k);
  // У пользователей, которые уже закрепили «Артикул»/«Артикул WB», новый
  // чекбокс тоже должен быть закреплён — иначе он уезжает при горизонтальном
  // скролле, а остальные две колонки остаются на месте.
  if (tab === "pricing" && modeNow === "default" && Array.isArray(saved.pin) &&
      (saved.pin.includes("article") || saved.pin.includes("nm_id")) &&
      !st.pin.includes("_excl")) {
    const after = st.pin.indexOf("nm_id");
    st.pin.splice(after >= 0 ? after + 1 : st.pin.length, 0, "_excl");
  }
  st.order = Array.isArray(saved.order)
    ? saved.order.filter((k) => set.headers.some((h) => h.k === k))
    : [];
  const hadExcl = Array.isArray(saved.order) && saved.order.includes("_excl");
  const hadShift = Array.isArray(saved.order) && saved.order.includes("_shift");
  for (const h of set.headers) if (!st.order.includes(h.k)) st.order.push(h.k);
  // Миграция: чекбокс исключения добавлен в автопилот WB после «Артикул WB».
  // У старых сохранений его нет в order — без этого он оказался бы в хвосте.
  if (tab === "pricing" && modeNow === "default" && !hadExcl) {
    const at = st.order.indexOf("_excl");
    if (at >= 0) st.order.splice(at, 1);
    const after = st.order.indexOf("nm_id");
    st.order.splice(after >= 0 ? after + 1 : 1, 0, "_excl");
  }
  // Миграция: «Дельта сдвиг» добавлена сразу после «Дельта скидки». Если
  // пользователь сам её переместил — порядок трогать не нужно.
  if (tab === "pricing" && modeNow === "default" && !hadShift) {
    const at = st.order.indexOf("_shift");
    if (at >= 0) st.order.splice(at, 1);
    const after = st.order.indexOf("delta_discount");
    st.order.splice(after >= 0 ? after + 1 : st.order.indexOf("_excl") + 1, 0, "_shift");
  }
  return st;
}
function colViewPinKeys(tab) {
  const set = colViewSet(tab);
  if (!set) return [];
  return (colViewState(tab).pin) || [];
}
function colViewSave(tab, state) {
  const set = colViewSet(tab);
  if (!set) return;
  localStorage.setItem(set.key, JSON.stringify(state));
}
function colViewHeaders(tab, headersList) {
  const set = colViewSet(tab);
  if (!set) return headersList;
  const st = colViewState(tab);
  const map = new Map(headersList.map((h) => [h.k, h]));
  const out = [];
  for (const k of st.order || []) {
    const h = map.get(k);
    if (h && st[h.k] !== false) out.push(h);
  }
  for (const h of headersList) {
    if (st[h.k] !== false && !st.order.includes(h.k)) out.push(h);
  }
  return out;
}
// Параметр экспорта «cols» — только видимые колонки. Если видны все — не отправляем
// ничего (бэкенд отдаёт полный набор). extraKeys — всегда добавляемые ключи (напр.
// колонки сравнения у margin-detail). modeHint — принудительный режим (напр. wb-prices
// в свёрнутом режиме экспортируется по базовым колонкам, т.к. агрегат на сервере не считается).
function colViewParam(tab, extraKeys, modeHint) {
  const set = colViewSet(tab, modeHint);
  if (!set) return "";
  const st = colViewState(tab, modeHint);
  const optKeys = new Set(set.optional.map((o) => o.k));
  const keys = [];
  const push = (k) => {
    if (!optKeys.has(k)) { keys.push(k); return; }
    if (st[k] !== false) keys.push(k);
  };
  const done = new Set();
  for (const k of st.order || []) { done.add(k); push(k); }
  for (const h of set.headers) if (!done.has(h.k)) { done.add(h.k); push(h.k); }
  if (extraKeys) keys.push(...extraKeys);
  return keys.length ? "cols=" + keys.join(",") : "";
}
// Способ перестановки колонок в «Вид таблицы»: "drag" — перетаскивание,
// "arrows" — кнопки ◀ ▶ (прежний способ, доступен для возврата).
const COLVIEW_REORDER = "drag";

function buildColViewMenu(tab) {
  const c = _COLVIEWS[tab];
  const set = colViewSet(tab);
  const panel = $("#" + viewPanelId(tab));
  if (!set || !panel) return;
  panel.innerHTML = "";
  // Поиск по колонкам — чтобы не глазать десятки чекбоксов вручную.
  // Значение храним по вкладке: панель перерисовывается при каждом переключении
  // чекбокса, текст фильтра должен переживать это.
  const fw = document.createElement("div");
  fw.className = "colview-filter";
  const fi = document.createElement("input");
  fi.type = "search";
  fi.placeholder = "Фильтр колонок… * = любая часть";
  fi.value = _COLVIEW_FILTER[tab] || "";
  fi.setAttribute("aria-label", "Фильтр колонок в меню «Вид таблицы»");
  fi.addEventListener("click", (e) => e.stopPropagation());
  fi.addEventListener("input", (e) => setColViewFilter(tab, e.target.value));
  // Escape сбрасывает фильтр; клики/набор не должны «прокидываться» наружу —
  // панель закрывается по клику в документ.
  fi.addEventListener("keydown", (e) => { if (e.key === "Escape") { fi.value = ""; setColViewFilter(tab, ""); } });
  fw.appendChild(fi);
  panel.appendChild(fw);
  const fe = document.createElement("div");
  fe.className = "colview-filter-empty";
  fe.textContent = "Ничего не найдено";
  panel.appendChild(fe);
  const st = colViewState(tab);
  const pinSet = new Set(st.pin || []);
  const base = set.headers.filter((h) => !set.optional.some((o) => o.k === h.k));
  const onToggle = () => {
    const reload = c.reloadTab || tab;
    if (currentTab === reload) loadTab(reload);
    buildColViewMenu(tab);
  };
  const dragMode = COLVIEW_REORDER === "drag";
  const orderFor = (keys) => {
    const ord = (st.order || []).filter((k) => keys.includes(k));
    for (const k of keys) if (!ord.includes(k)) ord.push(k);
    return ord;
  };
  // Можно ли колонки a и b менять местами: только в рамках одной секции меню
  // (базовые/необязательные у плоских видов; в групповых — в пределах своей группы).
  const sameGrp = (a, b) => {
    const ta = set.optional.some((o) => o.k === a);
    const tb = set.optional.some((o) => o.k === b);
    if (ta !== tb) return false;
    // Динамические колонки живут своей секцией — не смешиваем с обычными.
    const da = set.optional.some((o) => o.k === a && o.dyn);
    const db = set.optional.some((o) => o.k === b && o.dyn);
    if (da !== db) return false;
    if (!set.groups.length) return true;
    const gi = (kk) => { for (let i = 0; i < set.groups.length; i++) if (set.groups[i].keys.includes(kk)) return i; return -1; };
    const ia = gi(a), ib = gi(b);
    return ia !== -1 && ia === ib;
  };
  const addMoves = (row, k) => {
    const mw = document.createElement("span");
    mw.className = "colview-mv";
    const mk = (txt, dir) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "btn small";
      b.textContent = txt;
      b.title = dir < 0 ? "Сдвинуть влево" : "Сдвинуть вправо";
      b.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const s2 = colViewState(tab);
        const o = s2.order || [];
        const i = o.indexOf(k);
        const n = i + dir;
        if (i < 0 || n < 0 || n >= o.length || !sameGrp(k, o[n])) return;
        o[i] = o[n]; o[n] = k;
        s2.order = o;
        colViewSave(tab, s2);
        buildColViewMenu(tab);
        if (currentTab === (c.reloadTab || tab)) loadTab(c.reloadTab || tab);
      });
      return b;
    };
    mw.appendChild(mk("\u25C0", -1));
    mw.appendChild(mk("\u25B6", 1));
    row.appendChild(mw);
  };
  const addDrag = (row, k) => {
    const h = document.createElement("span");
    h.className = "colview-drag";
    h.draggable = true;
    h.title = "Перетащить, чтобы менять порядок колонок";
    h.textContent = "\u2630";
    h.addEventListener("dragstart", (ev) => {
      ev.dataTransfer.effectAllowed = "move";
      ev.dataTransfer.setData("text/plain", k);
      h.classList.add("dragging");
    });
    h.addEventListener("dragend", () => {
      h.classList.remove("dragging");
      row.classList.remove("drag-over");
    });
    h.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      row.classList.add("drag-over");
    });
    h.addEventListener("dragleave", () => row.classList.remove("drag-over"));
    h.addEventListener("drop", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      row.classList.remove("drag-over");
      const src = ev.dataTransfer.getData("text/plain");
      if (!src || src === k) return;
      const s2 = colViewState(tab);
      if (!sameGrp(src, k)) {
        row.classList.add("drag-no");
        setTimeout(() => row.classList.remove("drag-no"), 400);
        return;
      }
      const o = s2.order || [];
      const si = o.indexOf(src);
      const ti = o.indexOf(k);
      if (si < 0 || ti < 0 || si === ti) return;
      o.splice(si, 1);
      o.splice(Math.min(o.indexOf(k), o.length), 0, src);
      s2.order = o;
      colViewSave(tab, s2);
      buildColViewMenu(tab);
      if (currentTab === (c.reloadTab || tab)) loadTab(c.reloadTab || tab);
    });
    row.appendChild(h);
  };
  const item = (k, label, visOn, pinOn, parent) => {
    const row = document.createElement("div");
    row.className = "colview-row";
    row.dataset.lbl = label;
    const lbl = document.createElement("label");
    lbl.className = "chk";
    if (visOn !== null) {
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = visOn;
      cb.addEventListener("change", (e) => {
        st[k] = e.target.checked;
        colViewSave(tab, st);
        onToggle();
      });
      lbl.appendChild(cb);
    }
    lbl.appendChild(document.createTextNode(visOn === null ? label : " " + label));
    row.appendChild(lbl);
    if (dragMode) addDrag(row, k); else addMoves(row, k);
    if (c && c.pinnable) {
      const pinLbl = document.createElement("label");
      pinLbl.className = "chk pin";
      pinLbl.title = "Закрепить колонку — остаётся на месте при прокрутке таблицы вправо";
      const pb = document.createElement("input");
      pb.type = "checkbox";
      pb.checked = pinOn;
      pb.addEventListener("change", (e) => {
        if (e.target.checked) pinSet.add(k); else pinSet.delete(k);
        st.pin = Array.from(pinSet);
        colViewSave(tab, st);
        onToggle();
      });
      pinLbl.appendChild(pb);
      const pico = document.createElement("span");
      pico.className = "pin-ico";
      pico.textContent = "\uD83D\uDCCC";
      pinLbl.appendChild(pico);
      row.appendChild(pinLbl);
    }
    (parent || panel).appendChild(row);
  };
  const lblAll = document.createElement("label");
  lblAll.className = "chk";
  const cbAll = document.createElement("input");
  cbAll.type = "checkbox";
  cbAll.checked = set.optional.every((o) => !!st[o.k]);
  cbAll.addEventListener("change", (e) => {
    for (const o of set.optional) st[o.k] = e.target.checked;
    colViewSave(tab, st);
    onToggle();
  });
  lblAll.appendChild(cbAll);
  lblAll.appendChild(document.createTextNode(" Показать все"));
  panel.appendChild(lblAll);
  const lblReset = document.createElement("label");
  lblReset.className = "chk";
  lblReset.title = "Сбросить колонки к виду по умолчанию";
  const cbReset = document.createElement("input");
  cbReset.type = "checkbox";
  cbReset.addEventListener("change", (e) => {
    if (!e.target.checked) return;
    try {
      const base = _COLVIEWS[tab] && _COLVIEWS[tab].storageKey;
      if (base) {
        for (const k of Object.keys(localStorage)) {
          if (k === base || k.startsWith(base + "_")) localStorage.removeItem(k);
        }
      }
    } catch (err) { /* ignore */ }
    cbReset.checked = false;
    buildColViewMenu(tab);
    if (currentTab === (c.reloadTab || tab)) loadTab(c.reloadTab || tab);
  });
  lblReset.appendChild(cbReset);
  lblReset.appendChild(document.createTextNode(" По умолчанию"));
  panel.appendChild(lblReset);
  const sep = document.createElement("hr");
  sep.style.margin = "4px 0";
  panel.appendChild(sep);
  if (base.length) {
    for (const b of base) item(b.k, b.label, null, pinSet.has(b.k));
    const sep2 = document.createElement("hr");
    sep2.style.margin = "4px 0";
    panel.appendChild(sep2);
  }
  const subPin = (k) => {
    const pinLbl = document.createElement("label");
    pinLbl.className = "chk pin";
    pinLbl.title = "Закрепить колонку — остаётся на месте при прокрутке таблицы вправо";
    const pb = document.createElement("input");
    pb.type = "checkbox";
    pb.checked = pinSet.has(k);
    pb.addEventListener("change", (e) => {
      if (e.target.checked) pinSet.add(k); else pinSet.delete(k);
      st.pin = Array.from(pinSet);
      colViewSave(tab, st);
      onToggle();
    });
    pinLbl.appendChild(pb);
    const pico = document.createElement("span");
    pico.className = "pin-ico";
    pico.textContent = "\uD83D\uDCCC";
    pinLbl.appendChild(pico);
    return pinLbl;
  };
  const optByKey = new Map(set.optional.map((o) => [o.k, o]));
  if (set.groups.length) {
    for (const g of set.groups) {
      const entries = orderFor(g.keys.filter((k) => optByKey.has(k))).map((k) => optByKey.get(k));
      if (!entries.length) continue;
      const allOn = entries.every((o) => !!st[o.k]);
      const anyOn = entries.some((o) => !!st[o.k]);
      const grp = document.createElement("div");
      grp.className = "colview-grp";
      grp.dataset.lbl = g.title;
      const lbl = document.createElement("label");
      lbl.className = "chk colview-grp-lbl";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = allOn;
      cb.indeterminate = !allOn && anyOn;
      cb.addEventListener("change", (e) => {
        for (const o of entries) st[o.k] = e.target.checked;
        colViewSave(tab, st);
        onToggle();
      });
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(" " + g.title));
      grp.appendChild(lbl);
      const wrap = document.createElement("div");
      wrap.className = "colview-grp-items";
      for (const o of entries) {
        const row = document.createElement("div");
        row.className = "colview-row colview-sub";
        row.dataset.lbl = o.label;
        const il = document.createElement("label");
        il.className = "chk";
        const icb = document.createElement("input");
        icb.type = "checkbox";
        icb.checked = !!st[o.k];
        icb.addEventListener("change", (e) => {
          st[o.k] = e.target.checked;
          colViewSave(tab, st);
          onToggle();
        });
        il.appendChild(icb);
        il.appendChild(document.createTextNode(" " + o.label));
        row.appendChild(il);
        if (dragMode) addDrag(row, o.k); else addMoves(row, o.k);
        if (c.pinnable) row.appendChild(subPin(o.k));
        wrap.appendChild(row);
      }
      grp.appendChild(wrap);
      panel.appendChild(grp);
    }
  } else {
    const flat = set.optional.filter((o) => !o.dyn);
    for (const k of orderFor(flat.map((o) => o.k))) {
      const o = optByKey.get(k);
      if (o) item(o.k, o.label, !!st[o.k], pinSet.has(o.k));
    }
  }
  // Сравнение периодов: колонки появляются в меню, пока включено «Сравнения».
  const dyn = set.optional.filter((o) => o.dyn);
  if (dyn.length) {
    const hrDyn = document.createElement("hr");
    hrDyn.style.margin = "4px 0";
    panel.appendChild(hrDyn);
    const dynTitle = (c && c.dynTitle) || "Сравнения";
    const grp = document.createElement("div");
    grp.className = "colview-grp";
    grp.dataset.lbl = dynTitle;
    const gl = document.createElement("div");
    gl.className = "colview-grp-lbl";
    gl.textContent = dynTitle;
    grp.appendChild(gl);
    const wrap = document.createElement("div");
    wrap.className = "colview-grp-items";
    for (const k of orderFor(dyn.map((o) => o.k))) {
      const o = dyn.find((x) => x.k === k);
      if (o) item(o.k, o.label, st[o.k] !== false, pinSet.has(o.k), wrap);
    }
    grp.appendChild(wrap);
    panel.appendChild(grp);
  }
  // панель могли перестроить при включённом фильтре — применяем его заново
  applyColViewFilter(tab);
}
// Общий обработчик кнопки «Вид таблицы» (открыть/закрыть панель).
function initColViewMenu(tab) {
  const btn = $("#" + viewBtnId(tab));
  const menu = $("#" + viewMenuId(tab));
  if (!btn || !menu) return;
  menu.addEventListener("click", (e) => e.stopPropagation());
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const panel = $("#" + viewPanelId(tab));
    const wasHidden = !panel || panel.classList.contains("hidden");
    for (const t of Object.keys(_COLVIEWS)) {
      const p = $("#" + viewPanelId(t));
      if (p) p.classList.add("hidden");
    }
    if (panel && wasHidden) {
      buildColViewMenu(tab);
      panel.classList.remove("hidden");
    }
  });
}
document.addEventListener("click", () => {
  for (const t of Object.keys(_COLVIEWS)) {
    const p = $("#" + viewPanelId(t));
    if (p) p.classList.add("hidden");
  }
});

const wbDetailRowHeaders = [
  { k: "date", label: "Дата", num: true, render: cellFmts.text , tip: "Дата продажи (saleDt) строки операции WB. Список отсортирован от новых к старым."},
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца (vendorCode) операции. У служебных строк (логистика, хранение, возмещение) артикул пустой."},
  { k: "title", label: "Наименование", render: cellFmts.text , tip: "Название товара из этой строки отчёта WB (поле title)."},
  { k: "doc_type", label: "Тип документа", render: cellFmts.text , tip: "Тип операции. Берётся «Обоснование для оплаты», если оно заполнено, иначе «Тип документа» отчёта."},
  { k: "quantity", label: "Кол-во", num: true, render: cellFmts.int , tip: "Количество единиц в строке. У свёрнутых служебных строк (логистика/хранение) всегда 0."},
  { k: "retail_amount", label: "Реализовано", num: true, render: cellFmts.money , tip: "«Вайлдберриз реализовал Товар (Пр)» — сумма реализации строки; у строк-возвратов отрицательная."},
  { k: "commission", label: "КВВ", num: true, render: cellFmts.money , tip: "Комиссия WB (КВВ): «Вознаграждение с продаж» до вычета услуг ПВЗ, без НДС. Хранится со знаком минус."},
  { k: "for_pay", label: "К перечислению", num: true, render: cellFmts.money , tip: "«К перечислению Продавцу за реализованный Товар» — сумма к выплате WB по этой строке."},
  { k: "logistics", label: "Доставка", num: true, render: cellFmts.money , tip: "Плата за доставку покупателю (КВВ) по строке, в минус; часто приходит отдельной служебной строкой."},
  { k: "storage", label: "Хранение", num: true, render: cellFmts.money , tip: "Платёж за хранение по строке, в минус. В детализации WB такие платы идут без артикула, у товарных строк обычно 0."},
  { k: "office", label: "Склад", render: cellFmts.text , tip: "Склад WB (officeName) из строки отчёта; у служебных строк часто пусто."},
  { k: "source", label: "Источник", render: cellFmts.tag , tip: "Источник строки: excel — файл ЛК, api — finance-API WB."},
  { k: "retail_price", label: "Цена розничная", num: true, render: cellFmts.money , tip: "Розничная цена единицы в строке отчёта (retailPrice), ₽."},
  { k: "srid", label: "SRID", render: cellFmts.text , tip: "Идентификатор строки реализации (srid) из отчёта WB — по нему строка сверяется с API."},
];

const wbDetailSummaryHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца из детализации; дополнительно показаны все артикулы с остатком WB > 0 на конец периода. Безартикульные строки (платы без товара) в свод не попадают."},
  { k: "title", label: "Наименование", render: cellFmts.text , tip: "Название товара из строк детализации — первое непустое по артикулу за окно; для артикулов только с остатком — из каталога."},
  { k: "sells", label: "Продано, шт", num: true, render: cellFmts.int , tip: "Нетто в штуках: товарные строки «Продажа» минус строки «Возврат». Служебные строки (логистика, хранение) не считаются."},
  { k: "returns_qty", label: "Возвращено, шт", num: true, render: cellFmts.int , tip: "Сумма количества по строкам, у которых тип операции — возврат (поиск подстроки «возврат»/«return»)."},
  { k: "stock", label: "Остаток, шт", num: true, render: cellFmts.int , tip: "Остаток WB («Доступно») на последнем срезе ≤ конца периода. Артикулы без операций за период показаны с нулевыми деньгами и участвуют в распределении хранения."},
  { k: "revenue", label: "Реализовано", num: true, render: cellFmts.money , tip: "Σ «Вайлдберриз реализовал Товар (Пр)» по строкам артикула; строки-возвраты вычитаются обратным знаком."},
  { k: "commission", label: "Комиссия", num: true, render: cellFmts.money , tip: "Σ комиссии WB (КВВ, ppvzSalesCommission) по артикулу; возвраты вычитаются. В базе значения отрицательные."},
  { k: "for_pay", label: "К перечислению", num: true, render: cellFmts.money , tip: "Σ «К перечислению» по строкам артикула, возвраты вычитаются. Свод отсортирован по этой сумме (по убыванию)."},
  { k: "logistics", label: "Доставка", num: true, render: cellFmts.money , tip: "Платы за доставку. Безартикульные строки разнесены по весу «доставки + возврат доставки», иначе по модулю продаж."},
  { k: "delivery_count", label: "Доставок", num: true, render: cellFmts.int , tip: "Счётчик «Количество доставок» из отчёта; безартикульные строки разносятся целыми числами по тому же весу."},
  { k: "return_delivery_count", label: "Возврат доставок", num: true, render: cellFmts.int , tip: "Счётчик «Количество возврата» (обратных доставок) из отчёта, с тем же распределением по артикулам."},
  { k: "storage", label: "Хранение (оц)", num: true, render: cellFmts.money, tip: "Оценка: безартикульные платы WB разнесены по «объём × тариф × остаток»" },
  { k: "pvz_compensation", label: "ПВЗ-компенсации", num: true, render: cellFmts.money , tip: "Σ «Возмещение за выдачу и возврат товаров на ПВЗ»; безартикульные строки разнесены по весу доставок."},
  { k: "payment_services", label: "Платёжные услуги", num: true, render: cellFmts.money , tip: "Σ комиссии за интеграцию платёжных сервисов (paymentServices); безартикульные строки разнесены по весу доставок."},
  { k: "services", label: "Услуги/штрафы", num: true, render: cellFmts.money , tip: "Σ штрафов, удержаний, корректировок ВВ и возмещения логистики; безартикульные строки разнесены по весу доставок."},
  { k: "ops_count", label: "Операций", num: true, render: cellFmts.int , tip: "Число строк детализации (операций), попавших на артикул за окно."},
  { k: "sources", label: "Источник", render: cellFmts.tag , tip: "Источники строк свода: excel — файлы ЛК, api — finance-API WB. Перечисляются через запятую."},
];

const ozDetailRowHeaders = [
  { k: "date", label: "Дата", num: true, render: cellFmts.text , tip: "Дата операции — дата создания постинга (order.created_date) из отчёта Ozon."},
  { k: "posting_number", label: "Постинг", render: cellFmts.text , tip: "Номер постинга (отправления) Ozon. В своде по нему считаются уникальные «Постинги»."},
  { k: "offer_id", label: "Артикул", render: cellFmts.text , tip: "Ваш артикул Ozon (Offer ID), размер зашит в конец артикула. В своде артикул размера сворачивается в базовый."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название товара из строки отчёта Ozon (item.name)."},
  { k: "sku", label: "SKU", render: cellFmts.text , tip: "SKU Ozon — идентификатор товара в системе Ozon; вместе с датой и постингом — ключ строки детализации."},
  { k: "quantity", label: "Кол-во", num: true, render: cellFmts.int , tip: "Количество единиц в строке. У строки-возврата без продажи берётся количество возврата."},
  { k: "seller_price", label: "Цена", num: true, render: cellFmts.money , tip: "Цена продавца за единицу × количество строки (seller_price_per_instance × кол-во), без скидок Ozon."},
  { k: "amount", label: "Сумма", num: true, render: cellFmts.money , tip: "Сумма продажи строки (delivery_commission.amount) — база, от которой Ozon считает комиссию."},
  { k: "commission", label: "Комиссия", num: true, render: cellFmts.moneyCls , tip: "Комиссия Ozon, всегда в минус: берётся standard_fee, а если он пуст — «к перечислению × commission_ratio»."},
  { k: "standard_fee", label: "Услуги", num: true, render: cellFmts.moneyCls , tip: "Стандартные услуги Ozon по строке (standard_fee) — расход, хранится в минус."},
  { k: "income", label: "К перечислению", num: true, render: cellFmts.money , tip: "Итог постинга по продаже (delivery_commission.total) минус сумма возврата этого же постинга."},
  { k: "return_qty", label: "Возврат, шт", num: true, render: cellFmts.int , tip: "Количество возвратов в строке (return_commission.quantity). В своде считается отдельно от «Продано»."},
  { k: "return_total", label: "Возврат, руб", num: true, render: cellFmts.money , tip: "Сумма возврата по строке (return_commission.total) — именно она вычитается из «К перечислению»."},
  { k: "source", label: "Источник", render: cellFmts.tag , tip: "Источник строки: api — прямой метод /v1/finance/realization/posting, report — фолбэк-отчёт /v1/report/realization/posting."},
  { k: "barcode", label: "Штрихкод", render: cellFmts.text , tip: "Штрихкод из строки детализации Ozon — ключ сопоставления с каталогом."},
  { k: "commission_ratio", label: "Доля комиссии", num: true, render: (v) => v == null ? "—" : fmtPct(Number(v) * 100) , tip: "Доля комиссии Ozon (доля от суммы строки), %. Используется, когда standard_fee пуст."},
];

const ozDetailSummaryHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Базовый артикул товара: артикулы размеров свёрнуты в один товар. В режиме «по размерам» — артикул размера."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер, выделенный из артикула Ozon. Заполняется только в режиме «в разрезе размеров»."},
  { k: "sizes_count", label: "Размеров", num: true, render: cellFmts.int , tip: "Сколько разных размеров свёрнуто в строку товара. 1 — артикул без размера (безразмерный товар)."},
  { k: "offers_count", label: "Артикулов", num: true, render: cellFmts.int , tip: "Сколько карточек Ozon (offer_id) попало в строку товара."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название товара из строк детализации Ozon — первое непустое по группе за окно."},
  { k: "sells", label: "Продано, шт", num: true, render: cellFmts.int , tip: "Σ количества по строкам детализации, шт. Продажи гроссом, возвраты вынесены в отдельную колонку."},
  { k: "returns_qty", label: "Возвращено, шт", num: true, render: cellFmts.int , tip: "Σ return_qty по строкам детализации, шт — возвраты не уменьшают «Продано»."},
  { k: "postings", label: "Постингов", num: true, render: cellFmts.int , tip: "Число уникальных номеров постингов среди строк артикула за окно."},
  { k: "seller_total", label: "Продажи (цена×кол-во)", num: true, render: cellFmts.money , tip: "Σ «цена продавца × количество» по строкам детализации, руб — без скидок Ozon."},
  { k: "amount", label: "Реализовано", num: true, render: cellFmts.money , tip: "Σ суммы продажи (delivery_commission.amount) — база, из которой Ozon считает комиссию."},
  { k: "commission", label: "Комиссия", num: true, render: cellFmts.moneyCls , tip: "Σ комиссии Ozon по строкам детализации. Хранится в минус, поэтому в таблице красная."},
  { k: "services", label: "Услуги", num: true, render: cellFmts.moneyCls , tip: "Σ standard_fee (стандартных услуг) по строкам детализации, в минус."},
  { k: "storage", label: "Хранение", num: true, render: cellFmts.moneyCls , tip: "Стоимость размещения на складах Ozon за окно из отчёта placement/by-products. Начисления хранятся в минус."},
  { k: "income", label: "К перечислению", num: true, render: cellFmts.money , tip: "Σ «к перечислению» по строкам детализации; возвраты по постингам уже вычтены. Свод отсортирован по этой сумме."},
  { k: "ops_count", label: "Операций", num: true, render: cellFmts.int , tip: "Число строк детализации (операций), попавших на артикул за окно."},
  { k: "buyout_sum", label: "Сумма выкупов", num: true, render: cellFmts.money , tip: "Σ сумм выкупов из отчёта /v1/finance/products/buyout. Даты у выкупов нет — суммируется вся таблица."},
  { k: "buyout_percent", label: "Выкуп, %", num: true, render: cellFmts.pct , tip: "Выкуп, %: сумма выкупов ÷ «цена × количество» (колонка «Продажи (цена×кол-во)») × 100."},
];

const wbDetailCompareHeaders = [
  { k: "sells_pp", label: "Пред. период: Продано, шт", num: true, render: cellFmts.int, tip: "Продано, шт за предыдущий период той же длительности." },
  { k: "revenue_pp", label: "Пред. период: Реализовано", num: true, render: cellFmts.money, tip: "«Реализовано» за предыдущий период той же длительности." },
  { k: "commission_pp", label: "Пред. период: Комиссия", num: true, render: cellFmts.money, tip: "Комиссия WB за предыдущий период." },
  { k: "for_pay_pp", label: "Пред. период: К перечислению", num: true, render: cellFmts.money, tip: "«К перечислению» за предыдущий период — база для Δ." },
  { k: "logistics_pp", label: "Пред. период: Доставка", num: true, render: cellFmts.money, tip: "Платы за доставку за предыдущий период." },
  { k: "storage_pp", label: "Пред. период: Хранение (оц)", num: true, render: cellFmts.money, tip: "Оценка хранения за предыдущий период." },
  { k: "delta_ru", label: "Δ К перечислению, руб", num: true, render: cellFmts.moneyCls, tip: "Изменение «К перечислению», ₽: текущий период минус предыдущий." },
  { k: "delta_pct", label: "Δ К перечислению, %", num: true, render: cellFmts.signedPct, tip: "Изменение «К перечислению» в % к предыдущему периоду. Пусто, если в прошлом периоде значения не было." },
];

const ozDetailCompareHeaders = [
  { k: "sells_pp", label: "Пред. период: Продано, шт", num: true, render: cellFmts.int, tip: "Продано, шт за предыдущий период той же длительности." },
  { k: "seller_total_pp", label: "Пред. период: Продажи (цена×кол-во)", num: true, render: cellFmts.money, tip: "«Продажи (цена×кол-во)» за предыдущий период." },
  { k: "amount_pp", label: "Пред. период: Реализовано", num: true, render: cellFmts.money, tip: "«Реализовано» за предыдущий период." },
  { k: "commission_pp", label: "Пред. период: Комиссия", num: true, render: cellFmts.moneyCls, tip: "Комиссия Ozon за предыдущий период." },
  { k: "services_pp", label: "Пред. период: Услуги", num: true, render: cellFmts.moneyCls, tip: "Услуги Ozon за предыдущий период." },
  { k: "income_pp", label: "Пред. период: К перечислению", num: true, render: cellFmts.money, tip: "«К перечислению» за предыдущий период — база для Δ." },
  { k: "delta_ru", label: "Δ К перечислению, руб", num: true, render: cellFmts.moneyCls, tip: "Изменение «К перечислению», ₽: текущий период минус предыдущий." },
  { k: "delta_pct", label: "Δ К перечислению, %", num: true, render: cellFmts.signedPct, tip: "Изменение «К перечислению» в % к предыдущему периоду. Пусто, если в прошлом периоде значения не было." },
];

const ozPlacementRowHeaders = [
  { k: "date", label: "Дата", num: true, render: cellFmts.text , tip: "Дата начисления из отчёта «Стоимость размещения» (/v1/report/placement/by-products). Одна строка = один SKU на одном складе в этот день."},
  { k: "offer_id", label: "Артикул", render: cellFmts.text , tip: "Ваш артикул (offer_id) из отчёта Ozon, обычно с размером. В сводной таблице такие артикулы сворачиваются в базовый."},
  { k: "sku", label: "SKU", render: cellFmts.text , tip: "SKU Ozon — идентификатор товара в базе Ozon, не штрихкод. Связан с артикулом через детализацию продаж."},
  { k: "warehouse", label: "Склад", render: cellFmts.text , tip: "Склад из отчёта (например, «Павловская Слобода (доставка)»). Входит в ключ строки: тот же SKU на другом складе — другая строка."},
  { k: "paid_quantity", label: "Платных экз.", num: true, render: cellFmts.int , tip: "«Кол-во платных экземпляров»: объём сверх бесплатных лимитов Ozon, за который платит склад. Не всё количество товара на складе."},
  { k: "paid_volume", label: "Платный объём, мл", num: true, render: cellFmts.num , tip: "«Платный объём в миллилитрах» из отчёта. В сводной таблице по артикулу складывается по всем SKU, складам и дням."},
  { k: "storage", label: "Начислено", num: true, render: cellFmts.moneyCls , tip: "«Начисленная стоимость размещения» за день. Хранится со знаком минус (расход), поэтому суммы отрицательные и красные."},
];

const ozPlacementSummaryHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Базовый артикул: артикулы разных размеров свёрнуты в одну строку. В режиме «по размерам» — полный артикул."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер, выделенный из артикула Ozon. Заполняется только в режиме «в разрезе размеров»."},
  { k: "sizes_count", label: "Размеров", num: true, render: cellFmts.int , tip: "Сколько разных размеров свёрнуто в строку товара. 1 — артикул без размера (безразмерный товар)."},
  { k: "offers_count", label: "Артикулов", num: true, render: cellFmts.int , tip: "Сколько карточек Ozon (offer_id) попало в строку товара."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Первый попавшийся полный артикул группы (обычно с размером) — служебное поле группировки, не название товара из ЛК."},
  { k: "days", label: "Дней хранения", num: true, render: cellFmts.int , tip: "Сколько уникальных дней были начисления по артикулу за окно. Не сумма дней по складам и не длина окна."},
  { k: "paid_quantity", label: "Платных экз.", num: true, render: cellFmts.int , tip: "Сумма платных экземпляров по всем SKU, складам и дням окна. В строке итогов суммируется."},
  { k: "paid_volume", label: "Платный объём, мл", num: true, render: cellFmts.num , tip: "Сумма платного объёма (мл) по всем SKU, складам и дням окна."},
  { k: "storage", label: "Начислено", num: true, render: cellFmts.moneyCls , tip: "Сумма начислений за размещение по группе, руб. Знак минус (расход). Строки отсортированы по возрастанию: больше расход — выше."},
  { k: "ops_count", label: "Операций", num: true, render: cellFmts.int , tip: "Число строк отчёта в группе = дата × SKU × склад. В строке итогов не суммируется."},
];

const ozCashflowHeaders = [
  { k: "period_begin", label: "Период с", render: cellFmts.text , tip: "Начало расчётного периода из отчёта «Движение средств» (/v1/finance/cash-flow-statement/list). Это ключ строки в базе: повторная загрузка перезаписывает период."},
  { k: "period_end", label: "Период по", render: cellFmts.text , tip: "Конец того же периода. В выборку попадают и периоды, пересекающиеся с окном: period_end ≥ дата с, period_begin ≤ дата по."},
  { k: "begin_balance", label: "Баланс на начало", num: true, render: cellFmts.money , tip: "Остаток на начало периода (begin_balance_amount) по данным Ozon. В строке итогов не суммируется — сумма остатков бессмысленна."},
  { k: "payments_amount", label: "Выплаты на р/с", num: true, render: cellFmts.moneyCls , tip: "Сумма первой выплаты из массива payments (payments[0].payment). Хранится отрицательной: «фактически получено» в шапке = −сумма колонки."},
  { k: "delivery_total", label: "Логистика", num: true, render: cellFmts.money , tip: "Итог блока delivery отчёта за период (delivery.total), без разбивки по услугам. Знак берётся из отчёта Ozon без пересчёта."},
  { k: "return_total", label: "Возвраты", num: true, render: cellFmts.moneyCls , tip: "Итог блока return (return.total) — возвраты покупателей за период, сумма возвратов покупателю."},
  { k: "services_total", label: "Услуги", num: true, render: cellFmts.moneyCls , tip: "Итог блока services (services.total): агрегированная сумма платных услуг Ozon за период, детализация по видам услуг здесь отсутствует."},
  { k: "others_total", label: "Прочее", num: true, render: cellFmts.moneyCls , tip: "Итог блока others (others.total) — прочие операции и удержания, не попавшие в доставку, возвраты и услуги."},
  { k: "end_balance", label: "Баланс на конец", num: true, render: cellFmts.money , tip: "Остаток на конец периода (end_balance_amount). Не суммируется в итогах и не участвует в расчёте «фактически получено»."},
];

// Колонки маржинальной воронки. Порядок = порядок по умолчанию; видимость по
// умолчанию (def) — из columns.json (dicts["_FUNNEL_COL_DEFAULTS"] → margin-funnel).
const funnelHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул поставщика в срезе воронки продаж WB. Один товар — одна строка, независимо от числа размеров."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Берётся из воронки (поле title), при отсутствии — из каталога товаров. Смотрите также колонку «Название из воронки»."},
  { k: "views", label: "Просмотры", num: true, render: cellFmts.int , tip: "Просмотры карточки за срез воронки (openCount). Знаменатель всех наших конверсий в этой таблице."},
  { k: "opens", label: "Открытия", num: true, render: cellFmts.int , tip: "Открытия карточки (openCardCount) — метрика WB, может отличаться от просмотров."},
  { k: "adds", label: "В корзину", num: true, render: cellFmts.int , tip: "Добавления в корзину (cartCount) за срез. Товар в корзине, но не заказанный — потенциальный спрос."},
  { k: "orders", label: "Заказы", num: true, render: cellFmts.int , tip: "Заказы покупателей (orderCount), включая те, что позже отменили. Факт выкупа — отдельная колонка."},
  { k: "cancelled", label: "Отмены", num: true, render: cellFmts.int , tip: "Отменённые заказы (cancelCount). Высокая доля к заказам — признак мыльного спроса или проблем с описанием."},
  { k: "buyouts", label: "Выкупы", num: true, render: cellFmts.int , tip: "Выкупы (buyoutCount): заказы, которые покупатель забрал. Это фактические продажи по воронке."},
  { k: "cart_pct", label: "В корзину, %", num: true, render: cellFmts.pct , tip: "Наш расчёт: добавления в корзину ÷ просмотры × 100 за срез."},
  { k: "order_pct", label: "Заказы, %", num: true, render: cellFmts.pct , tip: "Наш расчёт: заказы ÷ просмотры × 100. Не путать с конверсией, посчитанной WB в колонках conv_*."},
  { k: "avg_price", label: "Ср. цена", num: true, render: cellFmts.money , tip: "Средняя цена заказа из воронки (avgPrice). Если выручка пустая, она же используется для оценки выручки."},
  { k: "revenue", label: "Выручка (оценка)", num: true, render: cellFmts.money , tip: "Сумма заказов из воронки (orderSum). Если она нулевая, берётся ср. цена × заказы. Расходов WB в воронке нет."},
  { k: "net_cost", label: "Себестоимость", num: true, render: cellFmts.money , tip: "Себестоимость единицы из каталога товаров по этому артикулу."},
  { k: "margin", label: "Маржа (оц.)", num: true, render: cellFmts.moneyCls , tip: "Оценка ДО расходов WB: выручка (или ср. цена × заказы) − себестоимость × заказы. Комиссия, логистика и хранение здесь не учтены."},
  { k: "margin_pct", label: "Маржа, %", num: true, render: cellFmts.pct , tip: "Оценочная маржа ÷ выручка × 100. Из-за отсутствия расходов WB завышает реальную рентабельность."},
  { k: "storage_est", label: "Хранение (оц.)", num: true, render: cellFmts.money , tip: "Оценка платы за хранение по этому артикулу: безартикульные платы WB разносятся по «объём × тариф × остаток». В маржу не входит."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , tip: "Код номенклатуры WB (nmId) из среза воронки — по нему WB отдаёт метрики."},
  { k: "title", label: "Название из воронки", render: cellFmts.text , tip: "Название карточки так, как оно загружено на WB. Отличие от «Наименования» = карточка переименована или каталог устарел."},
  { k: "subject_id", label: "ID предмета", render: cellFmts.text , tip: "Идентификатор предмета WB. Одинаковый subject_id у товаров одной категории — полезно для группировки."},
  { k: "subject_name", label: "Предмет", render: cellFmts.text , tip: "Предмет WB (например «Носки») — категория карточки."},
  { k: "brand_name", label: "Бренд", render: cellFmts.text , tip: "Бренд по данным карточки WB в срезе воронки."},
  { k: "tags", label: "Теги", render: cellFmts.text , tip: "Теги карточки, которые WB отдаёт в срезе воронки. Пусто, если продавец теги не проставил."},
  { k: "add_to_wishlist", label: "В избранное", num: true, render: cellFmts.int , tip: "Добавления в избранное/закладки за срез (addToWishlist). Метрика интереса без заказа."},
  { k: "avg_orders_per_day", label: "Заказов в день", num: true, render: numDec(2) , tip: "Среднее число заказов в день по карточке за срез, метрика WB."},
  { k: "cancel_sum", label: "Отмены, руб", num: true, render: cellFmts.money , tip: "Сумма отменённых заказов в рублях (cancelSum) за срез."},
  { k: "buyout_sum", label: "Сумма выкупов, руб", num: true, render: cellFmts.money , tip: "Сумма выкупленных заказов в рублях (buyoutSum) — фактические деньги воронки."},
  { k: "share_order_percent", label: "Доля заказов, %", num: true, render: cellFmts.pct , tip: "Доля заказов карточки в заказах её категории, метрика WB. Показывает позицию среди конкурентов."},
  { k: "conv_to_cart_percent", label: "В корзину (воронка WB), %", num: true, render: cellFmts.pct , tip: "Конверсия в корзину, посчитанная WB (addToCartPercent). Отличается от нашей «В корзину, %» из-за другой базы знаменателя."},
  { k: "conv_cart_to_order_percent", label: "Корзина→Заказ, %", num: true, render: cellFmts.pct , tip: "Конверсия корзина→заказ по расчёту WB (cartToOrderPercent). Низкая — обычно вопрос цены или описания."},
  { k: "conv_buyout_percent", label: "Выкуп, %", num: true, render: cellFmts.pct , tip: "Доля выкупов среди заказов по расчёту WB (buyoutPercent). Главный сигнал качества спроса."},
  { k: "localization_percent", label: "Локализация, %", num: true, render: cellFmts.pct , tip: "Доля локализованного товара, метрика WB. Выше — лучше позиции в выдаче."},
  { k: "stock_wb", label: "Остаток WB, шт", num: true, render: cellFmts.int , tip: "Остаток на складах WB на момент среза воронки (product.stocks.wb). Может отличаться от данных «ВБ Остатки»."},
  { k: "stock_mp", label: "Остаток МП, шт", num: true, render: cellFmts.int , tip: "Остаток, который WB отдаёт по карточке (product.stocks.mp) — снимок на дату среза."},
  { k: "stock_balance_sum", label: "Остаток (баланс), руб", num: true, render: cellFmts.money , tip: "Оценка стоимости остатка в рублях, которую WB рассчитывает по своим тарифам (stocks.balanceSum). Не равна нашей себестоимости."},
  { k: "product_rating", label: "Рейтинг товара", num: true, render: numDec(1) , tip: "Рейтинг карточки WB по шкале 1..5 — в основном по качеству и поставкам. 0 = данных нет."},
  { k: "feedback_rating", label: "Рейтинг отзывов", num: true, render: numDec(2) , tip: "Средняя оценка по отзывам покупателей 1..5 из воронки. Используется автопилотом: ценный товар не скидываем."},
  { k: "time_to_ready_min", label: "До готовности, мин", num: true, render: cellFmts.int , tip: "Срок сборки заказа на складе WB, переведённый в минуты (дни×1440 + часы×60 + минуты). Показывает скорость отгрузок."},
  { k: "wb_club_order_count", label: "WB Клуб: заказы", num: true, render: cellFmts.int , tip: "Заказы, оформленные с подпиской WB Клуб (блок wbClub воронки). Обычно дороже и стабильнее."},
  { k: "wb_club_order_sum", label: "WB Клуб: заказы, руб", num: true, render: cellFmts.money , tip: "Сумма заказов WB Клуб в рублях за срез."},
  { k: "wb_club_buyout_count", label: "WB Клуб: выкупы", num: true, render: cellFmts.int , tip: "Выкупы среди заказов WB Клуб. Разница с заказами — отмены и невыкупы."},
  { k: "wb_club_buyout_sum", label: "WB Клуб: выкупы, руб", num: true, render: cellFmts.money , tip: "Сумма выкупов WB Клуб в рублях за срез."},
  { k: "wb_club_cancel_count", label: "WB Клуб: отмены", num: true, render: cellFmts.int , tip: "Отменённые заказы WB Клуб за срез."},
  { k: "wb_club_cancel_sum", label: "WB Клуб: отмены, руб", num: true, render: cellFmts.money , tip: "Сумма отменённых заказов WB Клуб в рублях."},
  { k: "wb_club_avg_price", label: "WB Клуб: ср. цена", num: true, render: cellFmts.money , tip: "Средняя цена заказа у подписчиков WB Клуб — обычно выше, чем у остальных."},
  { k: "wb_club_buyout_percent", label: "WB Клуб: выкуп, %", num: true, render: cellFmts.pct , tip: "Доля выкупов среди заказов WB Клуб. Обычно выше общей конверсии — качественная аудитория."},
  { k: "wb_club_avg_orders_per_day", label: "WB Клуб: заказов в день", num: true, render: numDec(2) , tip: "Среднее число заказов в день у подписчиков WB Клуб."},
  { k: "past_views", label: "Пред. период: просмотры", num: true, render: cellFmts.int , tip: "Просмотры за предыдущий период по данным WB (statistic.past), а не пересчёт по нашей базе."},
  { k: "past_adds", label: "Пред. период: в корзину", num: true, render: cellFmts.int , tip: "Добавления в корзину за предыдущий период по данным WB."},
  { k: "past_orders", label: "Пред. период: заказы", num: true, render: cellFmts.int , tip: "Заказы за предыдущий период по данным WB."},
  { k: "past_cancelled", label: "Пред. период: отмены", num: true, render: cellFmts.int , tip: "Отмены за предыдущий период по данным WB."},
  { k: "past_buyouts", label: "Пред. период: выкупы", num: true, render: cellFmts.int , tip: "Выкупы за предыдущий период по данным WB."},
  { k: "past_revenue", label: "Пред. период: выручка", num: true, render: cellFmts.money , tip: "Сумма заказов за предыдущий период по данным WB."},
  { k: "past_buyout_sum", label: "Пред. период: выкуп, руб", num: true, render: cellFmts.money , tip: "Сумма выкупов за предыдущий период по данным WB."},
  { k: "past_cancel_sum", label: "Пред. период: отмены, руб", num: true, render: cellFmts.money , tip: "Сумма отмен за предыдущий период по данным WB."},
  { k: "past_avg_price", label: "Пред. период: ср. цена", num: true, render: cellFmts.money , tip: "Средняя цена заказа за предыдущий период по данным WB."},
  { k: "dy_views", label: "Динамика просмотров, %", num: true, render: cellFmts.signedPct , tip: "Изменение просмотров к предыдущему периоду в процентах — метрика WB, плюс = рост."},
  { k: "dy_adds", label: "Динамика корзины, %", num: true, render: cellFmts.signedPct , tip: "Изменение добавлений в корзину к предыдущему периоду, % — метрика WB."},
  { k: "dy_orders", label: "Динамика заказов, %", num: true, render: cellFmts.signedPct , tip: "Изменение числа заказов к предыдущему периоду, % — метрика WB."},
  { k: "dy_cancelled", label: "Динамика отмен, %", num: true, render: cellFmts.signedPct , tip: "Изменение числа отмен к предыдущему периоду, % — метрика WB."},
  { k: "dy_buyouts", label: "Динамика выкупов, %", num: true, render: cellFmts.signedPct , tip: "Изменение числа выкупов к предыдущему периоду, % — метрика WB."},
  { k: "dy_revenue", label: "Динамика выручки, %", num: true, render: cellFmts.signedPct , tip: "Изменение суммы заказов к предыдущему периоду, % — метрика WB."},
  { k: "dy_avg_price", label: "Динамика ср. цены, %", num: true, render: cellFmts.signedPct , tip: "Изменение средней цены заказа к предыдущему периоду, % — метрика WB."},
];

function ownerCol() {
  return { k: "owner", label: "Владелец", render: cellFmts.text, tip: "Фирма · маркетплейс. Видна при сравнении продаж между кабинетами (links)." };
}

const FUNNEL_FOOT_SUM = [
  "views", "opens", "adds", "orders", "cancelled", "buyouts", "revenue",
  "storage_est", "margin", "add_to_wishlist", "cancel_sum", "buyout_sum",
  "stock_wb", "stock_mp", "stock_balance_sum",
  "wb_club_order_count", "wb_club_order_sum", "wb_club_buyout_count",
  "wb_club_buyout_sum", "wb_club_cancel_count", "wb_club_cancel_sum",
  "past_views", "past_adds", "past_orders", "past_cancelled", "past_buyouts",
  "past_revenue", "past_buyout_sum", "past_cancel_sum",
];
const FUNNEL_FOOT_AVG = {
  net_cost: 2, avg_price: null, margin_pct: "pct",
  cart_pct: "pct", order_pct: "pct", avg_orders_per_day: 2,
  share_order_percent: "pct", conv_to_cart_percent: "pct",
  conv_cart_to_order_percent: "pct", conv_buyout_percent: "pct",
  localization_percent: "pct", product_rating: 1, feedback_rating: 2,
  time_to_ready_min: 0, wb_club_avg_price: null, wb_club_buyout_percent: "pct",
  wb_club_avg_orders_per_day: 2, past_avg_price: null,
  dy_views: "pct", dy_adds: "pct", dy_orders: "pct", dy_cancelled: "pct",
  dy_buyouts: "pct", dy_revenue: "pct", dy_avg_price: "pct",
};

function marginFunnelFooters(rows) {
  if (!rows || !rows.length) return null;
  const t = {};
  for (const k of FUNNEL_FOOT_SUM) t[k] = _footSum(rows, k);
  for (const k of Object.keys(FUNNEL_FOOT_AVG)) {
    const v = _footAvg(rows, k, FUNNEL_FOOT_AVG[k]);
    if (v) t[k] = v;
  }
  return t;
}

async function renderMarginFunnel(p) {
  const compare = /compare=1/.test(p || "");
  const linked = /links=/.test(p || "");
  const data = await api("/margin/funnel" + p);
  // Значения прошлых периодов — второй строкой в ячейке самого поля (T-75),
  // отдельных колонок сравнения нет.
  setColViewDyn("margin-funnel", []);
  let headers = colViewHeaders("margin-funnel", funnelHeaders);
  if (compare) headers = cmpInlineHeaders(headers, data.compare_meta);
  if (linked) headers = [ownerCol()].concat(headers);
  const footers = marginFunnelFooters(data.rows || []);
  if (footers && data.totals) {
    // Итоги прошлых периодов — для второй строки ячейки «Итого».
    for (const c of ((data.compare_meta && data.compare_meta.columns) || [])) {
      if (Object.prototype.hasOwnProperty.call(data.totals, c.k)) {
        footers[c.k] = data.totals[c.k];
      }
    }
  }
  pagedTable($("#marginFunnelTable"), headers, data.rows || [], footers, null, colViewPinKeys("margin-funnel"));
  const cp = colViewParam("margin-funnel", cmpExportKeys(headers, data.compare_meta));
  $("#exportMarginFunnel").href = "/api/export/margin/funnel" + p + (cp ? (p ? "&" : "?") + cp : "");
  const msg = statusEl();
  const warn = document.getElementById("marginFunnelPeriodWarn");
  if (data.articles) {
    funnelArtsMenu.setInfo(data.articles);
    funnelArtsMenu.updateButton();
    funnelArtsMenu.syncNote();
  }
  const artsMsg = (data.articles && data.articles.tokens)
    ? " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens) : "";
  const cmpPeriods = (data.compare_meta && data.compare_meta.periods) || [];
  const cmpMissing = compare ? cmpPeriods.filter((w) => !w.available) : [];
  let cmpMsg = "";
  if (compare) {
    cmpMsg = cmpPeriods.length
      ? "сравнение: " + cmpPeriods.map(
        (w) => w.label + " (" + w.date_from + "…" + w.date_to + ")"
          + (w.available ? "" : " — нет среза")).join("; ")
      : "для сравнения нужны поля и периоды";
  }
  const tail = cmpMsg ? " · " + cmpMsg : (linked ? " · сравнение связок" : "");
  let warnText = "";
  const zeroWhy = (data.rows && data.rows.length)
    ? "" : artsEmptyReason(tabLike("marginFunnelLike"), data.articles);
  if (zeroWhy) {
    msg.textContent = zeroWhy + " · воронка " +
      ((data.snapshot_from && data.snapshot_to)
        ? data.snapshot_from + " … " + data.snapshot_to
        : "не загружена (WB API ▸ Воронка продаж)") + tail;
  } else if (data.snapshot_from && data.snapshot_to) {
    msg.textContent = "Срез воронки за " + data.snapshot_from + " … " + data.snapshot_to +
      (data.matched ? "" : " (запрошено " + data.date_from + " — " + data.date_to + ")") +
      tail + artsMsg;
    if (!data.matched && data.rows && data.rows.length) {
      warnText = "В базе нет среза точно за " + data.date_from + " — " + data.date_to
        + ". Показан срез " + data.snapshot_from + " — " + data.snapshot_to
        + " (итоги — по нему). Чтобы увидеть свой период, нажмите «Обновить базу» в шапке.";
    }
  } else {
    msg.textContent = "Нет данных. Сначала скачайте WB API ▸ Воронка продаж." + tail + artsMsg;
  }
  if (cmpMissing.length && data.rows && data.rows.length) {
    warnText += (warnText ? " " : "")
      + "Нет сохранённого среза для сравнения: "
      + cmpMissing.map((w) => w.label + " (" + w.date_from + "…" + w.date_to + ")").join("; ")
      + ". Колонки этих периодов пустые.";
  }
  if (warn) {
    warn.style.display = warnText ? "block" : "none";
    warn.textContent = warnText;
  }
}

// ---- «Артикулы ▾» — список-фильтр, общий для нескольких таблиц ----------
// Меню как «PDF ▾» в «Потребности»: список (по одному в строке) + Excel.
// Список уходит на сервер параметром articles: артикулы/баркоды/nmID WB/
// артикулы Ozon резолвятся там; с фильтром поиска складывается через «И».
// makeArtsMenu() создаёт независимый фильтр на таблицу (свой LS-ключ).
const ARTS_EXCEL_URL = "/api/margin/articles-import";
const ARTS_PLACEHOLDER = "Артикулы — по одному в строке\n(можно баркоды, nmID WB и артикулы Ozon)";
const ARTS_TITLE = "Фильтр по списку артикулов (по одному в строке), баркодов, nmID WB и артикулов Ozon — из текста или Excel";

function makeArtsMenu(cfg) {
  // cfg = { key, btnId, menuId, panelId, viewPanelId, tab, emptyNote }
  const emptyNote = cfg.emptyNote || "Список пуст — таблица без фильтра по списку.";
  let info = null;

  function list() {
    try {
      const a = JSON.parse(localStorage.getItem(cfg.key) || "[]");
      return Array.isArray(a) ? a.filter((x) => typeof x === "string" && x.trim()) : [];
    } catch (e) {
      return [];
    }
  }

  function set(values) {
    const out = [];
    const seen = new Set();
    for (const raw of values || []) {
      const v = String(raw == null ? "" : raw).trim();
      const key = v.toUpperCase();
      if (!v || seen.has(key)) continue;
      seen.add(key);
      out.push(v);
      if (out.length >= 3000) break;
    }
    try { localStorage.setItem(cfg.key, JSON.stringify(out)); } catch (e) { /* ignore */ }
    return out;
  }

  function param() {
    const a = list();
    return a.length ? a.join(",") : "";
  }

  function updateButton() {
    const btn = $("#" + cfg.btnId);
    if (!btn) return;
    const n = list().length;
    btn.textContent = n ? "Артикулы · " + fmt(n) + " \u25BE" : "Артикулы \u25BE";
    const known = (info && info.tokens === n)
      ? "\nРаспознано: " + fmt(info.matched) + " из " + fmt(info.tokens) : "";
    btn.title = n
      ? "Фильтр по списку: " + fmt(n) + " знач. — артикулы, баркоды, nmID WB или артикулы Ozon" + known
      : ARTS_TITLE;
    btn.classList.toggle("active", n > 0);
  }

  function statusText() {
    const n = list().length;
    if (!n) return emptyNote;
    if (!info || info.tokens !== n) return "В списке: " + fmt(n) + " — нажмите «" + (cfg.applyLabel || "Применить") + "».";
    const parts = ["Распознано: " + fmt(info.matched) + " из " + fmt(info.tokens)];
    if (info.unmatched && info.unmatched.length) {
      parts.push("не найдены: " + info.unmatched.join(", ")
        + (info.matched + info.unmatched.length < info.tokens ? " …" : ""));
    }
    return parts.join(" · ");
  }

  function note() {
    return document.querySelector("#" + cfg.panelId + " .margin-arts-note");
  }

  function syncNote() {
    const el = note();
    if (el) el.textContent = statusText();
  }

  function apply(text) {
    info = null;
    set(String(text || "").split(/[\r\n,;]+/));
    updateButton();
    build();
    loadTab(cfg.tab);
  }

  async function importExcel(file) {
    const el = note();
    const say = (t) => { if (el) el.textContent = t; };
    if (!/\.(xlsx|xlsm)$/i.test(String(file.name || ""))) {
      say("Нужен файл .xlsx со списком артикулов");
      return;
    }
    say("Читаю Excel: " + file.name + "…");
    try {
      const fd = new FormData();
      fd.append("file", file, file.name);
      const resp = await fetch(ARTS_EXCEL_URL, { method: "POST", body: fd });
      if (!resp.ok) {
        let detail = "HTTP " + resp.status;
        try {
          const j = await resp.json();
          if (j && j.detail) detail = j.detail;
        } catch (e) { /* не JSON — оставляем статус */ }
        throw new Error(detail);
      }
      const data = await resp.json();
      const panel = $("#" + cfg.panelId);
      const ta = panel && panel.querySelector("textarea.margin-arts-text");
      const cur = ta ? ta.value.split(/[\r\n,;]+/) : list();
      const merged = set(cur.concat(data.tokens || []));
      if (ta) ta.value = merged.join("\n");
      info = null;
      updateButton();
      say("Из файла добавлено: " + fmt((data.meta && data.meta.count) || (data.tokens || []).length)
        + " — применяю…");
      loadTab(cfg.tab);
    } catch (err) {
      say("Excel не загрузился: " + err.message);
    }
  }

  function build() {
    const panel = $("#" + cfg.panelId);
    if (!panel) return;
    panel.innerHTML = "";

    const ta = document.createElement("textarea");
    ta.className = "margin-arts-text";
    ta.rows = 6;
    ta.placeholder = ARTS_PLACEHOLDER;
    ta.value = list().join("\n");
    panel.appendChild(ta);

    // Как список складывается с поиском — иначе пустая таблица при
    // заполненном поиске выглядит как ошибка (T-69).
    const hint = document.createElement("div");
    hint.className = "margin-arts-hint";
    hint.textContent = "Складывается с поиском через «И»: строка должна пройти оба фильтра.";
    panel.appendChild(hint);

    const dz = document.createElement("div");
    dz.className = "pdf-drop";
    dz.textContent = "Excel со списком: перетащите файл сюда или нажмите";
    dz.title = "Файл .xlsx: берутся первый столбец и колонки "
      + "«Артикул / Баркод / Штрихкод / nmID / SKU / Ozon»";
    const inp = document.createElement("input");
    inp.type = "file";
    inp.accept = ".xlsx,.xlsm";
    inp.className = "hidden";
    dz.addEventListener("click", () => inp.click());
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("over");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("over"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("over");
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) importExcel(f);
    });
    inp.addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) importExcel(f);
      e.target.value = ""; // тот же файл можно выбрать повторно
    });
    panel.appendChild(dz);
    panel.appendChild(inp);

    const noteEl = document.createElement("div");
    noteEl.className = "margin-arts-note";
    noteEl.textContent = statusText();
    panel.appendChild(noteEl);

    const row = document.createElement("div");
    row.className = "margin-arts-actions";
    const go = document.createElement("button");
    go.type = "button";
    go.className = "btn btn-primary";
    go.textContent = "Применить";
    go.addEventListener("click", () => apply(ta.value));
    const clr = document.createElement("button");
    clr.type = "button";
    clr.className = "btn";
    clr.textContent = "Очистить";
    clr.disabled = !list().length;
    clr.addEventListener("click", () => {
      ta.value = "";
      apply("");
    });
    row.appendChild(go);
    row.appendChild(clr);
    panel.appendChild(row);
  }

  function init() {
    const btn = $("#" + cfg.btnId);
    const menu = $("#" + cfg.menuId);
    const panel = $("#" + cfg.panelId);
    if (!btn || !menu || !panel) return;
    menu.addEventListener("click", (e) => e.stopPropagation());
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const wasHidden = panel.classList.contains("hidden");
      const vp = cfg.viewPanelId ? $("#" + cfg.viewPanelId) : null;
      if (vp) vp.classList.add("hidden");
      if (wasHidden) {
        build();
        panel.classList.remove("hidden");
      } else {
        panel.classList.add("hidden");
      }
    });
    document.addEventListener("click", () => panel.classList.add("hidden"));
    updateButton();
  }

  return {
    list, set, param, updateButton, statusText, note, syncNote,
    apply, importExcel, build, init,
    setInfo(v) { info = v; },
  };
}

// «Детализация Продаж WB» — исторический ключ marginDetailArticles.
const marginArtsMenu = makeArtsMenu({
  key: "marginDetailArticles",
  btnId: "btnMarginDetailArts", menuId: "marginDetailArtsMenu",
  panelId: "marginDetailArtsPanel", viewPanelId: "marginDetailViewPanel",
  tab: "margin-detail",
});

function marginArtsList() { return marginArtsMenu.list(); }
function setMarginArts(values) { return marginArtsMenu.set(values); }
function marginArtsParam() { return marginArtsMenu.param(); }
function updateMarginArtsButton() { marginArtsMenu.updateButton(); }
function syncMarginArtsNote() { marginArtsMenu.syncNote(); }
function buildMarginArtsMenu() { marginArtsMenu.build(); }
function initMarginArtsMenu() { marginArtsMenu.init(); }

// «Анализ Продаж OZON» — список «Артикулы ▾».
const ozMarginArtsMenu = makeArtsMenu({
  key: "marginOzonDetailArticles",
  btnId: "btnMarginOzonArts", menuId: "marginOzonArtsMenu",
  panelId: "marginOzonArtsPanel", viewPanelId: "marginOzonDetailViewPanel",
  tab: "margin-ozon-detail",
});

// «Воронка Продаж WB» — список «Артикулы ▾».
const funnelArtsMenu = makeArtsMenu({
  key: "marginFunnelArticles",
  btnId: "btnMarginFunnelArts", menuId: "marginFunnelArtsMenu",
  panelId: "marginFunnelArtsPanel", viewPanelId: "marginFunnelViewPanel",
  tab: "margin-funnel",
});

// «Детализация продаж WB» (API) — список «Артикулы ▾».
const wbDetailArtsMenu = makeArtsMenu({
  key: "wbDetailArticles",
  btnId: "btnWbDetailArts", menuId: "wbDetailArtsMenu",
  panelId: "wbDetailArtsPanel", viewPanelId: "wbDetailViewPanel",
  tab: "wb-detail",
});

// «Детализация реализаций Ozon» (API) — список «Артикулы ▾».
const ozDetailArtsMenu = makeArtsMenu({
  key: "ozDetailArticles",
  btnId: "btnOzDetailArts", menuId: "ozDetailArtsMenu",
  panelId: "ozDetailArtsPanel", viewPanelId: "ozDetailViewPanel",
  tab: "oz-detail",
});

// «Автопилот цен» — список «Артикулы ▾» (клиентский фильтр, WB и Ozon).
const pricingArtsMenu = makeArtsMenu({
  key: "pricingArticles",
  btnId: "btnPricingArts", menuId: "pricingArtsMenu",
  panelId: "pricingArtsPanel", viewPanelId: "pricingViewPanel",
  tab: "pricing",
});

// «Потребность в товаре» — список «Артикулы ▾» (серверный фильтр articles).
const replenishArtsMenu = makeArtsMenu({
  key: "replenishArticles",
  btnId: "btnReplenishArts", menuId: "replenishArtsMenu",
  panelId: "replenishArtsPanel", viewPanelId: "replenishViewPanel",
  tab: "replenish",
});

// «Упаковочный лист» — тот же список «Артикулы ▾», что в детализациях:
// фильтрует черновик на сервере и попадает в экспорт вместе с ним.
const packingArtsMenu = makeArtsMenu({
  key: "packingArticles",
  btnId: "btnPackingArts", menuId: "packingArtsMenu",
  panelId: "packingArtsPanel", viewPanelId: "whPackingViewPanel",
  tab: "wh-packing", applyLabel: "Сформировать черновик",
});

// T-115: тот же «Артикулы ▾» в остальных табличных разделах. У каждого меню
// свой LS-ключ (списки не смешиваются) и своя вкладка для «Применить».
const productArtsMenu = makeArtsMenu({
  key: "productArticles",
  btnId: "btnProductsArts", menuId: "productsArtsMenu",
  panelId: "productsArtsPanel", viewPanelId: "productsViewPanel",
  tab: "products",
});
const wbCardsArtsMenu = makeArtsMenu({
  key: "wbCardsArticles",
  btnId: "btnWbCardsArts", menuId: "wbCardsArtsMenu",
  panelId: "wbCardsArtsPanel", viewPanelId: "wbCardsViewPanel",
  tab: "wb-cards",
});
const ozCardsArtsMenu = makeArtsMenu({
  key: "ozCardsArticles",
  btnId: "btnOzCardsArts", menuId: "ozCardsArtsMenu",
  panelId: "ozCardsArtsPanel", viewPanelId: "ozCardsViewPanel",
  tab: "oz-cards",
});
const wbStockArtsMenu = makeArtsMenu({
  key: "wbStockArticles",
  btnId: "btnWbStockArts", menuId: "wbStockArtsMenu",
  panelId: "wbStockArtsPanel", viewPanelId: "wbStockViewPanel",
  tab: "wb-stock",
});
const ozStockArtsMenu = makeArtsMenu({
  key: "ozStockArticles",
  btnId: "btnOzStockArts", menuId: "ozStockArtsMenu",
  panelId: "ozStockArtsPanel", viewPanelId: "ozStockViewPanel",
  tab: "oz-stock",
});
const wbFunnelArtsMenu = makeArtsMenu({
  key: "wbFunnelArticles",
  btnId: "btnWbFunnelArts", menuId: "wbFunnelArtsMenu",
  panelId: "wbFunnelArtsPanel", viewPanelId: "wbFunnelViewPanel",
  tab: "wb-funnel",
});
const wbSalesArtsMenu = makeArtsMenu({
  key: "wbSalesArticles",
  btnId: "btnWbSalesArts", menuId: "wbSalesArtsMenu",
  panelId: "wbSalesArtsPanel", viewPanelId: "wbSalesViewPanel",
  tab: "wb-sales",
});
const ozRealArtsMenu = makeArtsMenu({
  key: "ozRealArticles",
  btnId: "btnOzRealArts", menuId: "ozRealArtsMenu",
  panelId: "ozRealArtsPanel", viewPanelId: "ozRealizationViewPanel",
  tab: "oz-realization",
});
const wbPricesArtsMenu = makeArtsMenu({
  key: "wbPricesArticles",
  btnId: "btnWbPricesArts", menuId: "wbPricesArtsMenu",
  panelId: "wbPricesArtsPanel", viewPanelId: "wbPricesViewPanel",
  tab: "wb-prices",
});
const ozPricesArtsMenu = makeArtsMenu({
  key: "ozPricesArticles",
  btnId: "btnOzPricesArts", menuId: "ozPricesArtsMenu",
  panelId: "ozPricesArtsPanel", viewPanelId: "ozPricesViewPanel",
  tab: "oz-prices",
});
const wbStorageArtsMenu = makeArtsMenu({
  key: "wbStorageArticles",
  btnId: "btnWbStorageArts", menuId: "wbStorageArtsMenu",
  panelId: "wbStorageArtsPanel", viewPanelId: "wbStorageViewPanel",
  tab: "wb-storage",
});
const ozPlacementArtsMenu = makeArtsMenu({
  key: "ozPlacementArticles",
  btnId: "btnOzPlacementArts", menuId: "ozPlacementArtsMenu",
  panelId: "ozPlacementArtsPanel", viewPanelId: "ozPlacementViewPanel",
  tab: "oz-placement",
});
const ozAccrualArtsMenu = makeArtsMenu({
  key: "ozAccrualArticles",
  btnId: "btnOzAccrualArts", menuId: "ozAccrualArtsMenu",
  panelId: "ozAccrualArtsPanel", viewPanelId: "ozAccrualViewPanel",
  tab: "oz-accrual",
});
const salesArtsMenu = makeArtsMenu({
  key: "salesArticles",
  btnId: "btnSalesArts", menuId: "salesArtsMenu",
  panelId: "salesArtsPanel", viewPanelId: "salesViewPanel",
  tab: "sales",
});

// Единая обработка ответа: кнопка «Артикулы · N» и счётчик «распознано»
// обновляются так же, как в детализациях и воронке прибыльности.
function syncArtsMenu(menu, data) {
  if (!data || !data.articles) return;
  menu.setInfo(data.articles);
  menu.updateButton();
  menu.syncNote();
}

// Параметр списка для GET-запросов (пустой список не добавляет `articles`).
function artsParam(menu) {
  return menu.param() || undefined;
}

async function renderMarginDetail(p) {
  const compare = /compare=1/.test(p || "");
  const linked = /links=/.test(p || "");
  const data = await api("/margin/detail" + p);
  // Значения прошлых периодов — второй строкой в ячейке самого поля (T-75),
  // отдельных колонок сравнения нет. Старый формат (без compare_meta) ещё
  // может прийти от прежней версии бэкенда — тогда рисуем колонки как раньше.
  const meta = data.compare_meta;
  let dyn = [];
  if (compare && !(meta && (meta.columns || []).length)) {
    dyn = [
      { k: "sells_pp", label: "Пред. период: Продано, шт", num: true, render: cellFmts.int , tip: "Продано, шт за предыдущий период той же длительности."},
      { k: "margin_pp", label: "Пред. период: Прибыль, руб", num: true, render: cellFmts.moneyCls , tip: "Прибыль за предыдущий период: Доход − расходы МП − себестоимость × продано."},
      { k: "delta_ru", label: "Δ прибыли, руб", num: true, render: cellFmts.moneyCls , tip: "Изменение прибыли, ₽: текущий период минус предыдущий."},
      { k: "delta_pct", label: "Δ прибыли, %", num: true, render: cellFmts.signedPct , tip: "Изменение прибыли в % к предыдущему периоду. Пусто, если в прошлом периоде прибыли не было."},
    ];
  }
  setColViewDyn("margin-detail", dyn);
  // legacy-колонки старого сравнения не отдаём: их нет в «Вид таблицы»
  const baseHeaders = marginHeaders.filter((h) => !_LEGACY_CMP_COLS.has(h.k));
  let headers = colViewHeaders("margin-detail", baseHeaders.concat(dyn));
  if (compare) headers = cmpInlineHeaders(headers, meta);
  if (linked) headers = [ownerCol()].concat(headers);
  pagedTable($("#marginDetailTable"), headers, data.rows || [], data.totals, null, colViewPinKeys("margin-detail"));
  const exportBtn = $("#exportMarginDetail");
  if (exportBtn) {
    const cp = colViewParam("margin-detail", cmpExportKeys(headers, compare ? data.compare_meta : null));
    exportBtn.dataset.url = "/api/export/margin/detail" + p + (cp ? (p ? "&" : "?") + cp : "");
  }
  // Статус один на весь раздел: сначала писалось «сравнение: …», следом
  // «Строк: N» — второе затирало первое. Теперь собираем одну строку.
  let cmpMsg = "";
  if (compare) {
    const meta = data.compare_meta;
    if (meta && (meta.periods || []).length) {
      cmpMsg = "сравнение: " + meta.periods.map(
        (w) => w.label + " (" + w.date_from + "…" + w.date_to + ")").join("; ");
    } else if (data.prev_window) {
      cmpMsg = "сравнение: " + data.prev_window.date_from + " … " + data.prev_window.date_to;
    } else {
      cmpMsg = "для сравнения нужны даты «С» и «По»";
    }
  }
  const tail = cmpMsg ? " · " + cmpMsg : (linked ? " · сравнение связок" : "");
  // Список «Артикулы»: сервер вернул, сколько значений распознано и какие нет.
  if (data.articles) {
    marginArtsMenu.setInfo(data.articles);
    updateMarginArtsButton();
    syncMarginArtsNote();
  }
  const artsMsg = (data.articles && data.articles.tokens)
    ? " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens) : "";
  const stockMsg = data.stock_only
    ? " · только с остатком: " + fmt(data.stock_only) : "";
  if ((data.rows || []).length === 0) {
    const zeroWhy = artsEmptyReason(tabLike("marginDetailLike"), data.articles);
    setStatus(zeroWhy
      ? zeroWhy + " · детализация продаж WB" + tail
      : "Нет данных. Финансовый отчёт WB скачивается отдельным ключом (finance): WB API ▸ Детализация продаж. " +
        "Запрос редкий (1 в ~12 ч), отчёт формируется на вчерашний день." + tail + artsMsg);
    return;
  }
  setStatus("Строк: " + fmt((data.rows || []).length) + stockMsg + tail + artsMsg);
}

async function renderMarginOzonDetail(p) {
  const compare = /compare=1/.test(p || "");
  const linked = /links=/.test(p || "");
  const bySize = ozBySize("margin-ozon-detail");
  const data = await api("/margin/ozon-detail" + ozBySizeParam("margin-ozon-detail", p));
  let headers = colViewHeaders("margin-ozon-detail", ozonMarginHeaders);
  if (linked) headers = [ownerCol()].concat(headers);
  if (compare) {
    headers = headers.concat([
      { k: "sells_pp", label: "Пред. период: Продано, шт", num: true, render: cellFmts.int , tip: "Продано, шт за предыдущий период той же длительности."},
      { k: "margin_pp", label: "Пред. период: Прибыль, руб", num: true, render: cellFmts.moneyCls , tip: "Прибыль за предыдущий период: Доход − расходы МП − себестоимость × продано."},
      { k: "delta_ru", label: "Δ прибыли, руб", num: true, render: cellFmts.moneyCls , tip: "Изменение прибыли, ₽: текущий период минус предыдущий."},
      { k: "delta_pct", label: "Δ прибыли, %", num: true, render: cellFmts.signedPct , tip: "Изменение прибыли в % к предыдущему периоду. Пусто, если в прошлом периоде прибыли не было."},
    ].filter((h) => !headers.some((x) => x.k === h.k)));
  }
  pagedTable($("#marginOzonDetailTable"), headers, data.rows || [], data.totals, null, colViewPinKeys("margin-ozon-detail"));
  const exportBtn = $("#exportMarginOzonDetail");
  if (exportBtn) {
    const cp = colViewParam("margin-ozon-detail", compare ? ["sells_pp", "margin_pp", "delta_ru", "delta_pct"] : null);
    const ep = ozBySizeParam("margin-ozon-detail", p);
    exportBtn.dataset.url = "/api/export/margin/ozon-detail" + ep + (cp ? (ep ? "&" : "?") + cp : "");
  }
  const cmpMsg = (compare && data.prev_window) ?
    "сравнение: " + data.prev_window.date_from + " … " + data.prev_window.date_to :
    (compare ? "для сравнения нужны даты «С» и «По»" : "");
  const tail = cmpMsg ? " · " + cmpMsg : (linked ? " · сравнение связок" : "");
  if (data.articles) {
    ozMarginArtsMenu.setInfo(data.articles);
    ozMarginArtsMenu.updateButton();
    ozMarginArtsMenu.syncNote();
  }
  const artsMsg = (data.articles && data.articles.tokens)
    ? " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens) : "";
  if ((data.rows || []).length === 0) {
    // Раньше здесь был зашитый текст с периодом 2026-02-21 … 2026-08-30:
    // он не зависел ни от выбранного окна, ни от базы и сбивал с толку.
    const zeroWhy = artsEmptyReason(tabLike("marginOzonDetailLike"), data.articles);
    setStatus(zeroWhy
      ? zeroWhy + " · детализация Ozon" + tail
      : emptyPeriodReason(data, "детализации продаж Ozon",
        "Обновите детализацию: «Обновить базу» → OZON API ▸ Детализация продаж.") + tail + artsMsg);
    return;
  }
  let m = "Строк: " + fmt((data.rows || []).length) +
    (bySize ? " (в разрезе размеров)" : " (по товарам)") +
    (data.estimated ? " (оценка себестоимости: " + data.estimated + ")" : "");
  if (data.cashflow_received != null) {
    m += " · на р/с фактически получено: " + fmtMoney(data.cashflow_received) +
      " (движение средств, " + fmt(data.cashflow_periods || 0) + " пер.)";
    if (data.cashflow_ratio != null) {
      m += " · от начислений: " + fmt(data.cashflow_ratio) + "%";
    }
  }
  if (data.accrued_total != null) {
    m += " · по начислениям: " + fmtMoney(data.accrued_total) +
      " (артикулов с данными: " + fmt(data.accrued_rows || 0) + ")";
    const un = (data.accrued_other || 0) + (data.accrued_unmapped || 0);
    if (un) {
      m += " · нераспределено: " + fmtMoney(un) +
        " (прочее: " + fmtMoney(data.accrued_other || 0) +
        ", без артикула: " + fmtMoney(data.accrued_unmapped || 0) + ")";
    }
  }
  setStatus(m + tail + artsMsg);
}

function salesFooters(rows) {
  if (!rows || !rows.length) return null;
  return {
    quantity: _footSum(rows, "quantity"),
    revenue: _footSum(rows, "revenue"),
    income: _footSum(rows, "income"),
  };
}

async function renderSales(p) {
  const data = await api("/sales" + p + (artsParam(salesArtsMenu) ? "&articles=" + encodeURIComponent(artsParam(salesArtsMenu)) : ""));
  syncArtsMenu(salesArtsMenu, data);
  const headers = [
    { k: "date", label: "Дата", render: cellFmts.text },
    { k: "marketplace", label: "Маркетплейс", render: cellFmts.tag },
    { k: "article", label: "Артикул", render: cellFmts.text },
    { k: "name", label: "Наименование", render: cellFmts.text },
    { k: "quantity", label: "Продано, шт", num: true, render: cellFmts.int },
    { k: "revenue", label: "Выручка", num: true, render: cellFmts.money },
    { k: "income", label: "К перечислению", num: true, render: cellFmts.money },
  ];
  const draw = (rows) => { pagedTable($("#salesTable"), headers, rows, salesFooters(rows)); };
  draw(data.rows);
  $("#salesSearch").oninput = (e) => {
    const q = e.target.value;
    draw(data.rows.filter((r) => likeMatchFields(q, [r.article, r.name])));
  };
  $("#exportSales").href = "/api/export/sales" + p + (artsParam(salesArtsMenu) ? "&articles=" + encodeURIComponent(artsParam(salesArtsMenu)) : "");
}

async function renderStocks(marketplace) {
  const data = await api("/stocks" + qs({ marketplace }));
  const headers = [
    { k: "date", label: "Дата", render: cellFmts.text },
    { k: "marketplace", label: "Маркетплейс", render: cellFmts.tag },
    { k: "article", label: "Артикул", render: cellFmts.text },
    { k: "name", label: "Наименование", render: cellFmts.text },
    { k: "warehouse", label: "Склад", render: cellFmts.text },
    { k: "quantity", label: "Кол-во", num: true, render: cellFmts.int },
  ];
  const rows = aggregateStocks(data.rows || []);
  pagedTable($("#stocksTable"), headers, rows, stockFooters(rows), null, null);
}

// ─────────────────────────────── «Наш склад» ───────────────────────────────

let whCpLabels = {};

const whCpHeaders = [
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Контрагент из справочника «Наш склад». Служит ключом при импорте: при совпадении названия существующий контрагент обновляется, а не создаётся заново."},
  { k: "ctype", label: "Тип", render: (v) => v == null ? "—" : (whCpLabels[v] || v) , tip: "Тип контрагента: поставщик, покупатель, маркетплейс, перевозчик, другое. WB и Ozon заведены как «маркетплейс» — отгрузка в их сторону это передача товара на склад."},
  { k: "inn", label: "ИНН", render: cellFmts.text , tip: "ИНН контрагента, подтягивается из Excel при импорте справочника. Поле необязательное, служит для сверки."},
  { k: "phone", label: "Телефон", render: cellFmts.text , tip: "Контактный телефон контрагента из справочника."},
  { k: "note", label: "Примечание", render: cellFmts.text , tip: "Произвольный комментарий из справочника (например, условия поставки). В расчётах не участвует."},
];

async function renderWhCp() {
  const box = $("#whCpTable");
  let data;
  try {
    data = await api("/warehouse/counterparties");
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить контрагентов: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  whCpLabels = data.labels || {};
  pagedTable(box, whCpHeaders, data.rows || []);
}

const whDocBaseHeaders = [
  { k: "date", label: "Дата", render: cellFmts.text , tip: "Дата документа: для импорта из папок — дата из имени папки, для Excel — из шапки файла."},
  { k: "doc_num", label: "Номер", render: cellFmts.text , tip: "Номер документа. Для импорта из папок — полное имя папки (оно же уникальный ключ повторного импорта)."},
  { k: "counterparty", label: "Контрагент", render: cellFmts.text , tip: "Контрагент документа. Для отправок из папок по умолчанию Wildberries; можно выбрать в настройках импорта."},
  { k: "cabinet", label: "Связка", render: cellFmts.text , tip: "Связка (фирма × маркетплейс), из папок которой пришла отправка. Для ручных и Excel-документов пусто."},
  { k: "note", label: "Примечание", render: cellFmts.text , tip: "Остаток имени папки после даты — например, город или комментарий отправки."},
  { k: "folder", label: "Папка", render: cellFmts.text , tip: "Имя папки-источника. Повторный импорт этой папки обновляет тот же документ, а не создаёт дубль."},
  { k: "total", label: "Сумма", num: true, render: cellFmts.money , tip: "Сумма документа = Σ (количество × цена) по строкам. Для импорта из папок цена — себестоимость товара или 0, если выбрано «Цена: ноль»."},
  { k: "items_count", label: "Позиций", num: true, render: cellFmts.int , tip: "Сколько товарных позиций в документе. Строки с пустым артикулом и количеством ≤ 0 при импорте из папок пропускаются."},
  { k: "source", label: "Источник", render: whSourceCell , tip: "Откуда документ: Excel-файл, интерфейс, Яндекс.Диск или локальные папки WB."},
];
// Кнопка «Строки» — не колонка данных, поэтому её нет в columns.json:
// добавляем к заголовкам после «Вида таблицы» (как колонки сравнения в
// «Детализации продаж WB»), иначе пользователь мог бы её скрыть/переставить,
// а панель разошлась бы с манифестом.
const whDocActionHeader = {
  k: "_d", label: "",
  render: (v, r) => r.id ? '<button class="btn small" data-doc-id="' + r.id + '" title="Открыть товарные позиции этого документа: артикул, штрихкод, размер, количество и цена">Строки</button>' : "",
  tip: "Кнопка открывает товарные позиции документа. Изменение строк здесь меняет остатки.",
};
// «Приходы» показывают те же документные колонки, что и «Отправки»:
// в «Вид таблицы» доступны все девять (связка и папка по умолчанию скрыты —
// у Excel-приходов они пустые), кнопка «Строки» добавляется после панели.
const whReceiptHeaders = whDocBaseHeaders;
// T-116: у приходов вторая кнопка — заявка кодов «Честный знак» по документу.
const whReceiptActionHeader = {
  k: "_d", label: "",
  render: (v, r) => r.id
    ? '<button class="btn small" data-doc-id="' + r.id + '" title="Открыть товарные позиции этого документа: артикул, штрихкод, размер, количество и цена">Строки</button>'
      + ' <button class="btn small" data-chz-doc-id="' + r.id + '" title="Подготовить заявку кодов Честный знак по этому приходу: скачать копию шаблона фирмы, заполненную артикулами, GTIN, количеством и ценой; создать партию">Подготовить ЧЗ</button>'
    : "",
  tip: "«Строки» открывает позиции документа. «Подготовить ЧЗ» создаёт партию и скачивает Excel-заявку для фирмы, выпускающей коды маркировки.",
};

function whSourceCell(v) {
  const labels = { excel: "Excel", ui: "Интерфейс", disk: "Яндекс.Диск", paths: "Папки WB" };
  return labels[v] || v || "—";
}

// Строки документа (открываются кнопкой «Строки»): колонки используются и в
// приходе, и в отправке — расшифровка цен/количеств одинаковая.
const whDocItemHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул товара. Именно по нему накапливаются приходы и отгрузки, от него считается себестоимость."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование подставляется из каталога товаров на момент импорта. Если товара нет в каталоге — остаётся пустым."},
  { k: "barcode", label: "Штрихкод", render: cellFmts.text , tip: "Штрихкод из файла (если был). Повторный импорт той же папки обновляет строки по артикулу, штрихкоду и размеру."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер из файла (если был). Вместе со штрихкодом помогает отличить одинаковые артикулы разных размеров."},
  { k: "quantity", label: "Кол-во", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 0) , tip: "Количество единиц в строке. Строки с нулевым количеством при импорте отбрасываются."},
  { k: "price", label: "Цена", num: true, render: cellFmts.money2 , tip: "Цена за единицу из документа. Приход — закупочная, отгрузка — заложенная в расчёт себестоимости."},
  { k: "amount", label: "Сумма", num: true, render: cellFmts.money2 , tip: "Количество × цена, ₽. Суммы строк дают итог документа в колонке «Сумма»."},
];

// ── Товарный разрез отправок ────────────────────────────────────────────────
// Режим «Товары списком» — та же таблица, что и в исходных файлах, только
// склеенная из всех отправок: одна строка = документ × товар. Режим «Сводно» —
// те же данные, но сгруппированные по товару (см. whShipSummaryFooters).
const whShipItemHeaders = [
  { k: "date", label: "Дата", render: cellFmts.text, tip: "Дата отправки: из имени папки WB (ДД.ММ.ГГГГ) или из шапки Excel-файла." },
  { k: "doc_num", label: "Номер", render: cellFmts.text, tip: "Номер документа. Для импорта из папок WB — полное имя папки; по нему же повторный импорт находит документ." },
  { k: "cabinet", label: "Связка", render: cellFmts.text, tip: "Связка (фирма × маркетплейс), из папок которой пришла отправка. Пусто у ручных документов и Excel-импорта." },
  { k: "article", label: "Артикул", render: cellFmts.text, tip: "Артикул продавца из файла отправки. Именно по артикулу товар сопоставляется с каталогом и остатками." },
  { k: "name", label: "Наименование", render: cellFmts.text, tip: "Название из каталога на момент импорта. Пусто, если артикула нет в каталоге — такой товар импортируется с ценой 0." },
  { k: "barcode", label: "Штрихкод", render: cellFmts.text, tip: "Штрихкод из файла (если колонка была). Вместе с размером отличает одинаковые артикулы разных размеров." },
  { k: "size", label: "Размер", render: cellFmts.text, tip: "Размер из файла (если был). В сводке «по артикулам» размеры складываются." },
  { k: "quantity", label: "Кол-во", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 0), tip: "Сколько единиц этого товара уехало в этой отправке." },
  { k: "price", label: "Цена", num: true, render: cellFmts.money2, tip: "Цена за единицу из документа. Для папок WB — себестоимость товара (или 0, если выбрано «Цена: ноль»)." },
  { k: "amount", label: "Сумма", num: true, render: cellFmts.money2, tip: "Количество × цена, ₽. Это стоимость отправки по учётным ценам, а не выручка маркетплейса." },
];

const whShipSkuHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text, tip: "Артикул товара. Строка сводки = артикул + штрихкод + размер (или только артикул при «Свернуть по артикулам»)." },
  { k: "name", label: "Наименование", render: cellFmts.text, tip: "Название из каталога. Если товара нет в каталоге — пусто, но количество и сумма всё равно учтены." },
  { k: "barcode", label: "Штрихкод", render: cellFmts.text, tip: "Штрихкод размера. В сводке по артикулам скрыт: там размеры уже сложены." },
  { k: "size", label: "Размер", render: cellFmts.text, tip: "Размер товара. Пусто, если в файле отправки размер не указан." },
  { k: "quantity", label: "Отправлено, шт", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 0), tip: "Сумма количеств по всем отправкам выбранных связок за всё время." },
  { k: "price", label: "Цена ср.", num: true, render: cellFmts.money2, tip: "Средневзвешенная цена: сумма ÷ количество. Не среднее цен — крупная отправка влияет сильнее мелкой." },
  { k: "amount", label: "Сумма", num: true, render: cellFmts.money2, tip: "Сумма стоимостей строк по всем отправкам, ₽." },
  { k: "docs_count", label: "Отправок", num: true, render: cellFmts.int, tip: "В скольких документах встречался товар. Один документ считается один раз, даже если товар попал в него двумя строками." },
  { k: "cabinets", label: "Связки", render: cellFmts.text, tip: "Связки, из отправок которых собрана строка. Если товар уезжал из разных связок — они перечислены через запятую." },
  { k: "first_date", label: "Первая", render: cellFmts.text, tip: "Дата самой ранней отправки этого товара в выборке." },
  { k: "last_date", label: "Последняя", render: cellFmts.text, tip: "Дата самой поздней отправки — по ней видно, когда товар уезжал в последний раз." },
];

// Сводка по артикулу: из набора выше убираем размерные колонки — их значения
// уже сложены, показывать пустые «Штрихкод/Размер» было бы обманом.
const whShipArticleHeaders = whShipSkuHeaders.filter(
  (h) => !["barcode", "size"].includes(h.k));

function whDocFooters(rows) {
  if (!rows || !rows.length) return null;
  return {
    total: _footSum(rows, "total"),
    items_count: _footSum(rows, "items_count"),
  };
}

function whDocItemFooters(rows) {
  if (!rows || !rows.length) return null;
  return {
    quantity: _footSum(rows, "quantity"),
    price: _footAvg(rows, "price"),
    amount: _footSum(rows, "amount"),
  };
}

// ── «Упаковочный лист»: общие заголовки таблиц (T-101) ─────────────────────
// Базовые колонки черновика живут в columns.json и в панели «Вид таблицы».
// Колонки связок добавляются при рендере (их набор зависит от черновика),
// служебная колонка кнопок — после панели, её нельзя скрыть или переставить.
function packingTextCell(v) {
  return v == null || v === "" ? "—" : escapeHtml(v);
}
function packingStatusKey(it) {
  const pack = Math.max(0, Number(it && it.pack_qty) || 0);
  const need = Math.max(0, Number(it && it.need_qty) || 0);
  return pack >= need ? "ok" : (pack > 0 ? "partial" : "missing");
}
function packingStatusCell(v) {
  const labels = {
    ok: ["ок", "st-normal"],
    partial: ["частично", "st-urgent"],
    missing: ["нет", "st-nostock"],
  };
  const x = labels[v] || [packingTextCell(v), ""];
  return '<span class="tag ' + x[1] + '">' + x[0] + "</span>";
}
function packingPackCell(v, r) {
  const max = Math.max(0, Math.min(Number(r && r.available_qty) || 0, Number(r && r.need_qty) || 0));
  const q = Math.max(0, Math.min(Number(v) || 0, max));
  return '<div style="display:flex;gap:4px;align-items:center;justify-content:flex-end">' +
    '<button type="button" class="btn btn-sm" data-pack-dec="' + r._idx + '" title="Убавить">−</button>' +
    '<input type="number" min="0" max="' + max + '" value="' + q + '" data-pack-idx="' + r._idx + '" style="width:64px">' +
    '<button type="button" class="btn btn-sm" data-pack-inc="' + r._idx + '" title="Добавить">+</button>' +
    "</div>";
}
const packingHeaders = [
  { k: "article", label: "Артикул", render: packingTextCell, pinned: true, tip: "Артикул товара из потребности WB to_sort. По нему черновик сопоставляется с файлом ОСТАТКИ.xlsx." },
  { k: "name", label: "Наименование", render: packingTextCell, tip: "Название товара из каталога. Скрыто по умолчанию, чтобы таблица была уже." },
  { k: "size", label: "Размер", render: packingTextCell, tip: "Размер товара. Вместе с артикулом — основной ключ сопоставления с остатками." },
  { k: "barcode", label: "Штрихкод", render: packingTextCell, tip: "Штрихкод из потребности. Используется как запасной ключ, если артикул и размер не совпали." },
  { k: "need_qty", label: "Нужно", num: true, render: cellFmts.int, tip: "Потребность за выбранный период с учётом горизонта запаса. Это верхняя граница для «В упаковку»." },
  { k: "available_qty", label: "В наличии", num: true, render: cellFmts.int, tip: "Остаток из ОСТАТКИ.xlsx по артикулу и размеру, сложенный по всем совпавшим строкам." },
  { k: "pack_qty", label: "В упаковку", num: true, render: packingPackCell, tip: "Редактируемое количество. Кнопки и поле меняют число; распределение по связкам пересчитывается автоматически." },
  { k: "sells", label: "Продано шт.", num: true, render: cellFmts.int, tip: "Нетто-продажи этого размера за период черновика: продажи − возвраты (wb_net). Прибыль и маржа считаются по артикулу за то же окно." },
  { k: "margin", label: "Прибыль", num: true, render: cellFmts.moneyCls, tip: "Прибыль артикула за период (₽): Доход − расходы МП − себестоимость × продано. Значение артикульное и повторяется на всех его размерах." },
  { k: "margin_gross", label: "Маржа до себестоимости", num: true, render: cellFmts.moneyCls, tip: "Маржа до себестоимости артикула за период (₽): Доход − расходы маркетплейса (логистика, хранение, услуги), ещё БЕЗ себестоимости. Артикульное, повторяется на размерах." },
  { k: "status", label: "Статус", render: packingStatusCell, tip: "ок — нужно покрыто полностью, частично — упаковываем часть, нет — остатка нет." },
];
function packingCabHeader(cab) {
  const code = String(cab && cab.code || "");
  return {
    k: "cab_" + code,
    label: "В " + String(cab && (cab.name || cab.code) || code),
    num: true,
    render: (v, r) => '<input type="number" min="0" max="' + Number(r && r.pack_qty || 0) +
      '" value="' + Number(v || 0) + '" data-alloc-idx="' + r._idx +
      '" data-cab="' + escapeHtml(code) + '" style="width:72px">',
    tip: "Сколько единиц этой позиции отнести на связку «" +
      String(cab && (cab.name || cab.code) || code) +
      "». Сумма распределения не может превышать «В упаковку».",
  };
}
const packingActionHeader = {
  k: "_pack_actions",
  label: "",
  noSort: true,
  render: (v, r) => '<div style="display:flex;gap:4px">' +
    '<button type="button" class="btn btn-sm" data-pack-fill="' + r._idx + '" title="Заполнить до максимума">max</button>' +
    '<button type="button" class="btn btn-sm" data-pack-zero="' + r._idx + '" title="Убрать из упаковки">0</button>' +
    "</div>",
};
function packingDraftFooters(rows, headers) {
  if (!rows || !rows.length) return null;
  const out = {};
  for (const h of headers || []) {
    // Прибыль/маржа артикульные — в футере не суммируются (задвоятся по
    // размерам). «Продано шт.» — размерное, итог корректен.
    if (h.num && (["need_qty", "available_qty", "pack_qty", "sells"].includes(h.k) || h.k.indexOf("cab_") === 0)) {
      out[h.k] = _footSum(rows, h.k);
    }
  }
  return Object.keys(out).length ? out : null;
}
const packingHistoryHeaders = [
  { k: "id", label: "ID", num: true, render: cellFmts.int, tip: "Номер упаковочного листа в базе." },
  { k: "created_at", label: "Дата", render: cellFmts.text, tip: "Когда лист был создан." },
  { k: "status", label: "Статус", render: (v) => v === "committed"
      ? '<span class="tag st-normal">проведён</span>'
      : (v === "reverted" ? '<span class="tag st-inactive">откачен</span>' : packingTextCell(v)), tip: "Проведён — лист создан и остатки списаны; откачен — backup восстановлен." },
  { k: "count", label: "Позиций", num: true, render: cellFmts.int, tip: "Сколько позиций вошло в упаковочный лист." },
  { k: "pack_total", label: "В упаковку", num: true, render: cellFmts.int, tip: "Сколько единиц всего списано из остатков." },
  { k: "file", label: "Файл", render: (v, r) => v ? '<span title="' + escapeHtml(r.file_path || v) + '">' + escapeHtml(v) + "</span>" : "—", tip: "Имя созданного Excel-файла. Полный путь — в подсказке." },
  { k: "_revert", label: "", noSort: true, render: (v, r) => r.status === "committed"
      ? '<button type="button" class="btn btn-sm" data-packing-revert="' + r.id + '" title="Восстановить backup остатков, если файл не менялся">Откатить</button>' : "", tip: "Откат возможен, только если файл остатков не менялся после создания листа." },
];
function packingHistoryFooters(rows) {
  if (!rows || !rows.length) return null;
  return {
    count: _footSum(rows, "count"),
    pack_total: _footSum(rows, "pack_total"),
  };
}

// Итог товарного списка: количество и сумма складываются, цена — средняя
// (взвешенная по количеству, чтобы «итоговая цена» имела смысл).
// totals с сервера считаются по всей выборке; без них — по показанным строкам.
function whShipItemFooters(rows, totals) {
  if (totals) {
    return {
      quantity: totals.quantity,
      price: totals.quantity ? { avg: totals.price, dp: 2 } : null,
      amount: totals.amount,
    };
  }
  if (!rows || !rows.length) return null;
  return {
    quantity: _footSum(rows, "quantity"),
    price: _footAvg(rows, "price"),
    amount: _footSum(rows, "amount"),
  };
}

function whShipSummaryFooters(rows, totals) {
  if (totals) {
    return {
      quantity: totals.quantity,
      price: totals.quantity ? { avg: totals.price, dp: 2 } : null,
      amount: totals.amount,
    };
  }
  if (!rows || !rows.length) return null;
  const qty = rows.reduce((s, r) => s + (Number(r.quantity) || 0), 0);
  const amount = rows.reduce((s, r) => s + (Number(r.amount) || 0), 0);
  return {
    quantity: qty,
    price: qty ? { avg: amount / qty, dp: 2 } : null,
    amount: amount,
  };
}

async function renderWhDocs(type, boxId, msgId, detailId) {
  const box = $("#" + boxId);
  const detail = $("#" + detailId);
  let data;
  try {
    data = await api("/warehouse/docs" + qs({ type }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить ' + (type === "receipt" ? "приход" : "отгрузки") + ": " + escapeHtml(err.message) + "</div>";
    return;
  }
  const msg = $("#" + msgId);
  if (msg) msg.textContent = "Документов: " + fmt(data.count);
  detail.innerHTML = "";
  if (type === "shipment") {
    pagedTable(box, whDocBaseHeaders, data.rows || [], whDocFooters(data.rows || []),
      null, null, { colviewTab: "wh-shipment" });
  } else {
    const headers = colViewHeaders("wh-receipt", whReceiptHeaders).concat([whReceiptActionHeader]);
    pagedTable(box, headers, data.rows || [], whDocFooters(data.rows || []),
      "#whRTablePager", colViewPinKeys("wh-receipt"), { colviewTab: "wh-receipt" });
  }
}

// ── T-116: «Честный знак» по приходам ────────────────────────────────────────
function chzMsg(text) {
  const el = $("#whRCodesMsg");
  if (el) el.textContent = text;
  const head = $("#headerMsg");
  if (head) head.textContent = text;
}

async function apiPost(path) {
  const resp = await fetch("/api" + path, { method: "POST", signal: apiSignal() });
  if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
  return resp.json();
}

function chzDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function chzFetchBlob(path, options, filename) {
  const resp = await fetch("/api" + path, options);
  if (!resp.ok) {
    let detail = resp.status + " " + (await resp.text());
    try { detail = JSON.parse(detail).detail || detail; } catch (e) { /* как есть */ }
    throw new Error(detail);
  }
  chzDownload(await resp.blob(), filename);
}

async function chzPrepare(docId) {
  chzMsg("Готовлю заявку ЧЗ по приходу №" + docId + "…");
  try {
    await chzFetchBlob(
      "/warehouse/marking/request?doc_id=" + encodeURIComponent(docId),
      { method: "POST" },
      "chz_request_" + docId + ".xlsx",
    );
    chzMsg("Заявка ЧЗ скачана; партия создана. Заполните пустые атрибуты в Excel и отправьте файл фирме.");
    await chzLoadBatches();
  } catch (err) {
    chzMsg("Ошибка заявки ЧЗ: " + apiErrorMessage(err));
  }
}

async function chzImportCodes() {
  const input = $("#whRCodesFile");
  if (!input || !input.files || !input.files.length) {
    chzMsg("Сначала выберите файл кодов ЧЗ (.csv, .txt, .xlsx)");
    return;
  }
  chzMsg("Импортирую коды из " + input.files[0].name + "…");
  try {
    const fd = new FormData();
    fd.append("file", input.files[0]);
    const resp = await fetch("/api/marking/codes/import", { method: "POST", body: fd });
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const r = await resp.json();
    chzMsg("Коды ЧЗ: добавлено " + fmt(r.added) + ", дублей " + fmt(r.duplicates)
      + ", невалидных " + fmt(r.invalid) + ". Партия не создавалась.");
    await chzLoadBatches();
  } catch (err) {
    chzMsg("Ошибка импорта кодов: " + apiErrorMessage(err));
  }
}

async function chzLoadBatches() {
  const box = $("#whRBatches");
  if (!box) return;
  try {
    const data = await api("/warehouse/marking/batches");
    if (!data.count) {
      box.innerHTML = '<div class="empty">Партий ЧЗ пока нет. Нажмите «Подготовить ЧЗ» в строке прихода.</div>';
      return;
    }
    const headers = [
      { k: "id", label: "Партия", render: cellFmts.int },
      { k: "gtin", label: "GTIN", render: cellFmts.text },
      { k: "quantity", label: "Заказано", num: true, render: cellFmts.int },
      { k: "codes", label: "Кодов в партии", num: true, render: cellFmts.int },
      { k: "note", label: "Примечание", render: cellFmts.text },
      {
        k: "_a", label: "",
        render: (v, r) => '<button class="btn small" data-chz-attach="' + r.id
          + '" title="Привязать свободные коды с этим GTIN к партии">Привязать коды</button>'
          + ' <button class="btn small" data-chz-print="' + r.id
          + '" title="Скачать ZIP с Data Matrix кодами этой партии">Печать</button>',
      },
    ];
    pagedTable(box, headers, data.rows || [], null);
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить партии ЧЗ: ' + escapeHtml(apiErrorMessage(err)) + "</div>";
  }
}

async function chzAttach(batchId) {
  chzMsg("Привязываю коды к партии №" + batchId + "…");
  try {
    const r = await apiPost("/marking/batches/" + batchId + "/attach");
    chzMsg("Привязано кодов: " + fmt(r.attached) + "; в партии " + fmt(r.in_batch)
      + "; свободных осталось " + fmt(r.free_left));
    await chzLoadBatches();
  } catch (err) {
    chzMsg("Ошибка привязки: " + apiErrorMessage(err));
  }
}

async function chzPrint(batchId) {
  chzMsg("Собираю ZIP с кодами маркировки…");
  try {
    const data = await api("/marking/codes" + qs({
      batch_id: batchId || undefined, limit: 5000,
    }));
    if (!data.count) {
      chzMsg("Нет кодов для печати" + (batchId ? " в этой партии" : "") + ".");
      return;
    }
    const fd = new FormData();
    fd.append("codes", (data.codes || []).join("\n"));
    fd.append("kind", "datamatrix");
    fd.append("note", "ЧЕСТНЫЙ ЗНАК");
    await chzFetchBlob("/automation/barcodes/build", { method: "POST", body: fd },
      "chz_codes_" + (batchId || "free") + ".zip");
    chzMsg("Готово: " + fmt(data.count) + " кодов в ZIP.");
  } catch (err) {
    chzMsg("Ошибка печати: " + apiErrorMessage(err));
  }
}

// ── «Отправки»: режим просмотра, связки, товарный разрез (T-58) ─────────────
//
// Одна вкладка — три взгляда на одни и те же данные:
//   docs    — документы отправок (как раньше);
//   items   — плоский список «отправка × товар»;
//   summary — сводка по товару (артикул+размер, либо только артикул).
// Режим и набор связок храним в localStorage: при возврате на вкладку
// пользователь видит тот же срез, что оставил.

const WH_SHIP_VIEW_KEY = "whShipView";
const WH_SHIP_CABS_KEY = "whShipCabinets";      // "" (текущая) | "all" | "3,5"
const WH_SHIP_COLLAPSE_KEY = "whShipCollapse";  // "1" — сводка по артикулам

// Подсказка под тулбаром: что именно сейчас в таблице и что можно сделать.
// В режиме «Отправки» подсказку не показываем — она дублировала то, что и так
// видно по колонкам и кнопкам. Текст оставлен здесь как справка: «Документы
// отправок: одна строка = одна отправка (дата, номер, связка, сумма). Кнопка
// «Строки» открывает товары документа. По умолчанию видна только текущая
// связка — другие включите в «Связки ▾».»
// Пустая строка = элемент подсказки скрыт (см. syncWhShipUi).
const WH_SHIP_HINTS = {
  docs: "",
  items: "Каждая строка — один товар в одной отправке: видно, что и когда уехало. Один и тот же товар повторяется в разных отправках; чтобы получить итоги по товару, переключитесь на «Сводно».",
  sku: "Сводка по артикулу и размеру: количество и сумма сложены по всем отправкам выбранных связок. «Цена ср.» — сумма ÷ количество, «Отправок» — в скольких документах встречался товар.",
  article: "Сводка по артикулу: размеры сложены в одну строку. Снимите «Свернуть по артикулам», если нужен разрез по размерам и штрихкодам.",
};

function whShipView() {
  const v = localStorage.getItem(WH_SHIP_VIEW_KEY);
  return (v === "items" || v === "summary") ? v : "docs";
}

function whShipCollapse() {
  return localStorage.getItem(WH_SHIP_COLLAPSE_KEY) === "1";
}

// Режим для «Вида таблицы»: он же ключ набора колонок в columns.json.
function whShipMode() {
  const v = whShipView();
  if (v === "docs") return "docs";
  if (v === "items") return "items";
  return whShipCollapse() ? "article" : "sku";
}

// Количество отправок по связкам приходит с сервера — в селекторе сразу видно,
// где есть данные, а где пока пусто (например, у Ozon-связки отправок нет).
let whShipCabCounts = null;

async function loadWhShipCabinets(force) {
  if (whShipCabCounts && !force) return whShipCabCounts;
  try {
    const d = await api("/warehouse/shipment-cabinets");
    whShipCabCounts = d.rows || [];
  } catch (e) {
    whShipCabCounts = [];
  }
  return whShipCabCounts;
}

// Связки из шапки (id + понятная подпись + количество отправок).
function whShipLinkages() {
  const counts = {};
  for (const r of (whShipCabCounts || [])) counts[String(r.id)] = r.count || 0;
  const out = [];
  for (const comp of (cabState.companies || [])) {
    for (const lk of (comp.links || [])) {
      out.push({
        id: String(lk.id),
        label: lk.owner || lk.name || ("Связка " + lk.id),
        company: comp.name || "",
        count: counts[String(lk.id)] || 0,
      });
    }
  }
  return out;
}

// Какие связки показываем сейчас. По умолчанию — текущая связка из шапки;
// явный выбор хранится списком id, «все» — отдельным значением "all".
function whShipSelectedIds() {
  const links = whShipLinkages();
  const allIds = links.map((l) => l.id);
  const raw = localStorage.getItem(WH_SHIP_CABS_KEY) || "";
  if (raw === "all") return allIds;
  if (raw) {
    const ids = raw.split(",").filter((x) => allIds.includes(x));
    if (ids.length) return ids;
  }
  const cur = cabState.current && String(cabState.current.id);
  if (cur && allIds.includes(cur)) return [cur];
  // Активной связки нет (или она не в списке) — не фильтруем вовсе,
  // иначе таблица молча оказалась бы пустой.
  return cur ? [cur] : [];
}

function whShipCabsLabel() {
  const links = whShipLinkages();
  const raw = localStorage.getItem(WH_SHIP_CABS_KEY) || "";
  if (raw === "all") return "все связки";
  const ids = whShipSelectedIds();
  const names = ids.map((id) => (links.find((l) => l.id === id) || {}).label || ("#" + id));
  if (!names.length) return "все связки";
  if (names.length === 1) return names[0];
  return names.length + " из " + links.length;
}

// Сохранить выбор связок. Пустой выбор возвращает «текущую связку» — так
// таблица никогда не остаётся пустой из-за случайно снятых галочек.
function whShipSetIds(ids) {
  const all = whShipLinkages().map((l) => l.id);
  const picked = ids.filter((x) => all.includes(x));
  if (!picked.length) {
    localStorage.removeItem(WH_SHIP_CABS_KEY);
  } else if (all.length && picked.length === all.length) {
    localStorage.setItem(WH_SHIP_CABS_KEY, "all");
  } else {
    localStorage.setItem(WH_SHIP_CABS_KEY, picked.join(","));
  }
  buildWhShipCabPanel();
  syncWhShipUi();
  if (currentTab === "wh-shipment") renderWhShipments();
}

// Панель «Связки ▾»: «Выбрать все» + чекбоксы по фирмам. Пересобирается при
// каждом изменении, поэтому счётчики и состояния всегда актуальны.
function buildWhShipCabPanel() {
  const panel = $("#whShipCabPanel");
  if (!panel) return;
  const links = whShipLinkages();
  const picked = new Set(whShipSelectedIds());
  const raw = localStorage.getItem(WH_SHIP_CABS_KEY) || "";
  let h = '<div class="wh-cabs-note">Отправки каких связок показывать. По умолчанию — только текущая связка из шапки. Документы без связки (ручной импорт) видны всегда.</div>';
  h += '<label class="chk wh-cabs-all"><input type="checkbox" data-wh-cab-all="1"' +
    (raw === "all" ? " checked" : "") + "> <b>Выбрать все связки</b></label>";
  h += '<div class="wh-cabs-list">';
  let lastComp = null;
  for (const lk of links) {
    if (lk.company !== lastComp) {
      if (lastComp !== null) h += "</div>";
      h += '<div class="wh-cabs-group"><div class="wh-cabs-group-title">' +
        escapeHtml(lk.company || "Без фирмы") + "</div>";
      lastComp = lk.company;
    }
    h += '<label class="chk"><input type="checkbox" data-wh-cab-id="' +
      escapeHtml(lk.id) + '"' + (picked.has(lk.id) ? " checked" : "") + "> " +
      escapeHtml(lk.label) +
      ' <span class="wh-cabs-count">' + fmt(lk.count) + " отпр.</span></label>";
  }
  if (lastComp !== null) h += "</div>";
  h += "</div>";
  if (!links.length) {
    h += '<div class="wh-cabs-note">Связки ещё не загружены — обновите страницу.</div>';
  }
  h += '<div class="wh-cabs-actions"><button type="button" class="btn small" data-wh-cab-reset title="Вернуть фильтр к текущей связке из шапки">Только текущая</button></div>';
  panel.innerHTML = h;
}

// Открытие/закрытие «Связки ▾»: та же механика, что у «Вид таблицы».
// Клики внутри панели не закрывают её, чекбоксы перерисовывают таблицу.
function initWhShipCabsMenu() {
  const btn = $("#btnWhShipCab");
  const panel = $("#whShipCabPanel");
  const menu = $("#whShipCabMenu");
  if (!btn || !panel || !menu) return;
  menu.addEventListener("click", (e) => e.stopPropagation());
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = panel.classList.contains("hidden");
    document.querySelectorAll(".view-menu-panel").forEach((p) => p.classList.add("hidden"));
    if (wasHidden) {
      buildWhShipCabPanel();
      panel.classList.remove("hidden");
    }
  });
  document.addEventListener("click", () => panel.classList.add("hidden"));
  panel.addEventListener("click", (ev) => {
    const reset = ev.target.closest("[data-wh-cab-reset]");
    if (reset) {
      localStorage.removeItem(WH_SHIP_CABS_KEY);
      buildWhShipCabPanel();
      syncWhShipUi();
      if (currentTab === "wh-shipment") renderWhShipments();
      return;
    }
    const all = ev.target.closest("[data-wh-cab-all]");
    if (all) {
      whShipSetIds(all.checked ? whShipLinkages().map((l) => l.id) : []);
      return;
    }
    const cb = ev.target.closest("[data-wh-cab-id]");
    if (!cb) return;
    const ids = new Set(whShipSelectedIds());
    if (cb.checked) ids.add(cb.dataset.whCabId);
    else ids.delete(cb.dataset.whCabId);
    whShipSetIds(Array.from(ids));
  });
}


// Компактная зона перетаскивания в тулбаре табличного раздела: клик
// открывает выбор файла, перетаскивание подставляет файл в input, подпись
// показывает имя файла и «гаснет» обратно после импорта. Раньше такие зоны
// были просто пунктирными блоками без обработчиков — бросок файла и клик
// ничего не делали.
function initToolbarDrop(inputId, dropId, actionLabel) {
  const input = $("#" + inputId);
  const drop = $("#" + dropId);
  if (!input || !drop) return;
  const label = drop.querySelector(".dz-label");
  const base = label ? label.textContent : "";
  const baseTitle = drop.title;
  const show = () => {
    const f = input.files && input.files[0];
    if (label) label.textContent = f ? "Файл: " + f.name : base;
    drop.classList.toggle("has-file", !!f);
    drop.title = f
      ? f.name + " — нажмите " + actionLabel + ", чтобы отправить его на сервер"
      : baseTitle;
  };
  drop.addEventListener("click", () => input.click());
  input.addEventListener("change", show);
  drop.addEventListener("dragover", (e) => {
    e.preventDefault();
    drop.classList.add("over");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    const files = e.dataTransfer && e.dataTransfer.files;
    if (!files || !files.length) return;
    try {
      input.files = files;
    } catch (err) {
      // Старый браузер не даёт присвоить FileList — подсказываем выбрать вручную.
      const msg = $("#headerMsg");
      if (msg) msg.textContent = "Перетаскивание не поддерживается — выберите файл кнопкой";
      return;
    }
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
}


function syncWhShipUi() {
  const view = whShipView();
  const mode = whShipMode();
  document.querySelectorAll("[data-wh-ship-view]").forEach((b) => {
    const on = b.dataset.whShipView === view;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  const wrap = $("#whShipCollapseWrap");
  if (wrap) wrap.classList.toggle("hidden", view !== "summary");
  const collapse = $("#whShipCollapse");
  if (collapse) collapse.checked = whShipCollapse();
  const btn = $("#btnWhShipCab");
  if (btn) btn.textContent = "Связки: " + whShipCabsLabel() + " ▾";
  const hint = $("#whShipModeHint");
  if (hint) {
    // Пустая подсказка (режим «Отправки») не должна оставлять пустой отступ.
    const hintText = WH_SHIP_HINTS[mode] || WH_SHIP_HINTS.docs;
    hint.textContent = hintText;
    hint.classList.toggle("hidden", !hintText);
  }
}

// Точка входа вкладки (вызывается из loadTab и после импорта).
async function renderWhShipments() {
  if (!cabState.companies || !cabState.companies.length) await loadCabinets();
  await loadWhShipCabinets();
  syncWhShipUi();
  const mode = whShipMode();
  if (mode === "docs") return renderWhShipDocs();
  return renderWhShipItems(mode);
}

async function renderWhShipDocs() {
  const box = $("#whSTable");
  const detail = $("#whSDetail");
  if (detail) detail.innerHTML = "";
  let data;
  try {
    data = await api("/warehouse/docs" + qs({
      type: "shipment",
      cabinet_ids: whShipSelectedIds().join(","),
      limit: 500,
    }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить отправки: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  let rows = data.rows || [];
  // Поиск по документам делаем на клиенте: список отправок небольшой,
  // зато не нужно ждать сервер на каждую букву.
  const q = (($("#whSLike") || {}).value || "").trim();
  if (q) {
    rows = rows.filter((r) => likeMatchFields(q, [
      r.date, r.doc_num, r.counterparty, r.cabinet, r.note, r.folder,
      whSourceCell(r.source)]));
  }
  const msg = statusEl();
  if (msg) {
    msg.textContent = "Отправок: " + fmt(rows.length) +
      (q && rows.length !== data.count ? " (из " + fmt(data.count) + ")" : "");
  }
  const headers = colViewHeaders("wh-shipment", whDocBaseHeaders).concat([whDocActionHeader]);
  pagedTable(box, headers, rows, whDocFooters(rows),
    "#whSTablePager", colViewPinKeys("wh-shipment"), { colviewTab: "wh-shipment" });
}

// Товарный разрез: строки (mode="items") или сводка (mode="sku"|"article").
// Фильтр по товару уходит на сервер — иначе поиск работал бы только по
// загруженной части строк.
async function renderWhShipItems(mode) {
  const box = $("#whSTable");
  const detail = $("#whSDetail");
  if (detail) detail.innerHTML = "";
  const q = (($("#whSLike") || {}).value || "").trim();
  let data;
  try {
    data = await api("/warehouse/shipment-items" + qs({
      cabinet_ids: whShipSelectedIds().join(","),
      article_like: q || undefined,
      group: mode === "items" ? "rows" : mode,
      limit: 5000,
    }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить товары отправок: ' +
      escapeHtml(err.message) + "</div>";
    return;
  }
  const rows = data.rows || [];
  const sets = {
    items: whShipItemHeaders,
    sku: whShipSkuHeaders,
    article: whShipArticleHeaders,
  };
  const headers = colViewHeaders("wh-shipment", sets[mode] || whShipItemHeaders);
  // Итоги берём с сервера: они посчитаны по всей выборке, а в таблицу отданы
  // только первые 5000 строк — иначе «ИТОГО» молча занижалось бы.
  const totals = data.totals || null;
  const footers = mode === "items" ? whShipItemFooters(rows, totals) : whShipSummaryFooters(rows, totals);
  const msg = statusEl();
  if (msg) {
    let s = (mode === "items" ? "Строк: " : "Товаров: ") + fmt(data.total);
    if (data.truncated) s += " · показаны первые " + fmt(rows.length) +
      " (по сумме) — уточните поиск или связки";
    if (q) s += " · поиск: " + q;
    msg.textContent = s;
  }
  pagedTable(box, headers, rows, footers,
    "#whSTablePager", colViewPinKeys("wh-shipment"), { colviewTab: "wh-shipment" });
}

// Экспорт «того, что видно»: в режиме документов — список отправок, в товарном
// списке — строки, в сводке — сводка (с учётом «Свернуть по артикулам»).
function whShipExportTarget() {
  const mode = whShipMode();
  const cabinets = whShipSelectedIds().join(",");
  const q = (($("#whSLike") || {}).value || "").trim();
  if (mode === "docs") {
    const p = { type: "shipment", cabinet_ids: cabinets };
    if (q) p.article_like = q;  // для списка документов это общий поиск по строке
    return { kind: "docs-list", params: p };
  }
  const p = { cabinet_ids: cabinets, group: mode === "items" ? "rows" : mode };
  if (q) p.article_like = q;
  const kind = mode === "items" ? "shipment-items"
    : (mode === "sku" ? "shipment-sku" : "shipment-article");
  return { kind, params: p };
}

async function downloadWhShipExcel() {
  const t = whShipExportTarget();
  const msg = statusEl();
  if (msg) msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch("/api/warehouse/export/" + t.kind + qs(t.params));
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    await downloadResponse(resp, t.kind + ".xlsx");
    if (msg) msg.textContent = "Excel готов: " + t.kind + ".xlsx";
  } catch (err) {
    if (msg) msg.textContent = "Ошибка экспорта: " + err.message;
  }
}

async function uploadWhShipToDisk() {
  const t = whShipExportTarget();
  const msg = statusEl();
  if (msg) msg.textContent = "Формирую и загружаю на Диск…";
  try {
    const r = await apiPost("/warehouse/todisk" + qs({ ...t.params, kind: t.kind }), {});
    if (msg) msg.textContent = "На Диске: " + (r.path || "ok");
  } catch (err) {
    if (msg) msg.textContent = "Ошибка: " + err.message;
  }
}


// ---- Импорт отправок из локальных папок WB (T-57) ----
const WH_PATHS_STATUS = {
  new: "Новая",
  imported: "Импортирована",
  bad_name: "Плохое имя",
  no_file: "Нет DB*.xlsm",
  error: "Ошибка",
};
const whPathsHeaders = [
  { k: "folder", label: "Папка", render: cellFmts.text, tip: "Имя папки внутри выбранного корня. Именно оно вместе со связкой образует ключ, по которому повторный импорт обновляет документ." },
  { k: "status_label", label: "Статус", render: (v, r) => `<span class="tag paths-${r.status}">${escapeHtml(v)}</span>`, tip: "Новая — ещё не импортирована. Импортирована — документ уже есть. Плохое имя — не разобрана дата. Нет DB*.xlsm — в папке нет файла. Ошибка — не удалось прочитать файл." },
  { k: "date", label: "Дата", render: cellFmts.text, tip: "Дата из имени папки. Двузначный год читается как 20xx." },
  { k: "note", label: "Примечание", render: cellFmts.text, tip: "Остаток имени папки после даты." },
  { k: "file", label: "Файл", render: cellFmts.text, tip: "Какой DB*.xlsm выбран. Если файлов несколько, берётся самый свежий по времени изменения, а альтернативы перечислены в предупреждении." },
  { k: "warning", label: "Предупреждение", render: cellFmts.text, tip: "Например, несколько файлов DB*.xlsm в папке. Импорт при этом не блокируется." },
  { k: "_a", label: "", render: (v, r) => r._canImport ? '<button class="btn small" data-paths-idx="' + r._idx + '">Импорт</button>' : "", tip: "Импортировать только эту папку. Остатки меняются сразу; повторный импорт в режиме «Обновлять существующие» перезапишет документ." },
];
// Список папок из последнего сканирования. Статусы приходят с сервера:
// new | imported | bad_name | no_file | error (см. scan_folders).
let whPathsRows = [];
// Идёт запрос — блокируем кнопки, чтобы не запускать скан/импорт параллельно.
let whPathsBusy = false;
// Справочник контрагентов подгружаем один раз за сессию.
let whPathsCpLoaded = false;
// Кандидаты путей из GET /warehouse/paths/settings (оба варианта: C:\ и E:\).
let whPathsRoots = [];
// Был ли успешный скан для текущей связки/пути. Нужен, чтобы не показывать
// «Импортировать» до того, как пользователь увидел список папок.
let whPathsScanned = false;
// Значение селекта «Другой путь…»: в этом режиме путь берётся из input.
const WH_PATHS_CUSTOM = "__custom__";

function whPathsSetMsg(text) {
  const el = $("#whPathsMsg");
  if (el) el.textContent = text || "";
}

// Сколько папок можно импортировать в текущем режиме: новые + (в режиме
// «Обновлять существующие») уже импортированные, которые можно перезаписать.
function whPathsImportableCount() {
  const mode = $("#whPathsMode")?.value === "update" ? "update" : "new";
  return whPathsRows.filter((r) => r.status === "new" || (r.status === "imported" && mode === "update")).length;
}

// Кнопка импорта: текст с количеством и доступность зависят от скана и режима.
// Пока скан не сделан — кнопка выключена, чтобы не было «пустого» импорта.
function whPathsUpdateImportButton() {
  const btn = $("#whPathsImport");
  if (!btn) return;
  const mode = $("#whPathsMode")?.value === "update" ? "update" : "new";
  const n = whPathsImportableCount();
  const verb = mode === "update" ? "Обновить все" : "Импортировать все новые";
  btn.textContent = verb + (whPathsScanned ? " (" + n + ")" : "");
  btn.disabled = whPathsBusy || !whPathsScanned || n === 0;
  btn.title = !whPathsScanned
    ? "Сначала нажмите «Проверить папки» — тогда станет известно, что импортировать"
    : n === 0
      ? "Подходящих папок нет: всё уже импортировано или папки с ошибками"
      : (mode === "update" ? "Перезаписать" : "Импортировать") + " " + n + " папок по одной";
}

function whPathsSetBusy(busy) {
  whPathsBusy = !!busy;
  for (const id of ["whPathsSave", "whPathsScan", "whPathsImport", "whPathsCabinet", "whPathsRoot", "whPathsRootCustom"]) {
    const el = $("#" + id);
    if (el) el.disabled = whPathsBusy;
  }
  const p = $("#whPathsProgress");
  if (p && !whPathsBusy) { p.max = 1; p.value = 0; }
  if (!whPathsBusy) whPathsUpdateImportButton();
}

function whPathsCabinetId() {
  const el = $("#whPathsCabinet");
  return el && el.value ? Number(el.value) : null;
}

function fillWhPathsCabinets() {
  const sel = $("#whPathsCabinet");
  if (!sel) return;
  const prev = sel.value;
  let h = "";
  for (const comp of (cabState.companies || [])) {
    for (const lk of (comp.links || [])) {
      if (lk.marketplace !== "wb") continue;
      h += '<option value="' + lk.id + '">' + escapeHtml(lk.owner || lk.name || ("Связка " + lk.id)) + "</option>";
    }
  }
  if (!h) h = '<option value="">Нет WB-связок</option>';
  sel.innerHTML = h;
  const cur = cabState.current;
  const wanted = prev || (cur && cur.marketplace === "wb" ? String(cur.id) : "");
  if (wanted && sel.querySelector('option[value="' + wanted + '"]')) sel.value = wanted;
}

async function loadWhPathsCounterparties() {
  if (whPathsCpLoaded) return;
  const sel = $("#whPathsCounterparty");
  if (!sel) return;
  try {
    const data = await api("/warehouse/counterparties");
    sel.innerHTML = (data.rows || []).map((cp) =>
      '<option value="' + cp.id + '">' + escapeHtml(cp.name) + "</option>").join("");
    whPathsCpLoaded = true;
  } catch (err) {
    whPathsSetMsg("Не удалось загрузить контрагентов: " + err.message);
  }
}

// Заполнить селект путей кандидатами с сервера.
// Показываем ОБА дефолтных пути связки (C:\YandexDisk\... и E:\Мой диск\...):
// ✓ — путь доступен, ✗ — папка/диск сейчас не найдены. Плюс «Другой путь…».
function fillWhPathsRoots(s) {
  const sel = $("#whPathsRoot");
  if (!sel) return;
  whPathsRoots = s.roots || [];
  const root = (s.root || "").trim();
  const seen = new Set();
  sel.innerHTML = "";
  const addOpt = (value, label) => {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    sel.appendChild(opt);
  };
  for (const r of whPathsRoots) {
    if (!r || !r.path || seen.has(r.path)) continue;
    seen.add(r.path);
    addOpt(r.path, (r.exists ? "✓ " : "✗ ") + r.path + (r.exists ? "" : " — папка не найдена"));
  }
  // Сохранённый путь мог быть введён вручную и не совпадать с дефолтами —
  // добавляем его отдельной опцией, чтобы он не «терялся» в селекте.
  if (root && !seen.has(root)) {
    seen.add(root);
    addOpt(root, (s.root_exists ? "✓ " : "✗ ") + root + " (сохранённый путь)");
  }
  if (!sel.options.length) addOpt("", "Нет дефолтного пути для этой связки");
  addOpt(WH_PATHS_CUSTOM, "Другой путь…");
  // Выбранный путь: сохранённый, иначе первый кандидат.
  sel.value = root && seen.has(root) ? root : sel.options[0].value;
  syncWhPathsRootUI();
}

// Показать/спрятать поле «свой путь» и подсказать, доступна ли папка.
function syncWhPathsRootUI() {
  const sel = $("#whPathsRoot");
  const customEl = $("#whPathsRootCustom");
  const hint = $("#whPathsRootHint");
  if (!sel) return;
  const isCustom = sel.value === WH_PATHS_CUSTOM;
  if (customEl) {
    customEl.classList.toggle("hidden", !isCustom);
    if (!isCustom) customEl.value = "";
  }
  const value = isCustom ? (customEl?.value || "").trim() : (sel.value || "").trim();
  let text = "";
  if (!value) {
    text = "Путь не задан — проверка папок не запустится.";
  } else {
    const info = whPathsRoots.find((r) => r.path === value);
    if (info && info.exists) text = "✓ Папка доступна.";
    else if (info) text = "✗ Папка не найдена — проверьте, подключён ли диск.";
    else text = "Свой путь: существование проверится при сканировании.";
  }
  if (hint) hint.textContent = text;
}

// Текущее значение пути: из селекта или из поля «свой путь».
function whPathsRootValue() {
  const sel = $("#whPathsRoot");
  if (!sel) return "";
  if (sel.value === WH_PATHS_CUSTOM) return ($("#whPathsRootCustom")?.value || "").trim();
  return (sel.value || "").trim();
}

// Сбросить результаты скана (например, при смене связки/пути): старая таблица
// относится к другому корню и показывать её нельзя.
function whPathsResetScan(msg) {
  whPathsRows = [];
  whPathsScanned = false;
  renderWhPathsResults();
  whPathsSetMsg(msg || "");
}

// Загрузить настройки связки и заполнить все поля панели.
// Сервер отдаёт вместе с настройками roots (оба дефолтных пути + exists).
async function loadWhPathsSettings() {
  const id = whPathsCabinetId();
  if (!id) {
    whPathsResetScan("");
    return;
  }
  try {
    const s = await api("/warehouse/paths/settings?cabinet_id=" + id);
    fillWhPathsRoots(s);
    const modeEl = $("#whPathsMode");
    if (modeEl) modeEl.value = s.mode === "update" ? "update" : "new";
    const priceEl = $("#whPathsPriceMode");
    if (priceEl) priceEl.value = s.price_mode === "zero" ? "zero" : "cost";
    const sheetEl = $("#whPathsSheet");
    if (sheetEl) sheetEl.value = s.sheet || "ОПРЕДЛАРТ";
    const archEl = $("#whPathsSkipArchive");
    if (archEl) archEl.checked = s.skip_archive !== false;
    const cpEl = $("#whPathsCounterparty");
    if (cpEl && s.counterparty_id != null) {
      const val = String(s.counterparty_id);
      if (!cpEl.querySelector('option[value="' + val + '"]')) {
        const opt = document.createElement("option");
        opt.value = val;
        opt.textContent = "Контрагент #" + val;
        cpEl.appendChild(opt);
      }
      cpEl.value = val;
    }
    whPathsResetScan("");
  } catch (err) {
    whPathsSetMsg("Не удалось загрузить настройки: " + err.message);
  }
}

function collectWhPathsSettings() {
  return {
    root: whPathsRootValue(),
    mode: $("#whPathsMode")?.value === "update" ? "update" : "new",
    price_mode: $("#whPathsPriceMode")?.value === "zero" ? "zero" : "cost",
    counterparty_id: Number($("#whPathsCounterparty")?.value || 1),
    sheet: ($("#whPathsSheet")?.value || "ОПРЕДЛАРТ").trim() || "ОПРЕДЛАРТ",
    skip_archive: !!$("#whPathsSkipArchive")?.checked,
  };
}

async function saveWhPathsSettings(silent) {
  const id = whPathsCabinetId();
  if (!id) {
    if (!silent) whPathsSetMsg("Выберите WB-связку");
    return false;
  }
  try {
    await apiPut("/warehouse/paths/settings", { cabinet_id: id, settings: collectWhPathsSettings() });
    if (!silent) whPathsSetMsg("Настройки сохранены");
    return true;
  } catch (err) {
    whPathsSetMsg("Не удалось сохранить: " + err.message);
    return false;
  }
}

function renderWhPathsResults() {
  const box = $("#whPathsResultsTable");
  if (!box) return;
  const mode = $("#whPathsMode")?.value || "new";
  const rows = whPathsRows.map((r, idx) => ({
    ...r,
    _idx: idx,
    status_label: WH_PATHS_STATUS[r.status] || r.status || "",
    _canImport: r.status === "new" || (r.status === "imported" && mode === "update"),
  }));
  pagedTable(box, whPathsHeaders, rows);
  // Количество новых папок могло измениться (после скана/импорта) — обновляем
  // подпись и доступность кнопки «Импортировать все новые (N)».
  whPathsUpdateImportButton();
}

async function scanWhPaths() {
  if (whPathsBusy) return;
  // Перед сканом сохраняем выбранный путь и параметры: скан идёт по ним.
  if (!(await saveWhPathsSettings(true))) return;
  whPathsSetBusy(true);
  whPathsSetMsg("Проверяю папки…");
  try {
    const data = await apiPost("/warehouse/paths/scan", { cabinet_id: whPathsCabinetId() });
    whPathsRows = data.items || [];
    whPathsScanned = true;
    renderWhPathsResults();
    const s = data.summary || {};
    whPathsSetMsg("Папок: " + fmt((data.items || []).length) +
      " · новых: " + fmt(s.new || 0) + " · уже импортировано: " + fmt(s.imported || 0) +
      " · без файла: " + fmt(s.no_file || 0) + " · плохое имя: " + fmt(s.bad_name || 0) +
      (whPathsImportableCount() ? " · нажмите «Импортировать все новые (" + fmt(whPathsImportableCount()) + ")»" : ""));
  } catch (err) {
    whPathsScanned = false;
    whPathsSetMsg("Ошибка проверки: " + err.message);
  } finally {
    whPathsSetBusy(false);
  }
}

// Автопроверка папок после открытия панели и смены связки/пути: пользователь
// сразу видит все папки и сколько из них новых, не нужно угадывать кнопку.
async function whPathsAutoScan() {
  if (!whPathsCabinetId() || !whPathsRootValue()) {
    whPathsResetScan("Выберите путь к папкам отправок");
    return;
  }
  await scanWhPaths();
}

// Смена связки: у каждой связки свой путь и свои настройки — перечитываем их
// и сразу проверяем папки нового корня.
async function whPathsCabinetChanged() {
  await loadWhPathsSettings();
  await whPathsAutoScan();
}

// Смена пути в селекте. «Другой путь…» только показывает поле ввода —
// сканировать будем после того, как пользователь введёт путь.
async function whPathsRootSelectChanged() {
  syncWhPathsRootUI();
  if ($("#whPathsRoot")?.value === WH_PATHS_CUSTOM) {
    whPathsResetScan("Введите свой путь в поле выше");
    $("#whPathsRootCustom")?.focus();
    return;
  }
  await whPathsAutoScan();
}

// Пользователь ввёл свой путь и подтвердил (Enter/blur) — проверяем папки.
async function whPathsRootCustomChanged() {
  syncWhPathsRootUI();
  await whPathsAutoScan();
}

// Режим «новые/обновлять» не меняет список папок, но меняет количество
// доступных к импорту — перерисовываем таблицу и кнопку без скана.
function whPathsModeChanged() {
  renderWhPathsResults();
  whPathsUpdateImportButton();
}

async function importWhPathsRow(idx) {
  const row = whPathsRows[idx];
  if (!row || whPathsBusy) return false;
  whPathsSetBusy(true);
  whPathsSetMsg("Импортирую «" + row.folder + "»…");
  try {
    const r = await apiPost("/warehouse/paths/import", {
      cabinet_id: whPathsCabinetId(),
      folder: row.folder,
      mode: $("#whPathsMode")?.value === "update" ? "update" : "new",
      dry_run: false,
    });
    row.status = "imported";
    if (r.warning) row.warning = r.warning;
    whPathsSetMsg("Импортировано: позиций " + fmt(r.items_count || 0) +
      ", сумма " + fmtMoney(r.total || 0) +
      (r.unmatched && r.unmatched.length ? " · нет в каталоге: " + fmt(r.unmatched.length) : ""));
    renderWhPathsResults();
    return true;
  } catch (err) {
    row.status = "error";
    row.warning = err.message;
    renderWhPathsResults();
    whPathsSetMsg("Ошибка импорта «" + row.folder + "»: " + err.message);
    return false;
  } finally {
    whPathsSetBusy(false);
  }
}

async function importAllWhPaths() {
  if (whPathsBusy) return;
  if (!whPathsScanned) {
    whPathsSetMsg("Сначала нажмите «Проверить папки»");
    return;
  }
  // В режиме «Только новые» берём статус new, в «Обновлять существующие» —
  // ещё и imported (их документ будет перезаписан).
  const mode = $("#whPathsMode")?.value === "update" ? "update" : "new";
  const idxs = whPathsRows
    .map((r, i) => ({ r, i }))
    .filter(({ r }) => r.status === "new" || (r.status === "imported" && mode === "update"))
    .map(({ i }) => i);
  if (!idxs.length) {
    whPathsSetMsg("Нет папок для импорта в выбранном режиме");
    return;
  }
  // Прогресс считаем по числу папок; кнопки блокируем на каждом шаге.
  const p = $("#whPathsProgress");
  if (p) { p.max = idxs.length; p.value = 0; }
  let ok = 0, failed = 0;
  for (let n = 0; n < idxs.length; n++) {
    const idx = idxs[n];
    const row = whPathsRows[idx];
    whPathsSetBusy(true);
    whPathsSetMsg("Импорт " + (n + 1) + " из " + idxs.length + ": «" + row.folder + "»…");
    try {
      const r = await apiPost("/warehouse/paths/import", {
        cabinet_id: whPathsCabinetId(),
        folder: row.folder,
        mode,
        dry_run: false,
      });
      row.status = "imported";
      if (r.warning) row.warning = r.warning;
      ok++;
    } catch (err) {
      row.status = "error";
      row.warning = err.message;
      failed++;
    }
    if (p) p.value = n + 1;
    renderWhPathsResults();
  }
  whPathsSetBusy(false);
  whPathsSetMsg("Импорт завершён: успешно " + ok + ", ошибок " + failed +
    " · документы обновлены в таблице ниже");
  // После импорта обновляем список отправок, чтобы новые документы были видны
  // сразу, без перезагрузки страницы.
  if (ok && currentTab === "wh-shipment") {
    await loadWhShipCabinets(true);
    await renderWhShipments();
  }
}

async function openWhPathsPanel() {
  const panel = $("#whShipmentPathsPanel");
  if (!panel) return;
  if (!panel.classList.contains("hidden")) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  if (!cabState.companies || !cabState.companies.length) await loadCabinets();
  fillWhPathsCabinets();
  await loadWhPathsCounterparties();
  // Настройки + автопроверка папок: при открытии панели сразу видно, сколько
  // папок в корне и сколько из них ещё не импортировано (а не только 440).
  await loadWhPathsSettings();
  whPathsSetMsg("");
  await whPathsAutoScan();
}

const replenishHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text, pinned: true, tip: "Артикул товара из каталога «Наш склад → Товары»." },
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text, tip: "nmID карточки Wildberries (из «Карточек товара»). В отчётах WB остатки приходят с nmID — по нему стыкуется товар с WB-складом." },
  { k: "name", label: "Наименование", render: (v) => (v == null || v === "") ? "—" : v, tip: "Название товара из каталога (или из детализации)." },
  { k: "actual_mp", label: "Карточка", render: (v) => (v == null || v === "") ? "—"
    : v.split(",").map((x) => MP_LABELS[x] || x).join(" / "), tip: "На каком маркетплейсе есть карточка товара. Сверка по артикулу и штрихкоду; без карточки товар неактуален." },
  { k: "status_label", label: "Статус", render: (v, r) => `<span class="tag st-${r.status}">${v}</span>`, tip: "Срочно — есть дефицит или нужен докуп; Нет нигде — продажи есть, а остатков нет; Норма — запаса хватает; Неактуальный — нет карточки на WB/Ozon." },
  { k: "demand", label: "Спрос, шт/д", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 2), tip: "Скорость продаж: (продажи − возвраты) за выбранное окно, штук в день." },
  { k: "demand_wb", label: "WB, шт/д", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 2), tip: "Скорость продаж только по WB за окно, штук в день (продажи − возвраты)." },
  { k: "demand_oz", label: "Ozon, шт/д", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 2), tip: "Скорость продаж только по Ozon за окно, штук в день (продажи − возвраты)." },
  { k: "wb_sells", label: "Продано WB, шт", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Сколько штук продано на WB за выбранное окно, шт, нетто (продажи − возвраты). Продано WB ÷ дни окна = «WB, шт/д»." },
  { k: "return_rate", label: "Возвраты, %", num: true, render: (v) => v == null ? "—" : fmtPct(v), tip: "Доля возвратов: возвраты ÷ (продажи + возвраты) за окно, %." },
  { k: "our_stock", label: "У нас, шт", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Остаток на нашем складе: начальный + приход − отгрузка по документам." },
  { k: "supplier_in_way", label: "В пути от поставщиков", num: true, render: cellFmts.intZero, tip: "Товар едет от поставщика на наш склад и ещё не принят. Уменьшает «Купить у поставщика» — повторно его не заказываем. В доступное для отгрузки не входит, пока не принят на склад." },
  { k: "mp_in_way", label: "В пути на маркетплейсы", num: true, render: cellFmts.intZero, tip: "Наш товар отгружен на WB/Ozon, но склад маркетплейса его ещё не принял. Уменьшает дефицит и «Дослать» этого МП, поэтому повторно туда не отгружается. Не путать с «WB в пути» / «Ozon в пути» — это данные маркетплейса о его перемещениях." },
  { k: "our_cost", label: "Себест-ть", num: true, render: cellFmts.money, tip: "Себестоимость из каталога товаров; если не задана — оценка по умолчанию." },
  { k: "wb_avail", label: "WB доступно", num: true, render: cellFmts.intZero, tip: "Доступно к продаже на WB: остатки на складах (quantity_full) + в пути по данным WB + наши поставки в пути на WB, ещё не принятые складом." },
  { k: "wb_in_way", label: "WB в пути", num: true, render: cellFmts.intZero, tip: "Товар в пути на склады WB (уже отгружен со склада WB-поставщика или в поставке)." },
  { k: "wb_doc", label: "WB, дн", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 1), tip: "Запас на WB в днях: доступно ÷ спрос в день. Идеал — целевой запас (по умолчанию 30 дн)." },
  { k: "wb_def", label: "WB дефицит", num: true, render: (v) => (v || 0) > 0 ? `<span class="pos">+${fmt(v)}</span>` : "—", tip: "Дефицит WB до целевого запаса. Считается как «Дослать» из плана подсортировки (как PDF: скорость 180 дн, +1 шт в пустой размер карточки, учёт прибыльности) — чтобы в окне без WB-продаж не было 0 при пустой карточке. Что нужно довезти на WB." },
  { k: "to_sort", label: "Дослать", num: true, render: (v) => (v || 0) > 0 ? `<span class="pos">+${fmt(v)}</span>` : "—", tip: "План подсортировки на WB, как в PDF: итог по карточке = скорость продаж 180 дн за вычетом доступного, +1 шт в пустой размер, с учётом прибыльности. То же значение, что «WB дефицит» (для артикулов с WB). При заданном «Пожелании» — ручной итог: N шт раскидываются по размерам по выгоде товара, шаг размера — из тулбара." },
  { k: "oz_avail", label: "Ozon доступно", num: true, render: cellFmts.intZero, tip: "Доступно к продаже на Ozon: остатки на складах + в пути по данным Ozon + наши поставки в пути на Ozon, ещё не принятые складом." },
  { k: "oz_in_way", label: "Ozon в пути", num: true, render: cellFmts.intZero, tip: "Товар в пути на склады Ozon." },
  { k: "oz_doc", label: "Ozon, дн", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 1), tip: "Запас на Ozon в днях: доступно ÷ спрос в день. Идеал — целевой запас." },
  { k: "oz_def", label: "Ozon дефицит", num: true, render: (v) => (v || 0) > 0 ? `<span class="pos">+${fmt(v)}</span>` : "—", tip: "Дефицит Ozon до целевого запаса: целевые дни × спрос в день − доступно." },
  { k: "ship_wb", label: "Отгрузить WB", num: true, render: (v) => (v || 0) > 0 ? `<b>${fmt(v)}</b>` : "—", tip: "Сколько отгрузить с нашего склада на WB: покрытие дефицита WB. Приоритет — товару с самым низким запасом в днях, при равенстве — более маржинальному." },
  { k: "ship_oz", label: "Отгрузить Ozon", num: true, render: (v) => (v || 0) > 0 ? `<b>${fmt(v)}</b>` : "—", tip: "Сколько отгрузить с нашего склада на Ozon: покрытие дефицита Ozon (по той же логике приоритета, что и WB)." },
  { k: "need_buy", label: "Купить у поставщика", num: true, render: (v) => (v || 0) > 0 ? `<b>${fmt(v)}</b>` : "—", tip: "Сколько докупить у поставщика, чтобы общий запас (наш склад + WB + Ozon) покрывал целевой запас в днях продаж." },
  { k: "margin_per_one", label: "Маржа/шт", num: true, render: cellFmts.money, tip: "Маржа (после себестоимости и расходов маркетплейса) в расчёте на одну проданную штуку." },
  { k: "margin_pct", label: "Рент-сть, %", num: true, render: cellFmts.pct, tip: "Рентабельность: маржа ÷ сумма к перечислению, %." },
  { k: "margin", label: "Прибыль", num: true, render: cellFmts.money, tip: "Прибыль за окно по артикулу: к перечислению − расходы маркетплейса − себестоимость проданного." },
  { k: "margin_gross", label: "Маржа, до себестоимости", num: true, render: cellFmts.money, tip: "Маржа до вычета себестоимости: к перечислению − расходы маркетплейса. Показывает запас до себестоимости проданного." },
  { k: "sells", label: "Продано, шт", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Продано за окно суммарно по WB и Ozon, шт (с учётом возвратов)." },
  { k: "returns_qty", label: "Возвраты, шт", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Возвраты покупателей за окно по WB и Ozon, шт." },
  { k: "income", label: "К перечислению, руб", num: true, render: cellFmts.money, tip: "Сумма к перечислению маркетплейсами за окно: WB + Ozon после всех удержаний." },
  { k: "oz_qty", label: "Ozon склад, шт", num: true, render: cellFmts.int, tip: "Остаток на складах Ozon (свободный + резерв) по последнему срезу." },
  { k: "wb_qty", label: "WB склад, шт", num: true, render: cellFmts.int, tip: "Остаток на складах WB (quantity) по последнему срезу, все склады суммой." },
];

const replenishSizeHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text, pinned: true, tip: "Артикул товара из каталога." },
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text, tip: "nmID карточки Wildberries (из «Карточек товара»). Одинаков для всех размеров артикула." },
  { k: "size", label: "Размер", render: (v) => (v == null || v === "") ? "—" : v, tip: "Технологический размер. Разрез по размерам доступен для продаж WB (tech_size) и остатков складов; у Ozon размера в продажах нет — Ozon-спрос только по артикулу." },
  { k: "barcode", label: "Штрихкод", render: cellFmts.text, tip: "Штрихкод размера: из каталога размеров («Наш склад → Товары»), отчёта WB или остатков складов маркетплейсов." },
  { k: "name", label: "Наименование", render: (v) => (v == null || v === "") ? "—" : v, tip: "Название товара из каталога (или из детализации)." },
  { k: "actual_mp", label: "Карточка", render: (v) => (v == null || v === "") ? "—"
    : v.split(",").map((x) => MP_LABELS[x] || x).join(" / "), tip: "Где есть карточка (сверка по артикулу/штрихкоду); без карточки товар неактуален." },
  { k: "status_label", label: "Статус", render: (v, r) => `<span class="tag st-${r.status}">${v}</span>`, tip: "Статус по размеру (по WB-спросу и остаткам размера; «Нет нигде» — продажи есть, остатков по размеру и на нашем складе нет)." },
  { k: "wb_sells", label: "Продано WB", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Продано на WB по этому размеру за окно, шт (нетто: продажи − возвраты)." },
  { k: "wb_vel", label: "Спрос WB, шт/д", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 2), tip: "Спрос по размеру на WB: продажи (без возвратов) за окно ÷ дни, шт/день." },
  { k: "wb_avail", label: "WB доступно", num: true, render: cellFmts.intZero, tip: "Доступно к продаже на WB по этому размеру: остаток (quantity_full) + в пути по данным WB + наши поставки в пути на WB, ещё не принятые складом." },
  { k: "wb_in_way", label: "WB в пути", num: true, render: cellFmts.intZero, tip: "В пути на склады WB по этому размеру (данные WB)." },
  { k: "supplier_in_way", label: "В пути от поставщиков", num: true, render: cellFmts.intZero, tip: "Этот размер едет от поставщика на наш склад и ещё не принят. Уменьшает закупку, но не считается доступным для отгрузки, пока не принят на склад." },
  { k: "mp_in_way", label: "В пути на маркетплейсы", num: true, render: cellFmts.intZero, tip: "Этот размер отгружен на WB/Ozon, но склад маркетплейса его ещё не принял. Уменьшает дефицит и «Дослать» этого МП." },
  { k: "wb_doc", label: "WB, дн", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 1), tip: "Запас этого размера на WB в днях: доступно ÷ спрос в день." },
  { k: "wb_def", label: "WB дефицит", num: true, render: (v) => (v || 0) > 0 ? `<span class="pos">+${fmt(v)}</span>` : "—", tip: "Дефицит размера на WB до целевого запаса. Считается как «Дослать» из плана подсортировки (как PDF: скорость 180 дн, +1 шт в пустой размер карточки, учёт прибыльности) — чтобы пустой живой размер не показывал 0." },
  { k: "to_sort", label: "Дослать", num: true, render: (v) => (v || 0) > 0 ? `<span class="pos">+${fmt(v)}</span>` : "—", tip: "План подсортировки на WB по этому размеру, как в PDF: скорость 180 дн за вычетом доступного, +1 шт в пустой размер карточки, с учётом прибыльности. То же значение, что «WB дефицит». При «Пожелании» размер входит в план по шагу лесенки (см. тулбар)." },
  { k: "ship_wb", label: "Отгрузить WB", num: true, render: (v) => (v || 0) > 0 ? `<b>${fmt(v)}</b>` : "—", tip: "Сколько отгрузить этого размера с нашего склада на WB: покрытие дефицита размера; приоритет — самому низкому запасу в днях." },
  { k: "our_stock", label: "У нас, шт", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Остаток на нашем складе — по всему артикулу (по размерам склад не ведётся)." },
  { k: "margin_per_one", label: "Маржа/шт", num: true, render: cellFmts.money, tip: "Маржа/шт по артикулу целиком (по размерам не раскладывается)." },
  { k: "margin_pct", label: "Рент-сть, %", num: true, render: cellFmts.pct, tip: "Рентабельность по артикулу целиком, %." },
  { k: "margin", label: "Прибыль", num: true, render: cellFmts.money, tip: "Прибыль по артикулу целиком: к перечислению − расходы маркетплейса − себестоимость проданного. По размерам себестоимость не раскладывается." },
  { k: "margin_gross", label: "Маржа, до себестоимости", num: true, render: cellFmts.money, tip: "Маржа по артикулу до вычета себестоимости. По размерам не раскладывается — показывает запас до себестоимости целиком по товару." },
  { k: "wb_net", label: "Продажи WB нетто, шт", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Продажи этого размера на WB за окно нетто (продажи − возвраты, без минусовых возвратов)." },
  { k: "wb_ret", label: "Возвраты WB, шт", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Возвраты этого размера на WB за окно, шт." },
  { k: "wb_qty", label: "WB склад, шт", num: true, render: cellFmts.int, tip: "Остаток этого размера на складах WB (quantity) по последнему срезу." },
];

function replenishView() {
  const el = $("#replenishView");
  return (el && el.value) || "article";
}

// Связка, выбранная в «Потребности» (пустое значение = активная из шапки).
function replenishCabLink() {
  const el = $("#replenishCabinet");
  const id = el && el.value;
  if (id) {
    for (const comp of (cabState.companies || [])) {
      for (const lk of (comp.links || [])) {
        if (String(lk.id) === String(id)) return lk;
      }
    }
  }
  return cabState.current || cabLinkActive();
}

// «Вид таблицы» в «Потребности»: размерный разрез — только у WB.
// У связки Ozon размеров в продажах нет, поэтому вид принудительно
// переключается на «по артикулам», а опция «размеры» блокируется.
function syncReplenishView() {
  const sel = $("#replenishView");
  if (!sel) return;
  const lk = replenishCabLink();
  const ozView = lk && lk.marketplace === "ozon";
  const opt = sel.querySelector('option[value="sizes"]');
  if (opt) {
    opt.disabled = !!ozView;
    opt.hidden = !!ozView;
  }
  if (ozView && sel.value !== "article") sel.value = "article";
  const hz = $("#replenishHideZeroSizes");
  if (hz) hz.disabled = !!ozView;
  const wsh = $("#replenishWish");
  if (wsh) wsh.disabled = !!ozView;
  const wshStep = $("#replenishWishStep");
  if (wshStep) wshStep.disabled = !!ozView;
  const wshBtn = $("#btnReplenishWish");
  if (wshBtn) wshBtn.disabled = !!ozView;
  const lim = $("#replenishMaxPerSize");
  if (lim) lim.disabled = !!ozView;
  const rehab = $("#replenishRehabUnits");
  if (rehab) rehab.disabled = !!ozView;
  syncReplenishWishBtn();
  sel.title = ozView
    ? "Связка Ozon: доступен только разрез по артикулам — размеров в продажах Ozon нет"
    : "Режим таблицы: по артикулам (сводно, включая Ozon) или по размерам (WB)";
  if (sel._menuSync) sel._menuSync();
}

function _footSum(rows, k) { return rows.reduce((a, r) => a + (Number(r[k]) || 0), 0); }

function _footAvg(rows, k, dp) {
  let s = 0, c = 0;
  for (const r of rows) {
    const n = Number(r[k]);
    if (r[k] != null && r[k] !== "" && isFinite(n)) { s += n; c++; }
  }
  if (!c) return null;
  const o = { avg: s / c };
  if (dp === "pct") o.pct = true; else if (dp != null) o.dp = dp;
  return o;
}

// Строки вида «по размерам»: значения, заданные по артикулу целиком (склад,
// маржа/шт, рентабельность), повторяются в каждом размере — для итогов берём
// их один раз на уникальный артикул.
function _uniqByArticle(rows) {
  const seen = new Set();
  const out = [];
  for (const r of rows) {
    const a = r.article == null ? "" : String(r.article);
    if (seen.has(a)) continue;
    seen.add(a); out.push(r);
  }
  return out;
}

function _footSumByArticle(rows, k) { return _footSum(_uniqByArticle(rows), k); }

function _footAvgByArticle(rows, k, dp) { return _footAvg(_uniqByArticle(rows), k, dp); }

// Итоги вида «По артикулам»: сумма — для остатков/дефицитов/отгрузок/докупки,
// среднее (≈) — для скоростей, дней запаса, долей возвратов и маржи/шт.
function replenishFooters(rows) {
  if (!rows || !rows.length) return null;
  const t = {
    wb_sells: _footSum(rows, "wb_sells"),
    our_stock: _footSum(rows, "our_stock"),
    our_cost: _footAvg(rows, "our_cost", 2),
    wb_avail: _footSum(rows, "wb_avail"), wb_in_way: _footSum(rows, "wb_in_way"),
    supplier_in_way: _footSum(rows, "supplier_in_way"),
    mp_in_way: _footSum(rows, "mp_in_way"),
    wb_def: _footSum(rows, "wb_def"), to_sort: _footSum(rows, "to_sort"),
    oz_avail: _footSum(rows, "oz_avail"), oz_in_way: _footSum(rows, "oz_in_way"),
    oz_def: _footSum(rows, "oz_def"),
    ship_wb: _footSum(rows, "ship_wb"), ship_oz: _footSum(rows, "ship_oz"),
    need_buy: _footSum(rows, "need_buy"), margin: _footSum(rows, "margin"),
    margin_gross: _footSum(rows, "margin_gross"),
    sells: _footSum(rows, "sells"), returns_qty: _footSum(rows, "returns_qty"),
    income: _footSum(rows, "income"),
    oz_qty: _footSum(rows, "oz_qty"), wb_qty: _footSum(rows, "wb_qty"),
    demand: _footAvg(rows, "demand", 2),
    demand_wb: _footAvg(rows, "demand_wb", 2), demand_oz: _footAvg(rows, "demand_oz", 2),
    return_rate: _footAvg(rows, "return_rate", "pct"),
    wb_doc: _footAvg(rows, "wb_doc", 1), oz_doc: _footAvg(rows, "oz_doc", 1),
    margin_per_one: _footAvg(rows, "margin_per_one", 2),
    margin_pct: _footAvg(rows, "margin_pct", "pct"),
  };
  Object.keys(t).forEach((k) => { if (t[k] == null) delete t[k]; });
  return t;
}

// Итоги вида «По размерам»: те же принципы — сумма/среднее. Склад, маржа/шт и
// рентабельность заданы по артикулу целиком (повторяются в каждой строке
// размера), поэтому их берём по уникальным артикулам, иначе двойной счёт.
function replenishSizeFooters(rows) {
  if (!rows || !rows.length) return null;
  const t = {
    wb_sells: _footSum(rows, "wb_sells"),
    wb_net: _footSum(rows, "wb_net"), wb_ret: _footSum(rows, "wb_ret"),
    wb_avail: _footSum(rows, "wb_avail"), wb_in_way: _footSum(rows, "wb_in_way"),
    supplier_in_way: _footSum(rows, "supplier_in_way"),
    mp_in_way: _footSum(rows, "mp_in_way"),
    wb_def: _footSum(rows, "wb_def"), to_sort: _footSum(rows, "to_sort"),
    ship_wb: _footSum(rows, "ship_wb"), wb_qty: _footSum(rows, "wb_qty"),
    our_stock: _footSumByArticle(rows, "our_stock"),
    wb_vel: _footAvg(rows, "wb_vel", 2), wb_doc: _footAvg(rows, "wb_doc", 1),
    margin_per_one: _footAvgByArticle(rows, "margin_per_one", 2),
    margin_pct: _footAvgByArticle(rows, "margin_pct", "pct"),
    margin: _footSumByArticle(rows, "margin"),
    margin_gross: _footSumByArticle(rows, "margin_gross"),
  };
  Object.keys(t).forEach((k) => { if (t[k] == null) delete t[k]; });
  return t;
}

function replenishQs(f) {
  const win = Math.max(1, parseInt(($("#replenishWindow") || {}).value, 10) || 30);
  const tgt = Math.max(1, parseInt(($("#replenishTarget") || {}).value, 10) || 30);
  const sortEl = $("#replenishSort");
  const fromEl = $("#fFrom");
  const toEl = $("#fTo");
  const now = new Date();
  let to = toEl && toEl.value ? toEl.value : now.toISOString().slice(0, 10);
  let from = fromEl && fromEl.value ? fromEl.value : "";
  if (!from) {
    const d = new Date(now);
    d.setDate(d.getDate() - (win - 1));
    from = d.toISOString().slice(0, 10);
  }
  const q = {
    date_from: from, date_to: to, window_days: win, target_days: tgt,
    sort: (sortEl && sortEl.value) || "urgency",
    view: replenishView(),
    show_inactive: $("#replenishShowInactive") && $("#replenishShowInactive").checked ? 1 : undefined,
    hide_zero_sizes: $("#replenishHideZeroSizes") && $("#replenishHideZeroSizes").checked ? 1 : undefined,
  };
  if (f.marketplace) q.marketplace = f.marketplace;
  const cab = $("#replenishCabinet");
  if (cab && cab.value) q.cabinet = cab.value;
  const like = tabLike("replenishLike");
  if (like) q.article_like = like;
  const arts = replenishArtsMenu.param();
  if (arts) q.articles = arts;
  const wish = replenishWishValue();
  if (wish > 0) {
    let step = ($("#replenishWishStep") || {}).value || "2";
    try { parseWishStep(step); } catch (e) { step = "2"; }
    q.wish = wish;
    q.wish_step = step;
  }
  const lim = replenishPlanLimit();
  if (lim > 0) q.max_per_size = lim;
  const rehab = replenishRehabUnits();
  if (rehab > 0) q.rehab_units = rehab;
  return qs(q);
}

// «Пожелание» — ручной объём отгрузки на WB. Пусто/0 → без пожелания.
function replenishWishValue() {
  const el = $("#replenishWish");
  const n = parseInt((el || {}).value, 10);
  return isFinite(n) && n > 0 ? n : 0;
}

function replenishPlanLimit() {
  const el = $("#replenishMaxPerSize");
  const n = parseInt((el || {}).value, 10);
  return isFinite(n) && n > 0 ? Math.min(20, n) : 0;
}

function replenishRehabUnits() {
  const el = $("#replenishRehabUnits");
  const n = parseInt((el || {}).value, 10);
  return isFinite(n) && n > 0 ? Math.min(500, n) : 0;
}

// Разбор шага размера «Пожелания»: "2" → [2, 2], "2-4" → [2, 4]. Пусто —
// без шага (все размеры): [1, 1]. Мусор (0, отрицательное, обратный
// диапазон, буквы, лишний дефис) — Error, как в
// app/services/replenish.py::parse_wish_step.
function parseWishStep(spec) {
  const s = String(spec == null ? "" : spec).trim();
  if (s === "") return [1, 1];
  const parts = s.split("-");
  if (parts.length > 2) throw new Error("Некорректный шаг размера: " + s);
  const a = parts[0];
  const b = parts.length === 2 ? parts[1] : a;
  if (!/^\d+$/.test(a) || !/^\d+$/.test(b)) {
    throw new Error("Некорректный шаг размера: " + s);
  }
  const s1 = parseInt(a, 10);
  const s2 = parseInt(b, 10);
  if (s1 < 1 || s2 < 1 || s1 > s2) {
    throw new Error("Некорректный шаг размера: " + s);
  }
  return [s1, s2];
}

async function renderReplenish() {
  const box = $("#replenishTable");
  syncReplenishView();
  let f = {};
  try { f = filters(); } catch (e) { /* пустой объект */ }
  const p = replenishQs(f);
  const exp = $("#exportReplenish");
  if (exp) {
    const cp = colViewParam("replenish");
    exp.href = "/api/export/replenish" + p + (cp ? "&" + cp : "");
  }
  let data;
  try {
    data = await api("/replenish" + p);
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить потребность: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  const isSize = replenishView() === "sizes";
  const msg = statusEl();
  const zeroWhy = msg && !(data.meta || {}).count
    ? artsEmptyReason(tabLike("replenishLike"), data.articles) : "";
  if (msg && zeroWhy) {
    // Пустая таблица при двух фильтрах: называем оба, а не «Строк: 0».
    msg.textContent = zeroWhy + " · окно " + (data.date_from || "—") +
      " … " + (data.date_to || "—");
    delete msg.dataset.tip;
  } else if (msg) {
    const m = data.meta || {};
    const parts = [
      "Окно: " + (data.date_from || "—") + " … " + (data.date_to || "—"),
      "Запас: " + m.target_days + " дн",
      (isSize ? "Размеров: " : "Строк: ") + fmt(m.count),
      "срочно: " + (m.urgent || 0),
      "нет нигде: " + (m.nostock || 0),
      "норма: " + (m.normal || 0),
      "неактуальные (скрыты): " + (m.inactive_total || 0),
    ];
    if (!isSize) {
      parts.push("Докупить: " + fmt(m.need_total) + " шт");
    }
    parts.push(isSize ? "Отгрузить на WB: " + fmt(m.ship_total) + " шт" : "Отгрузить: " + fmt(m.ship_total) + " шт");
    const supT = Number(m.supplier_in_way_total) || 0;
    const mpT = Number(m.mp_in_way_total) || 0;
    if (supT || mpT) {
      parts.push("В пути: от поставщиков " + fmt(supT) + " · на МП " + fmt(mpT) + " шт");
    }
    const wsh = m.wish;
    if (wsh && wsh.total > 0) {
      parts.push(wsh.reason === ""
        ? "Пожелание: " + fmt(wsh.placed) + " из " + fmt(wsh.total) + " шт"
        : "Пожелание не применено: " + fmt(wsh.total) + " шт");
    }
    const sp = m.sort_plan || {};
    if (sp.max_per_size > 0) {
      parts.push("Лимит/размер: " + fmt(sp.max_per_size) + " шт");
    }
    if (sp.rehab && sp.rehab.requested > 0) {
      parts.push("Реабилитация: " + fmt(sp.rehab.placed) + " из "
        + fmt(sp.rehab.requested) + " шт");
    }
    const full = parts.join(" · ");
    if (full.length > 150) {
      msg.textContent = full.slice(0, 150) + "…";
      msg.dataset.tip = full;
    } else {
      msg.textContent = full;
      delete msg.dataset.tip;
    }
  }
  const headers = colViewHeaders("replenish", isSize ? replenishSizeHeaders : replenishHeaders);
  const footers = isSize ? replenishSizeFooters(data.rows || []) : replenishFooters(data.rows || []);
  pagedTable(box, headers, data.rows || [], footers, null, colViewPinKeys("replenish"));
  if (data.articles) {
    replenishArtsMenu.setInfo(data.articles);
    replenishArtsMenu.updateButton();
    replenishArtsMenu.syncNote();
  }
}

// ---- Выгрузка потребности в PDF с фотографиями --------------------------
// У PDF своя раскладка карточки (фото → артикул → размеры → итог), но набор
// галочек по умолчанию берём из видимых колонок «Вида таблицы», чтобы список
// полей не расходился с экраном. Выбранное хранится отдельно от colView.
const REPLENISH_PDF_KEY = "replenishPdf";
const PDF_PHOTO_MAX = 9;

// Окна скорости продаж размера для плана подсортировки. 0 — вся история.
const PDF_VEL_WINDOWS = [
  { v: 180, label: "180 дней" },
  { v: 365, label: "365 дней" },
  { v: 0, label: "всё время" },
];
const PDF_VEL_DEFAULT = 180;

function pdfParams() {
  let s = {};
  try { s = JSON.parse(localStorage.getItem(REPLENISH_PDF_KEY) || "{}") || {}; } catch (e) { s = {}; }
  const n = parseInt(s.photoCount, 10);
  const vd = parseInt(s.velDays, 10);
  return {
    withPhotos: s.withPhotos !== false,
    photoCount: n >= 1 && n <= PDF_PHOTO_MAX ? n : 6,
    velDays: PDF_VEL_WINDOWS.some((w) => w.v === vd) ? vd : PDF_VEL_DEFAULT,
    // галка включена по умолчанию: подсорт по прибыльности полезнее плоских 1 шт
    profit: s.profit !== false,
    // упрощённый PDF «для поставщика»: только фото, артикул, название и
    // размеры с количеством — без аналитики. По умолчанию выключен.
    supplier: s.supplier === true,
    // мобильная раскладка «для поставщика»: 2 крупных фото в ряд, крупнее
    // шрифты. Подразумевает supplier (ставится вместе с ним в меню).
    mobile: s.mobile === true,
  };
}

function savePdfParams(p) {
  try { localStorage.setItem(REPLENISH_PDF_KEY, JSON.stringify(p)); } catch (e) { /* ignore */ }
}

// Колонки для галочек: всё, кроме артикула и размера — они в карточке отдельными строками.
function replenishPdfColumns() {
  return replenishHeaders.filter((h) => h.k !== "article" && h.k !== "size");
}

function replenishPdfCols() {
  // Карточка печатает ровно те колонки, что включены в «Вид таблицы» вида
  // «По артикулам» (режим берём явно — PDF всегда по артикулам, даже когда
  // таблица сейчас открыта в разрезе «По размерам»).
  const st = colViewState("replenish", "article");
  if (!st) return replenishPdfColumns().map((h) => h.k);
  const keys = [];
  for (const h of replenishPdfColumns()) {
    if (st[h.k] !== false) keys.push(h.k);
  }
  return keys;
}

// — PDF из Excel-файла (дропзона в меню PDF) ——————————————————————————
// Файл с правками: состав карточек и атрибуты берутся из него, бюджет
// «Итого дослать» — из колонки «WB дефицит» (пустая ячейка = расчёт по
// складу), размеры/фото/коэффициенты — как в базовом режиме.
let replenishExcel = null; // {name, rows, meta} | null

function isExcelFileName(name) {
  return /\.xlsx$/i.test(String(name || "").trim());
}

function replenishExcelSummary(x) {
  const m = (x && x.meta) || {};
  const parts = [((x && x.name) || "Файл") + " — карточек: " + fmt(m.count || 0)];
  if (m.unknown && m.unknown.length) parts.push("нераспознанные колонки: " + m.unknown.join(", "));
  if (m.dropped) parts.push("без артикула: " + fmt(m.dropped));
  if (m.duplicates) parts.push("дубли колонок: " + fmt(m.duplicates));
  if (m.truncated) parts.push("обрезано строк: " + fmt(m.truncated));
  return parts.join(" · ");
}

async function replenishHttpError(resp) {
  const t = await resp.text();
  try {
    const j = JSON.parse(t);
    if (j && j.detail) return new Error(resp.status + " " + j.detail);
  } catch (e) { /* не JSON — отдаём как есть */ }
  return new Error(resp.status + " " + t);
}

async function loadReplenishExcel(file) {
  const msg = statusEl();
  const say = (t) => {
    if (!msg) return;
    msg.textContent = t;
    delete msg.dataset.tip;
  };
  if (!isExcelFileName(file.name)) {
    say("Нужен файл .xlsx — выгрузка «Потребность» (кнопка «Excel»)");
    return;
  }
  say("Читаю Excel: " + file.name + "…");
  try {
    const fd = new FormData();
    fd.append("file", file, file.name);
    const resp = await fetch("/api/replenish/import-excel", { method: "POST", body: fd });
    if (!resp.ok) throw await replenishHttpError(resp);
    const data = await resp.json();
    if (!data || !data.rows || !data.rows.length) {
      throw new Error("в файле нет строк с артикулом");
    }
    replenishExcel = { name: file.name, rows: data.rows, meta: data.meta || {} };
    buildReplenishPdfMenu();
    say(replenishExcelSummary(replenishExcel));
  } catch (err) {
    replenishExcel = null;
    buildReplenishPdfMenu();
    say("Excel не загрузился: " + err.message);
  }
}

function buildReplenishPdfMenu() {
  const panel = $("#replenishPdfPanel");
  if (!panel) return;
  panel.innerHTML = "";
  const p = pdfParams();

  // Режим «для поставщика»: карточка без аналитики и остатков. Стоит первым —
  // он меняет содержимое всего документа, а не отдельную колонку. Под ним —
  // галочка «мобайл»: та же карточка, но по два крупных фото в ряд и крупнее
  // шрифты, чтобы листать PDF со смартфона.
  const supRow = document.createElement("label");
  supRow.className = "chk";
  const supCb = document.createElement("input");
  supCb.type = "checkbox";
  supCb.checked = p.supplier;
  supCb.title = "Упрощённый PDF «для поставщика»: только фото, артикул, название "
    + "и размеры с количеством к отгрузке (> 0). Без остатков, цен, маржи, "
    + "прибыльности и прочей аналитики — чтобы отправить поставщику список "
    + "«что и сколько нам нужно». Товары, где отгружать нечего, не печатаются";
  supCb.addEventListener("change", (e) => {
    p.supplier = e.target.checked;
    if (!p.supplier) p.mobile = false;
    savePdfParams(p);
    buildReplenishPdfMenu();
  });
  supRow.appendChild(supCb);
  supRow.appendChild(document.createTextNode(" Для поставщика (без аналитики)"));
  panel.appendChild(supRow);

  const mobRow = document.createElement("label");
  mobRow.className = "chk";
  const mobCb = document.createElement("input");
  mobCb.type = "checkbox";
  mobCb.checked = p.supplier && p.mobile;
  mobCb.disabled = !p.supplier;
  mobCb.title = "Мобильная раскладка «для поставщика»: по два крупных фото в ряд, "
    + "крупнее шрифты — удобно листать PDF со смартфона. Работает только вместе "
    + "с галкой «Для поставщика»";
  mobCb.addEventListener("change", (e) => {
    p.mobile = e.target.checked;
    if (p.mobile) p.supplier = true;
    savePdfParams(p);
    buildReplenishPdfMenu();
  });
  mobRow.appendChild(mobCb);
  mobRow.appendChild(document.createTextNode(" Мобайл (2 фото в ряд)"));
  mobRow.classList.toggle("off", !p.supplier);
  panel.appendChild(mobRow);

  const head = document.createElement("label");
  head.className = "chk";
  const cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = p.withPhotos;
  head.appendChild(cb);
  head.appendChild(document.createTextNode(" С фото"));
  panel.appendChild(head);

  const cntRow = document.createElement("label");
  cntRow.className = "chk";
  const sel = document.createElement("select");
  sel.title = "Сколько фотографий выводить на карточку товара — первые по номеру в имени файла";
  for (let i = 1; i <= PDF_PHOTO_MAX; i++) {
    const o = document.createElement("option");
    o.value = String(i);
    o.textContent = i + " фото";
    if (i === p.photoCount) o.selected = true;
    sel.appendChild(o);
  }
  sel.addEventListener("change", (e) => {
    p.photoCount = parseInt(e.target.value, 10) || 6;
    savePdfParams(p);
  });
  cntRow.appendChild(document.createTextNode(" Фото на товар: "));
  cntRow.appendChild(sel);
  panel.appendChild(cntRow);

  const velRow = document.createElement("label");
  velRow.className = "chk";
  const velSel = document.createElement("select");
  velSel.title = "За какое окно считать скорость продаж размера. Короткое окно даёт "
    + "нулевую скорость у размеров, которые давно не продавались; «всё время» "
    + "полезно для сезонных товаров";
  for (const w of PDF_VEL_WINDOWS) {
    const o = document.createElement("option");
    o.value = String(w.v);
    o.textContent = w.label;
    if (w.v === p.velDays) o.selected = true;
    velSel.appendChild(o);
  }
  velSel.addEventListener("change", (e) => {
    const v = parseInt(e.target.value, 10);
    p.velDays = PDF_VEL_WINDOWS.some((w) => w.v === v) ? v : PDF_VEL_DEFAULT;
    savePdfParams(p);
  });
  velRow.appendChild(document.createTextNode(" Скорость по: "));
  velRow.appendChild(velSel);
  panel.appendChild(velRow);
  initMenuSelect(sel);
  initMenuSelect(velSel);

  // Галка прибыльности меняет смысл покрытия, поэтому гасим «Запас»:
  // он при включённой галке не используется, и оставлять его активным
  // с этим значением вводит в заблуждение.
  const profitRow = document.createElement("label");
  profitRow.className = "chk";
  const profitCb = document.createElement("input");
  profitCb.type = "checkbox";
  profitCb.checked = p.profit;
  profitCb.title = "Держать на WB четверть выбранного периода продаж и домножить "
    + "цель на коэффициент по рентабельности: убыточный товар (рентабельность ≤ 0) "
    + "не подсортировывается совсем, 15% → ×1.0, 30% и выше → ×2.0. Коэффициент "
    + "считается по товару целиком: у размеров своей себестоимости нет. Выключенная "
    + "галка возвращает покрытие из поля «Запас» и подсорт 1 шт в пустые размеры";
  const syncTargetField = () => {
    const t = $("#replenishTarget");
    if (!t) return;
    t.disabled = profitCb.checked;
    t.title = profitCb.checked
      ? "Пока включена галка «Учитывать прибыльность», покрытие = период / 4"
      : "Сколько дней продаж держать на WB";
    t.parentElement && t.parentElement.classList.toggle("off", profitCb.checked);
  };
  profitCb.addEventListener("change", (e) => {
    p.profit = e.target.checked;
    savePdfParams(p);
    syncTargetField();
  });
  profitRow.appendChild(profitCb);
  profitRow.appendChild(document.createTextNode(" Учитывать прибыльность"));
  panel.appendChild(profitRow);
  syncTargetField();

  const syncCountSel = () => {
    sel.disabled = !cb.checked;
    cntRow.classList.toggle("off", !cb.checked);
  };
  cb.addEventListener("change", (e) => {
    p.withPhotos = e.target.checked;
    savePdfParams(p);
    syncCountSel();
  });
  syncCountSel();

  const sep = document.createElement("hr");
  sep.style.margin = "4px 0";
  panel.appendChild(sep);

  const hint = document.createElement("div");
  if (p.supplier && p.mobile) {
    hint.textContent = "Для поставщика Мобайл: 2 фото в ряд, крупнее шрифт.";
    hint.title = "Мобильная раскладка: по два крупных фото в ряд и крупнее шрифты, "
      + "чтобы листать PDF со смартфона. Аналитика и остатки не печатаются, "
      + "товары без количества к отгрузке в PDF не попадают.";
  } else if (p.supplier) {
    hint.textContent = "Для поставщика: фото, артикул, название, размеры с количеством.";
    hint.title = "Упрощённый режим: аналитика и остатки не печатаются, а товары "
      + "без количества к отгрузке в PDF не попадают.";
  } else {
    hint.textContent = "Поля карточки — колонки во «Вид таблицы».";
    hint.title = "Карточка печатает колонки, включённые во «Вид таблицы» для вида "
      + "«По артикулам»: включили колонку — она есть и в PDF. Артикул и размер "
      + "печатаются всегда.";
  }
  hint.style.fontSize = "12px";
  hint.style.color = "#666";
  panel.appendChild(hint);

  const tpl = document.createElement("a");
  tpl.className = "btn";
  tpl.href = "/api/export/replenish/template";
  tpl.textContent = "Шаблон Excel";
  tpl.title = "Пустой файл с теми же колонками, что у «Экспорт в Excel»: "
    + "два листа — «Потребность» и «Потребность по размерам». Заполните "
    + "правки и перетащите файл сюда, чтобы собрать PDF из него";
  tpl.style.marginTop = "6px";
  panel.appendChild(tpl);

  // Дропзона Excel / карточка уже загруженного файла.
  const xrow = document.createElement("div");
  if (replenishExcel) {
    xrow.className = "pdf-x";
    const info = document.createElement("div");
    info.className = "pdf-x-info";
    info.textContent = replenishExcelSummary(replenishExcel);
    info.title = "PDF соберётся из файла: состав карточек и атрибуты — из него, "
      + "бюджет «Итого дослать» — из колонки «WB дефицит» (пустая ячейка = расчёт "
      + "по складу), размеры, фото и коэффициенты — как обычно";
    const clr = document.createElement("button");
    clr.type = "button";
    clr.className = "btn pdf-x-clear";
    clr.textContent = "×";
    clr.title = "Убрать файл и снова формировать PDF из таблицы";
    clr.addEventListener("click", () => {
      replenishExcel = null;
      buildReplenishPdfMenu();
      const m = statusEl();
      if (m) {
        m.textContent = "PDF снова из таблицы";
        delete m.dataset.tip;
      }
    });
    xrow.appendChild(info);
    xrow.appendChild(clr);
  } else {
    xrow.className = "pdf-drop-wrap";
    const dz = document.createElement("div");
    dz.className = "pdf-drop";
    dz.textContent = "Excel с правками: перетащите файл сюда или нажмите";
    dz.title = "Файл .xlsx — выгрузка «Потребность», отредактированная в Excel: "
      + "удалили карточки, поправили количества — PDF соберётся из файла. "
      + "Фото и размеры считаются, как обычно";
    const inp = document.createElement("input");
    inp.type = "file";
    inp.accept = ".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
    inp.className = "hidden";
    dz.addEventListener("click", () => inp.click());
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("over");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("over"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("over");
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) loadReplenishExcel(f);
    });
    inp.addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) loadReplenishExcel(f);
      e.target.value = ""; // чтобы тот же файл можно было выбрать повторно
    });
    xrow.appendChild(dz);
    xrow.appendChild(inp);
  }
  panel.appendChild(xrow);

  const go = document.createElement("button");
  go.type = "button";
  go.className = "btn";
  go.textContent = replenishExcel ? "Скачать PDF из Excel" : "Скачать PDF";
  if (p.supplier) go.textContent += p.mobile ? " — для поставщика (мобайл)" : " — для поставщика";
  go.addEventListener("click", () => {
    panel.classList.add("hidden");
    downloadReplenishPdf();
  });
  panel.appendChild(go);
}

function initReplenishPdfMenu() {
  const btn = $("#btnReplenishPdf");
  const menu = $("#replenishPdfMenu");
  const panel = $("#replenishPdfPanel");
  if (!btn || !menu || !panel) return;
  menu.addEventListener("click", (e) => e.stopPropagation());
  // Падение файла мимо дропзоны не должно открывать его новой вкладкой.
  const isFileDrag = (e) => e.dataTransfer
    && Array.prototype.indexOf.call(e.dataTransfer.types || [], "Files") >= 0;
  document.addEventListener("dragover", (e) => { if (isFileDrag(e)) e.preventDefault(); });
  document.addEventListener("drop", (e) => { if (isFileDrag(e)) e.preventDefault(); });
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = panel.classList.contains("hidden");
    const vpanel = $("#replenishViewPanel");
    if (vpanel) vpanel.classList.add("hidden");
    if (wasHidden) {
      buildReplenishPdfMenu();
      panel.classList.remove("hidden");
    } else {
      panel.classList.add("hidden");
    }
  });
  document.addEventListener("click", () => panel.classList.add("hidden"));
}

// «Доп. настройки ▾» — неактуальные/нулевые размеры и окна спроса/запаса.
// Тот же вид, что у «PDF ▾»: кнопка + панель; галки и числа действуют сразу.
function initReplenishExtraMenu() {
  const btn = $("#btnReplenishExtra");
  const menu = $("#replenishExtraMenu");
  const panel = $("#replenishExtraPanel");
  if (!btn || !menu || !panel) return;
  menu.addEventListener("click", (e) => e.stopPropagation());
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = panel.classList.contains("hidden");
    document.querySelectorAll(".view-menu-panel").forEach((p) => p.classList.add("hidden"));
    if (wasHidden) panel.classList.remove("hidden");
  });
  document.addEventListener("click", () => panel.classList.add("hidden"));
}

// «Сравнить ▾» — выбор периода сравнения для детализаций (WB, Ozon,
// Прибыльность WB, Прибыльность Ozon). Заменяет одиночную галку «Сравнить с
// пред. периодом»: режимы «предыдущий период» / «тот же период год назад» /
// «произвольный период» (две даты). Состояние помним на каждую вкладку.
// У «Детализации Продаж WB» (margin-detail) — расширенный селектор
// «Сравнения»: несколько полей × до трёх периодов (см. initMarginDetailCompare).
const CMP_PERIOD_KEY = "cmpPeriodState";
const CMP_TABS = {
  "wb-detail": { btn: "btnWbDetailCompare", panel: "wbDetailComparePanel" },
  "oz-detail": { btn: "btnOzDetailCompare", panel: "ozDetailComparePanel" },
  "margin-detail": { btn: "btnMarginDetailCompare", panel: "marginDetailComparePanel" },
  "margin-funnel": { btn: "btnMarginFunnelCompare", panel: "marginFunnelComparePanel" },
  "margin-ozon-detail": { btn: "btnMarginOzonDetailCompare", panel: "marginOzonDetailComparePanel" },
  "dashboard": { btn: "btnDashCompare", panel: "dashComparePanel" },
};
const CMP_MODE_LABELS = {
  prev: "Предыдущий период",
  last_year: "Тот же период год назад",
  custom: "Произвольный период",
};
// Поля «Детализации Продаж WB» для селектора «Сравнения».
// Должно совпадать с MARGIN_CMP_FIELDS в app/services/margin.py.
const MARGIN_CMP_FIELDS = [
  { k: "sells", label: "Продано, шт", kind: "int" },
  { k: "revenue", label: "Выручка", kind: "money" },
  { k: "income", label: "К перечислению за товар", kind: "money" },
  { k: "payout_total", label: "Итого к перечислению", kind: "money" },
  { k: "commission", label: "Комиссия", kind: "money" },
  { k: "logistics", label: "Логистика", kind: "money" },
  { k: "storage", label: "Хранение (оц)", kind: "money" },
  { k: "services", label: "Услуги", kind: "money" },
  { k: "margin_gross", label: "Маржа, до себестоимости", kind: "money" },
  { k: "margin", label: "Прибыль", kind: "money" },
  { k: "margin_per_one", label: "Прибыль на ед.", kind: "money" },
  { k: "margin_pct", label: "Прибыль, %", kind: "pct" },
  { k: "return_rate", label: "Доля возвратов, %", kind: "pct" },
];
const MARGIN_CMP_DEFAULT_FIELDS = ["margin", "margin_gross"];
const MARGIN_CMP_MODES = [
  ["prev", "Предыдущий аналогичный"],
  ["prev365", "365 дней до периода"],
  ["last_year", "Тот же период год назад"],
  ["year", "Весь год"],
  ["custom", "Произвольный период"],
];
// Поля «Воронки Продаж WB» для селектора «Сравнения».
// Должно совпадать с FUNNEL_CMP_FIELDS в app/services/funnel.py.
const FUNNEL_CMP_FIELDS = [
  { k: "views", label: "Просмотры", kind: "int" },
  { k: "adds", label: "В корзину", kind: "int" },
  { k: "orders", label: "Заказы", kind: "int" },
  { k: "buyouts", label: "Выкупы", kind: "int" },
  { k: "cancelled", label: "Отмены", kind: "int" },
  { k: "revenue", label: "Выручка", kind: "money" },
  { k: "buyout_sum", label: "Сумма выкупов", kind: "money" },
  { k: "margin", label: "Маржа", kind: "money" },
  { k: "margin_pct", label: "Маржа, %", kind: "pct" },
  { k: "avg_price", label: "Ср. цена", kind: "money" },
  { k: "cart_pct", label: "В корзину, %", kind: "pct" },
  { k: "order_pct", label: "Заказы, %", kind: "pct" },
  { k: "conv_buyout_percent", label: "Выкуп, %", kind: "pct" },
  { k: "product_rating", label: "Рейтинг товара", kind: "num" },
];
const FUNNEL_CMP_DEFAULT_FIELDS = ["views", "orders", "buyouts", "revenue", "margin", "margin_pct"];
// Вкладки с расширенным селектором: поля × до трёх периодов.
const CMP_MULTI_TABS = {
  "margin-detail": {
    fields: MARGIN_CMP_FIELDS, defaults: MARGIN_CMP_DEFAULT_FIELDS,
    periods: ["prev", "prev365"],
  },
  "margin-funnel": {
    fields: FUNNEL_CMP_FIELDS, defaults: FUNNEL_CMP_DEFAULT_FIELDS,
    periods: ["prev", "prev365"],
  },
};
function cmpMultiCfg(tab) {
  return CMP_MULTI_TABS[tab] || null;
}
// Состояние расширенного селектора: { fields: [...], periods: [{mode,year,from,to}] }.
// Старое состояние { mode, from, to } мигрирует в один период.
function cmpMultiState(tab) {
  const cfg = CMP_MULTI_TABS[tab];
  if (!cfg) return { fields: [], periods: [] };
  const raw = cmpAll()[tab] || {};
  const keys = new Set(cfg.fields.map((f) => f.k));
  const fields = (Array.isArray(raw.fields) ? raw.fields : [])
    .filter((k) => keys.has(k));
  let periods;
  if (Array.isArray(raw.periods)) {
    periods = raw.periods;
  } else if (raw.mode) {
    periods = [{ mode: raw.mode, from: raw.from || "", to: raw.to || "", year: raw.year || "" }];
  } else if ("mode" in raw || "periods" in raw) {
    // Сохранённое «не сравнивать» (mode: "") — уважаем выбор пользователя.
    periods = [];
  } else {
    // Первый заход (состояния нет) — по умолчанию для прибыльности:
    // предыдущий аналогичный период + 365 дней перед текущим окном.
    periods = (cfg.periods || []).map((m) => ({ mode: m, year: "", from: "", to: "" }));
  }
  periods = periods.slice(0, 3).map((p) => ({
    mode: MARGIN_CMP_MODES.some((m) => m[0] === p.mode) ? p.mode : "prev",
    year: p.year ? String(p.year) : "",
    from: p.from || "",
    to: p.to || "",
  }));
  return {
    fields: fields.length ? fields : cfg.defaults.slice(),
    periods: periods,
  };
}
function marginCmpState() {
  return cmpMultiState("margin-detail");
}
// Токены compare_periods для запроса (порядок = порядок колонок).
function marginCmpSpecs(st) {
  const out = [];
  for (const p of st.periods) {
    if (p.mode === "custom") {
      if (p.from && p.to && p.from <= p.to) out.push("custom:" + p.from + ":" + p.to);
    } else if (p.mode === "year") {
      if (p.year) out.push("year:" + p.year);
    } else {
      out.push(p.mode);
    }
  }
  return out;
}
function cmpPlural(n, one, few, many) {
  const n10 = n % 10;
  const n100 = n % 100;
  if (n10 === 1 && n100 !== 11) return one;
  if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return few;
  return many;
}
function cmpAll() {
  let all = {};
  try { all = JSON.parse(localStorage.getItem(CMP_PERIOD_KEY) || "{}") || {}; } catch (e) { all = {}; }
  return all;
}
// Состояние селектора вкладки: mode "" (не сравнивать) | prev | last_year | custom.
function cmpState(tab) {
  if (cmpMultiCfg(tab)) return cmpMultiState(tab);
  const s = cmpAll()[tab] || {};
  const mode = ["", "prev", "last_year", "custom"].includes(s.mode) ? s.mode : "";
  return { mode: mode, from: s.from || "", to: s.to || "" };
}
function saveCmpState(tab, st) {
  const all = cmpAll();
  all[tab] = st;
  try { localStorage.setItem(CMP_PERIOD_KEY, JSON.stringify(all)); } catch (e) { /* ignore */ }
}
// Параметры запроса сравнения для вкладки (пусто, если режим выключен).
function cmpQuery(tab) {
  const cfg = cmpMultiCfg(tab);
  if (cfg) {
    const st = cmpMultiState(tab);
    const specs = marginCmpSpecs(st);
    if (!st.fields.length || !specs.length) return {};
    const fields = cfg.fields
      .filter((f) => st.fields.includes(f.k)).map((f) => f.k);
    if (!fields.length) return {};
    return {
      compare: 1,
      compare_fields: fields.join(","),
      compare_periods: specs.join(","),
    };
  }
  const st = cmpState(tab);
  if (!st.mode) return {};
  const q = { compare: 1, compare_mode: st.mode };
  if (st.mode === "custom") {
    if (!st.from || !st.to) return {};
    q.compare_from = st.from;
    q.compare_to = st.to;
  }
  return q;
}
function cmpButtonLabel(tab) {
  const cfg = cmpMultiCfg(tab);
  if (cfg) {
    const st = cmpMultiState(tab);
    const n = marginCmpSpecs(st).length;
    const fields = cfg.fields.filter((f) => st.fields.includes(f.k)).length;
    if (!fields || !n) return "Сравнения ▾";
    return "Сравнения: " + fields + " " + cmpPlural(fields, "поле", "поля", "полей")
      + " · " + n + " " + cmpPlural(n, "период", "периода", "периодов") + " ▾";
  }
  const st = cmpState(tab);
  if (!st.mode) return "Сравнить ▾";
  if (st.mode === "custom") {
    return (st.from && st.to) ? "Сравнить: " + st.from + "…" + st.to + " ▾" : "Сравнить ▾";
  }
  return "Сравнить: " + CMP_MODE_LABELS[st.mode].toLowerCase() + " ▾";
}
function initCompareMenus() {
  Object.keys(CMP_TABS).forEach((tab) => {
    if (cmpMultiCfg(tab)) return;
    const btn = document.getElementById(CMP_TABS[tab].btn);
    const panel = document.getElementById(CMP_TABS[tab].panel);
    if (!btn || !panel) return;
    btn.textContent = cmpButtonLabel(tab);
    panel.innerHTML = "";

    const modeRow = document.createElement("label");
    modeRow.className = "chk";
    const sel = document.createElement("select");
    sel.title = "Что показывать рядом с текущим периодом: предыдущий аналогичный "
      + "период, тот же период год назад или произвольный диапазон дат";
    const modes = [["", "Не сравнивать"], ["prev", "Предыдущий период"],
                   ["last_year", "Тот же период год назад"], ["custom", "Произвольный период"]];
    const st = cmpState(tab);
    for (const [v, label] of modes) {
      const o = document.createElement("option");
      o.value = v;
      o.textContent = label;
      if (v === st.mode) o.selected = true;
      sel.appendChild(o);
    }
    modeRow.appendChild(document.createTextNode("Период сравнения: "));
    modeRow.appendChild(sel);
    panel.appendChild(modeRow);

    let fromEl = null;
    let toEl = null;
    const dateRow = document.createElement("label");
    dateRow.className = "chk";
    dateRow.appendChild(document.createTextNode("С "));
    fromEl = document.createElement("input");
    fromEl.type = "date";
    fromEl.value = st.from || "";
    dateRow.appendChild(fromEl);
    dateRow.appendChild(document.createTextNode(" по "));
    toEl = document.createElement("input");
    toEl.type = "date";
    toEl.value = st.to || "";
    dateRow.appendChild(toEl);
    panel.appendChild(dateRow);
    const dateBox = document.createElement("div");
    dateBox.className = "hint";
    dateBox.textContent = "Для произвольного периода укажите обе даты.";
    panel.appendChild(dateBox);

    const syncVisibility = () => {
      const custom = sel.value === "custom";
      dateRow.classList.toggle("off", !custom);
      fromEl.disabled = !custom;
      toEl.disabled = !custom;
    };
    syncVisibility();

    const commit = () => {
      saveCmpState(tab, { mode: sel.value, from: fromEl.value, to: toEl.value });
      btn.textContent = cmpButtonLabel(tab);
      if (currentTab === tab) loadTab(tab);
    };
    sel.addEventListener("change", () => { syncVisibility(); commit(); });
    fromEl.addEventListener("change", commit);
    toEl.addEventListener("change", commit);

    bindCompareMenu(btn, panel);
  });
  Object.keys(CMP_MULTI_TABS).forEach((tab) => initCmpPanel(tab));
}
// Открытие/закрытие панели «Сравнить ▾» / «Сравнения ▾».
function bindCompareMenu(btn, panel) {
  const menu = btn.closest(".view-menu");
  if (menu) menu.addEventListener("click", (e) => e.stopPropagation());
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = panel.classList.contains("hidden");
    document.querySelectorAll(".view-menu-panel").forEach((p) => p.classList.add("hidden"));
    if (wasHidden) panel.classList.remove("hidden");
  });
  document.addEventListener("click", () => panel.classList.add("hidden"));
}
// «Сравнения ▾»: чекбоксы полей и до трёх периодов (аналогичный прошлый,
// год назад, весь год, произвольный). Общий для вкладок из CMP_MULTI_TABS.
function initCmpPanel(tab) {
  const cfg = CMP_TABS[tab];
  const fieldDefs = (CMP_MULTI_TABS[tab] || {}).fields || [];
  if (!cfg) return;
  const btn = document.getElementById(cfg.btn);
  const panel = document.getElementById(cfg.panel);
  if (!btn || !panel) return;
  const state = cmpMultiState(tab);
  btn.textContent = cmpButtonLabel(tab);
  panel.innerHTML = "";

  let reloadTimer = null;
  const apply = () => {
    saveCmpState(tab, {
      fields: fieldDefs.filter((f) => state.fields.includes(f.k)).map((f) => f.k),
      periods: state.periods.slice(0, 3).map((p) => ({
        mode: p.mode, year: p.year, from: p.from, to: p.to,
      })),
    });
    btn.textContent = cmpButtonLabel(tab);
    if (currentTab !== tab) return;
    // Годовые окна считаются дольше — быстрые клики по чекбоксам склеиваем.
    if (reloadTimer) clearTimeout(reloadTimer);
    reloadTimer = setTimeout(() => loadTab(tab), 300);
  };

  const fieldsGrid = document.createElement("div");
  fieldsGrid.className = "cmp-fields";
  for (const f of fieldDefs) {
    const lab = document.createElement("label");
    lab.className = "chk";
    lab.title = "Сравнивать «" + f.label + "» за каждый выбранный период";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = state.fields.includes(f.k);
    cb.addEventListener("change", () => {
      if (cb.checked) {
        if (!state.fields.includes(f.k)) state.fields.push(f.k);
      } else {
        state.fields = state.fields.filter((k) => k !== f.k);
      }
      apply();
    });
    lab.appendChild(cb);
    lab.appendChild(document.createTextNode(" " + f.label));
    fieldsGrid.appendChild(lab);
  }
  panel.appendChild(fieldsGrid);

  const sep1 = document.createElement("hr");
  sep1.style.margin = "4px 0";
  panel.appendChild(sep1);

  const rows = document.createElement("div");
  rows.className = "cmp-periods";
  panel.appendChild(rows);

  const nowYear = new Date().getFullYear();
  const renderPeriods = () => {
    rows.innerHTML = "";
    state.periods.forEach((p, idx) => {
      const row = document.createElement("div");
      row.className = "cmp-period-row";

      const sel = document.createElement("select");
      sel.title = "Тип периода сравнения";
      for (const [v, label] of MARGIN_CMP_MODES) {
        const o = document.createElement("option");
        o.value = v;
        o.textContent = label;
        if (p.mode === v) o.selected = true;
        sel.appendChild(o);
      }
      sel.value = p.mode;
      row.appendChild(sel);

      const yearSel = document.createElement("select");
      for (let y = nowYear; y >= nowYear - 5; y--) {
        const o = document.createElement("option");
        o.value = String(y);
        o.textContent = String(y);
        yearSel.appendChild(o);
      }
      if (!p.year) p.year = String(nowYear - 1);
      yearSel.value = p.year;
      yearSel.title = "Календарный год целиком: 01.01–31.12";
      yearSel.addEventListener("change", () => { p.year = yearSel.value; apply(); });
      row.appendChild(yearSel);

      const dates = document.createElement("span");
      dates.className = "cmp-dates";
      const fromEl = document.createElement("input");
      fromEl.type = "date";
      fromEl.value = p.from || "";
      fromEl.title = "Начало периода сравнения";
      const toEl = document.createElement("input");
      toEl.type = "date";
      toEl.value = p.to || "";
      toEl.title = "Конец периода сравнения";
      fromEl.addEventListener("change", () => { p.from = fromEl.value; apply(); });
      toEl.addEventListener("change", () => { p.to = toEl.value; apply(); });
      dates.appendChild(fromEl);
      dates.appendChild(document.createTextNode("–"));
      dates.appendChild(toEl);

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn cmp-del";
      del.textContent = "×";
      del.title = "Убрать период";
      del.addEventListener("click", () => {
        state.periods.splice(idx, 1);
        renderPeriods();
        apply();
      });
      row.appendChild(del);
      row.appendChild(dates);

      // Селекты — те же выпадающие меню «▾», что и в остальных панелях.
      initMenuSelect(sel);
      initMenuSelect(yearSel);
      // initMenuSelect прячет сам <select> и показывает обёртку перед ним — её и гасим.
      const prev = yearSel.previousElementSibling;
      const yearCtl = prev && prev.classList.contains("view-menu") ? prev : yearSel;
      const sync = () => {
        yearCtl.classList.toggle("off", p.mode !== "year");
        dates.classList.toggle("off", p.mode !== "custom");
      };
      sel.addEventListener("change", () => { p.mode = sel.value; sync(); apply(); });
      sync();
      rows.appendChild(row);
    });
    addBtn.disabled = state.periods.length >= 3;
    resetBtn.disabled = state.periods.length === 0;
  };

  const actions = document.createElement("div");
  actions.className = "cmp-actions";
  const addBtn = document.createElement("button");
  addBtn.type = "button";
  addBtn.className = "btn cmp-add";
  addBtn.textContent = "+ Добавить период";
  addBtn.addEventListener("click", () => {
    if (state.periods.length >= 3) return;
    state.periods.push({ mode: "prev", year: "", from: "", to: "" });
    renderPeriods();
    apply();
  });
  const resetBtn = document.createElement("button");
  resetBtn.type = "button";
  resetBtn.className = "btn cmp-reset";
  resetBtn.textContent = "Не сравнивать";
  resetBtn.addEventListener("click", () => {
    state.periods = [];
    renderPeriods();
    apply();
  });
  actions.appendChild(addBtn);
  actions.appendChild(resetBtn);
  panel.appendChild(actions);

  const sep2 = document.createElement("hr");
  sep2.style.margin = "4px 0";
  panel.appendChild(sep2);

  const hint = document.createElement("div");
  hint.className = "cmp-hint";
  hint.textContent = "Год считается целиком (01.01–31.12), текущий год может быть "
    + "неполным. Значения прошлых периодов показываются второй строкой в ячейке "
    + "самого поля: зелёный ▲ — рост, красный ▼ — падение, серым — прошлые "
    + "значения (в порядке периодов ниже)."
    + (tab === "margin-funnel"
      ? " Для воронки «пред. период» берётся из блока WB, остальные периоды — "
        + "только из сохранённых срезов (иначе значения пустые)."
      : "");
  panel.appendChild(hint);
  renderPeriods();
  bindCompareMenu(btn, panel);
}

function initMarginDetailCompare() {
  initCmpPanel("margin-detail");
}

function replenishPdfUrl() {
  let f = {};
  try { f = filters(); } catch (e) { /* пустой объект */ }
  const q = replenishQs(f);
  const params = new URLSearchParams(q.charAt(0) === "?" ? q.slice(1) : q);
  params.delete("view"); // карточка всегда по артикулам, размеры подтягиваются отдельно
  const p = pdfParams();
  params.set("with_photos", p.withPhotos ? 1 : 0);
  params.set("photo_count", p.photoCount);
  params.set("vel_days", p.velDays);
  params.set("profit", p.profit ? 1 : 0);
  params.set("supplier", p.supplier ? 1 : 0);
  params.set("mobile", p.mobile ? 1 : 0);
  const cols = replenishPdfCols().join(",");
  if (cols) params.set("cols", cols);
  return "/api/export/replenish/pdf?" + params.toString();
}

async function downloadReplenishPdf() {
  const msg = statusEl();
  const say = (t) => {
    if (!msg) return;
    msg.textContent = t;
    delete msg.dataset.tip;
  };
  const p = pdfParams();
  const x = replenishExcel;
  say("Формирую PDF" + (x ? " из Excel" : "") + (p.withPhotos ? " с фото" : "") + "…");
  try {
    const url = replenishPdfUrl();
    const resp = x
      ? await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rows: x.rows, source: x.name }),
      })
      : await fetch(url);
    if (!resp.ok) throw await replenishHttpError(resp);
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition")) || "potrebnost.pdf";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    const n = resp.headers.get("X-Count");
    const hits = resp.headers.get("X-Photo-Hits");
    const cut = resp.headers.get("X-Truncated");
    const parts = ["PDF готов"];
    if (x) parts.push("из файла «" + x.name + "»");
    if (n != null) parts.push("товаров: " + fmt(n));
    if (p.withPhotos && hits != null) parts.push("с фото: " + fmt(hits));
    if (cut != null && +cut > 0) parts.push("сверху отброшено: " + fmt(cut));
    say(parts.join(" · "));
  } catch (err) {
    say("Ошибка PDF: " + err.message);
  }
}

const productsBaseHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул единого каталога. Он же служит ключом строк размеров, документов склада и продаж."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование из карточек WB и Ozon (каталог обновляется кнопкой «Обновить каталог»)."},
  { k: "brand", label: "Бренд", render: cellFmts.text , tip: "Бренд из карточки маркетплейса. Пусто, если бренд в карточке не заполнен."},
  { k: "barcode", label: "Баркод", render: cellFmts.text , tip: "В агрегированном режиме — штрихкод первого размера по алфавиту. Включите «По размерам», чтобы увидеть штрихкод каждого размера."},
  { k: "gtin", label: "GTIN", render: cellFmts.text , tip: "GTIN товара (14 цифр с ведущими нулями) из каталога. Для размера — свой GTIN, иначе общий GTIN товара. Используется в заявке «Честный знак» и при печати кодов маркировки."},
  { k: "marking_required", label: "Маркировка", render: (v) => v ? "Да" : "—" , tip: "Признак того, что товар подлежит маркировке «Честный знак» и попадает в заявку кодов."},
  { k: "sizes_count", label: "Размеров", num: true, render: cellFmts.int , tip: "Сколько размеров заведено в каталоге для артикула. 0 = размеры не выгружались, остатки по размерам не покажутся."},
  { k: "net_cost", label: "Себестоимость", num: true, render: cellFmts.money , tip: "Себестоимость единицы из каталога. Пересчитывается как средневзвешенная по приходам «Нашего склада» и используется в расчёте прибыли."},
  { k: "recommended_price", label: "Рекомендуемая цена", num: true, render: cellFmts.money , tip: "Базовая цена WB = себестоимость × f(себестоимость) × f(объём), округление вверх до «…9». Якоря настраиваются в «Установить цены»."},
  { k: "min_price", label: "Мин. цена", num: true, render: cellFmts.money , tip: "Цена безубыточности: (себестоимость + хранение + логистика + услуги) ÷ (1 − комиссия% − мин. прибыль%). Ниже не опускаемся, не ниже себестоимости."},
  { k: "markup", label: "Наценка, %", num: true, render: (v) => v == null ? "—" : fmtPct(Number(v) * 100) , tip: "Итоговый множитель наценки f(себестоимость) × f(объём), показанный в процентах (значение ×100). Рекомендуемая цена = себестоимость × этот множитель до округления."},
  { k: "replenishable", label: "Докупаемый", render: replenishableCell , tip: "Чекбокс: докупаем ли товар. Флаг влияет на решения автопилота — дефицитный докупаемый товар он не спешит удорожать. Сохраняется в каталог."},
  { k: "subject", label: "Предмет", render: (v) => (v == null || v === "") ? "—" : v , tip: "Предмет WB (категория карточки) из каталога."},
  { k: "composition", label: "Состав", render: (v) => (v == null || v === "") ? "—" : v , tip: "Состав товара из карточки маркетплейса."},
  { k: "tags", label: "Маркетплейсы", render: (v) => Array.isArray(v) ? v.join(", ") : ((v == null || v === "") ? "—" : v) , tip: "Маркетплейсы, где заведена карточка: wb, ozon."},
  { k: "volume_l", label: "Объём, л", num: true, render: (v) => v == null || v === 0 ? "—" : fmt(v) , tip: "Объём товара в литрах из ЛК WB — по нему считается стоимость хранения."},
];
const productsSizeHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул единого каталога, к которому относится размер."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер из карточки (product_sizes). Выгрузка размеров нужна, чтобы вести остатки по размеру."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование товара из карточки маркетплейса — одинаковое для всех его размеров."},
  { k: "brand", label: "Бренд", render: cellFmts.text , tip: "Бренд из карточки маркетплейса."},
  { k: "barcode", label: "Баркод", render: cellFmts.text , tip: "Штрихкод именно этого размера. По нему WB различает карточки, а сопоставление с детализацией продаж идёт по SKU."},
  { k: "gtin", label: "GTIN", render: cellFmts.text , tip: "GTIN этого размера (14 цифр). Если не задан — используется общий GTIN товара. Нужен для заявки «Честный знак» и кодов маркировки."},
  { k: "marking_required", label: "Маркировка", render: (v) => v ? "Да" : "—" , tip: "Признак маркировки «Честный знак» — общий флаг на товар, одинаков для всех размеров."},
  { k: "net_cost", label: "Себестоимость", num: true, render: cellFmts.money , tip: "Себестоимость единицы из каталога — общая для всех размеров товара. Делить на размер не нужно: расчёт на единицу."},
  { k: "recommended_price", label: "Рекомендуемая цена", num: true, render: cellFmts.money , tip: "Базовая цена = себестоимость × f(себестоимость) × f(объём) с округлением вверх до «…9». Одинакова для всех размеров товара."},
  { k: "min_price", label: "Мин. цена", num: true, render: cellFmts.money , tip: "Цена безубыточности единицы по unit-экономике товара (комиссия, логистика, хранение, услуги за 30 дней). Не ниже себестоимости."},
  { k: "markup", label: "Наценка, %", num: true, render: (v) => v == null ? "—" : fmtPct(Number(v) * 100) , tip: "Множитель наценки f(себестоимость) × f(объём) в процентах (значение ×100). Работает от себестоимости и объёма, размер на него не влияет."},
  { k: "replenishable", label: "Докупаемый", render: replenishableCell , tip: "Чекбокс «докупаемый» — общий флаг на товар, одинаков для всех размеров. Используется автопилотом скидок и в отчёте о пополнении."},
  { k: "subject", label: "Предмет", render: (v) => (v == null || v === "") ? "—" : v , tip: "Предмет WB (категория карточки) из каталога."},
  { k: "composition", label: "Состав", render: (v) => (v == null || v === "") ? "—" : v , tip: "Состав товара из карточки маркетплейса."},
  { k: "tags", label: "Маркетплейсы", render: (v) => Array.isArray(v) ? v.join(", ") : ((v == null || v === "") ? "—" : v) , tip: "Маркетплейсы, где заведена карточка: wb, ozon."},
  { k: "volume_l", label: "Объём, л", num: true, render: (v) => v == null || v === 0 ? "—" : fmt(v) , tip: "Объём товара в литрах из ЛК WB — по нему считается стоимость хранения."},
];
const productsStockHeaders = [
  { k: "start_qty", label: "Начальный", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 0) , tip: "Входящий остаток из начальных остатков (custom_stock) — то, что было до первого прихода."},
  { k: "received", label: "Приход", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 0) , tip: "Сумма количеств по всем документам типа «Приход» за всю историю, а не за период. Считается по артикулу (в режиме «По размерам» одинаково для всех размеров)."},
  { k: "shipped", label: "Отгрузка", num: true, render: (v) => v == null ? "—" : fmtFloat(v, 0) , tip: "Сумма количеств по всем документам типа «Отгрузка» за всю историю, не за период. Считается по артикулу."},
  { k: "own_stock", label: "Остаток свой", num: true, render: (v) => v == null ? "—" : (Number.isInteger(Number(v)) ? fmt(v) : fmtFloat(Number(v), 1)) , tip: "Наш склад: баланс по документам (начальный + приход − отгрузка). Заменяет вкладку «Остатки»."},
  { k: "mp_stock", label: "Остаток МП", num: true, render: cellFmts.int , tip: "Остаток на маркетплейсах по последнему срезу стоков: WB + Ozon, суммой по всем складам. В режиме «По размерам» — только WB по этому размеру."},
  { k: "stock_value", label: "Стоимость остатков", num: true, render: cellFmts.money , tip: "Остаток × средневзвешенная себестоимость, ₽ — сколько денег «заморожено» в этом товаре."},
];

function productsQs() {
  const likeEl = document.getElementById("productsLike");
  const sizesEl = document.getElementById("productsSizes");
  const stocksEl = document.getElementById("productsStocks");
  return qs({
    like: (likeEl && likeEl.value.trim()) || undefined,
    articles: artsParam(productArtsMenu),
    sizes: sizesEl && sizesEl.checked ? 1 : undefined,
    stocks: stocksEl && stocksEl.checked ? 1 : undefined,
  });
}

function productsVisibleHeaders() {
  const sizesEl = document.getElementById("productsSizes");
  const stocksEl = document.getElementById("productsStocks");
  const sizes = sizesEl ? sizesEl.checked : false;
  const stocks = stocksEl ? stocksEl.checked : false;
  let headers = sizes ? productsSizeHeaders : productsBaseHeaders;
  if (stocks) headers = headers.concat(productsStockHeaders);
  return headers;
}

function productsPriceMode() {
  const el = document.querySelector('input[name="productsPriceMode"]:checked');
  return el ? el.value : "recommended";
}

function productsPreviewHeaders() {
  const sizesEl = document.getElementById("productsSizes");
  const stocksEl = document.getElementById("productsStocks");
  const sizes = sizesEl ? sizesEl.checked : false;
  const stocks = stocksEl ? stocksEl.checked : false;
  let headers = (sizes ? productsSizeHeaders : productsBaseHeaders).map((h) => ({ ...h }));
  const recIdx = headers.findIndex((h) => h.k === "recommended_price");
  if (productsPriceMode() === "min" && recIdx >= 0) {
    headers[recIdx] = { k: "price", label: "Цена (мин.)", num: true, render: cellFmts.money };
  }
  if (stocks) headers = headers.concat(productsStockHeaders);
  return headers;
}

async function renderProducts() {
  const box = $("#productsTable");
  const msg = statusEl();
  let data;
  try {
    data = await api("/products" + productsQs());
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить каталог: ' + escapeHtml(err.message) + "</div>";
    if (msg) msg.textContent = "";
    return;
  }
  syncArtsMenu(productArtsMenu, data);
  if (msg) {
    msg.textContent = data.count
      ? "Товаров: " + fmt(data.count)
      : "Каталог пуст — загрузите товары ниже или нажмите «Обновить базу» в шапке";
  }
  pagedTable(box, colViewHeaders("products", productsVisibleHeaders()), data.rows || [], data.totals || null, "#productsTablePager", colViewPinKeys("products"));
  initReplenishToggle();
}

function replenishableCell(v) {
  return '<input type="checkbox" class="repl-toggle" ' + (v ? "checked" : "") + ">";
}

function initReplenishToggle() {
  const box = $("#productsTable");
  if (!box || box._replBound) return;
  box._replBound = true;
  box.addEventListener("change", async (e) => {
    const t = e.target;
    if (!t.classList.contains("repl-toggle")) return;
    const row = t.closest("tr");
    const cell = row ? row.cells[0] : null;
    const article = cell ? cell.textContent.trim() : "";
    if (!article) return;
    try {
      await apiPost("/products/replenishable", { article, value: t.checked });
      $("#headerMsg").textContent =
        "Докупаемый: " + article + " → " + (t.checked ? "да" : "нет");
    } catch (err) {
      t.checked = !t.checked;
      $("#headerMsg").textContent = "Ошибка: " + err.message;
    }
  });
}

function productsExportUrl() {
  const p = productsQs();
  const extra = [];
  const stocksEl = document.getElementById("productsStocks");
  if (stocksEl && stocksEl.checked) extra.push("start_qty", "received", "shipped", "own_stock", "mp_stock", "stock_value");
  const cp = colViewParam("products", extra);
  return "/api/export/products" + p + (cp ? (p ? "&" : "?") + cp : "");
}

async function downloadProductsExcel() {
  const msg = statusEl();
  if (!msg) return;
  msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch(productsExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition"));
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Excel выгружен" + (count != null ? " · строк: " + fmt(count) : "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadProductsToDisk() {
  const msg = statusEl();
  if (!msg) return;
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(productsExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const fd = new FormData();
    const name = "products_" + yandexStamp() + ".xlsx";
    fd.append("file", blob, name);
    msg.textContent = "Загружаю на Яндекс.Диск (" + name + ")…";
    const up = await fetch("/api/yandex/upload", { method: "POST", body: fd });
    const j = await up.json();
    if (!up.ok) throw new Error(j.detail || up.status);
    msg.textContent = "На Яндекс.Диске: " + (j.folder || "") + "/" + j.name;
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

let productsPriceMeta = null;

function loadProductsPriceSettings() {
  try {
    return JSON.parse(localStorage.getItem("products_price_settings") || "{}");
  } catch (e) {
    return {};
  }
}

function saveProductsPriceSettings(s) {
  localStorage.setItem("products_price_settings", JSON.stringify(s));
}

function productsAnchorVal(el) {
  const out = [];
  const txt = (el.value || "").replace(/\r/g, "").split("\n");
  for (const line of txt) {
    const m = /([\d.,]+)\s*[×xх*]\s*([\d.,]+)/.exec(line.trim());
    if (m) {
      const a = parseFloat(m[1].replace(",", "."));
      const b = parseFloat(m[2].replace(",", "."));
      if (!isNaN(a) && !isNaN(b)) out.push([a, b]);
    }
  }
  return out;
}

function collectProductsPriceSettings() {
  const s = loadProductsPriceSettings();
  const box = document.getElementById("productsPriceFields");
  if (!box) return s;
  box.querySelectorAll("textarea[data-key]").forEach((el) => {
    const anchors = productsAnchorVal(el);
    if (anchors.length >= 2) s[el.dataset.key] = anchors;
  });
  const chk = box.querySelector('input[data-key="round_nice"]');
  if (chk) s.round_nice = chk.checked;
  const num = box.querySelector('input[data-key="min_margin_pct"]');
  if (num) {
    const v = parseFloat(String(num.value).replace(",", "."));
    if (!isNaN(v) && v >= 0) s.min_margin_pct = v;
  }
  saveProductsPriceSettings(s);
  return s;
}

async function buildProductsPricePanel() {
  if (!productsPriceMeta) {
    try {
      productsPriceMeta = await api("/products/price-settings");
    } catch (err) {
      const msgEl = statusEl();
      if (msgEl) msgEl.textContent = "Ошибка загрузки настроек цены: " + err.message;
      return;
    }
  }
  const labels = productsPriceMeta.labels || {};
  const hints = productsPriceMeta.hints || {};
  const defaults = productsPriceMeta.defaults || {};
  const saved = loadProductsPriceSettings();
  const box = document.getElementById("productsPriceFields");
  box.innerHTML = "";
  for (const key of ["cost_anchors", "vol_anchors", "round_nice", "min_margin_pct"]) {
    if (!(key in defaults)) continue;
    const cur = saved[key] !== undefined ? saved[key] : defaults[key];
    const field = document.createElement("div");
    field.className = "p-st";
    const head = document.createElement("span");
    head.className = "p-st-head";
    head.appendChild(document.createTextNode(labels[key] || key));
    const hint = hints[key];
    if (hint) {
      const tip = document.createElement("span");
      tip.className = "tip";
      tip.tabIndex = 0;
      tip.setAttribute("role", "tooltip");
      tip.appendChild(document.createTextNode("?"));
      const tipText = document.createElement("span");
      tipText.className = "tip-text";
      tipText.textContent = hint;
      tip.appendChild(tipText);
      head.appendChild(tip);
    }
    field.appendChild(head);
    if (key === "round_nice") {
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.dataset.key = key;
      chk.checked = !!cur;
      field.appendChild(chk);
    } else if (key === "min_margin_pct") {
      const inp = document.createElement("input");
      inp.type = "number";
      inp.dataset.key = key;
      inp.min = "0";
      inp.step = "0.1";
      inp.value = Number(cur);
      field.appendChild(inp);
    } else {
      const ta = document.createElement("textarea");
      ta.dataset.key = key;
      ta.rows = 3;
      ta.value = (cur || []).map((a) => String(Number(a[0])) + " \u00D7" + String(Number(a[1]))).join("\n");
      field.appendChild(ta);
    }
    box.appendChild(field);
  }
}

async function previewProductsPrices() {
  const msgEl = statusEl();
  if (!msgEl) return;
  const likeEl = document.getElementById("productsLike");
  const sizesEl = document.getElementById("productsSizes");
  const stocksEl = document.getElementById("productsStocks");
  const q = likeEl ? likeEl.value.trim() : "";
  msgEl.textContent = "Пересчитываю цены…";
  try {
    const settings = collectProductsPriceSettings();
    const data = await apiPost("/products/preview", {
      like: q || undefined,
      sizes: sizesEl && sizesEl.checked ? 1 : 0,
      stocks: stocksEl && stocksEl.checked ? 1 : 0,
      mode: productsPriceMode(),
      price_settings: settings,
    });
    const rows = data.rows || [];
    const msg = statusEl();
    if (msg) {
      msg.textContent = "Предпросмотр цены (без записи): " + fmt(rows.length) +
        " — нажмите «Обновить базу» в шапке, чтобы применить на карточках";
    }
    pagedTable(
      $("#productsTable"),
      colViewHeaders("products", productsPreviewHeaders()),
      rows,
      null,
      "#productsTablePager",
      colViewPinKeys("products")
    );
    msgEl.textContent = productsPriceMode() === "min"
      ? "Готово — минимальные цены (break-even) по вашим коэффициентам"
      : "Готово — пересчитано по вашим коэффициентам";
  } catch (err) {
    msgEl.textContent = "Ошибка: " + err.message;
  }
}

async function sendProductsPrices() {
  const msgEl = statusEl();
  if (!msgEl) return;
  const likeEl = document.getElementById("productsLike");
  const sizesEl = document.getElementById("productsSizes");
  const stocksEl = document.getElementById("productsStocks");
  const q = likeEl ? likeEl.value.trim() : "";
  msgEl.textContent = "Отправляю цены в WB API…";
  try {
    const settings = collectProductsPriceSettings();
    const data = await apiPost("/products/prices/apply", {
      like: q || undefined,
      sizes: sizesEl && sizesEl.checked ? 1 : 0,
      stocks: stocksEl && stocksEl.checked ? 1 : 0,
      mode: productsPriceMode(),
      price_settings: settings,
    });
    if (data && data.ok === false) {
      msgEl.textContent = "Ошибка: " + (data.error || "неизвестная");
      return;
    }
    let msg = "Отправлено на WB: " + (data.pushed ?? 0);
    if (data.skipped) msg += "; пропущено без nm_id: " + data.skipped;
    if (data.note) msg += ": " + data.note;
    msgEl.textContent = msg;
  } catch (err) {
    msgEl.textContent = "Ошибка: " + err.message;
  }
}

async function uploadFile(url, input, msgSel, tab) {
  const file = input.files && input.files[0];
  if (!file) {
    const msgEl = document.querySelector(msgSel);
    if (msgEl) msgEl.textContent = "Сначала выберите файл — перетащите его в зону или нажмите на неё";
    return;
  }
  const fd = new FormData();
  fd.append("file", file);
  try {
    const msgEl = document.querySelector(msgSel);
    const prog = startProgress(msgEl, "Импортирую " + (file.name || "файл"));
    let resp;
    try {
      resp = await fetch("/api" + url, {
        method: "POST",
        body: fd,
        headers: { "X-Progress-Id": prog.op },
      });
    } finally {
      prog.stop();
    }
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || resp.status);
    let msg = "Импортировано строк: " + data.imported;
    if (data.total != null && Number(data.total) !== Number(data.imported)) {
      msg += " из " + data.total;
    }
    if (data.with_cost_total != null) {
      msg += "; с себестоимостью в базе: " + data.with_cost_total;
    }
    document.querySelector(msgSel).textContent = msg + " (" + file.name + ")";
    input.value = "";
    // Сброс input не шлёт change: подпись дропзоны осталась бы с именем
    // загруженного файла. Шлём change сами — обработчик вернёт подсказку.
    input.dispatchEvent(new Event("change", { bubbles: true }));
    await loadTab(tab);
  } catch (err) {
    document.querySelector(msgSel).textContent = "Ошибка: " + err.message;
  }
}

// Диапазон «последние N дней»: с сегодня − (N − 1) по сегодня. Общий для
// пресетов шапки/Обзора и периода массовых действий — чтобы «месяц» везде
// означал одно и то же окно.
function presetRange(days) {
  const n = Math.max(1, parseInt(days, 10) || 0);
  const to = new Date();
  const from = new Date();
  from.setDate(to.getDate() - (n - 1));
  return { date_from: from.toISOString().slice(0, 10),
           date_to: to.toISOString().slice(0, 10) };
}

// Шапка по умолчанию — последние 30 дней; пресет показывает это явно.
function initDates() {
  const r = presetRange(30);
  $("#fFrom").value = r.date_from;
  $("#fTo").value = r.date_to;
  const preset = $("#fPreset");
  if (preset) preset.value = "30";
}

// Быстрый выбор периода для пары дат «С … по …»: предустановки «последние
// 2 недели / месяц / квартал / год». Пресет подставляет даты (сегодня − N дней …
// сегодня) и вызывает onApply; ручная правка дат сбрасывает пресет на «— свой —».
function initDatePreset(presetId, fromId, toId, onApply) {
  const preset = document.getElementById(presetId);
  const fromEl = document.getElementById(fromId);
  const toEl = document.getElementById(toId);
  if (!preset || !fromEl || !toEl) return;
  const resetInputs = () => {
    if (preset.value) preset.value = "";
    try { localStorage.removeItem("daterange-preset:" + presetId); } catch (e) { /* ignore */ }
  };
  preset.addEventListener("change", () => {
    const days = parseInt(preset.value, 10);
    if (!days) return;
    const r = presetRange(days);
    fromEl.value = r.date_from;
    toEl.value = r.date_to;
    try { localStorage.setItem("daterange-preset:" + presetId, preset.value); } catch (e) { /* ignore */ }
    if (onApply) onApply();
  });
  [fromEl, toEl].forEach((el) => el.addEventListener("change", resetInputs));
}

function filenameFromDisposition(d) {
  const m = /filename\*?=(?:UTF-8''|")?([^";]+)/.exec(d || "");
  return m ? decodeURIComponent(m[1]) : "wb_download.xlsx";
}

async function downloadResponse(resp, fallbackName) {
  const blob = await resp.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filenameFromDisposition(resp.headers.get("Content-Disposition")) || fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

async function apiDownload(api, kind, msgSel, jsonMode) {
  const pane = document.querySelector(".pane.active");
  const days = pane.querySelector("input[data-days]");
  const month = pane.querySelector("input[data-month]");
  const year = pane.querySelector("input[data-year]");
  const writeDb = pane.querySelector(".write-db");
  const bySize = pane.querySelector(".by-size");
  const params = {};
  const pd = paneDates();
  if (pd.date_from) params.date_from = pd.date_from;
  if (pd.date_to) params.date_to = pd.date_to;
  if (days) params.days = days.value;
  if (month) params.month = month.value;
  if (year) params.year = year.value;
  if (writeDb) params.write_db = writeDb.checked ? 1 : 0;
  if (bySize) params.by_size = bySize.checked ? 1 : 0;
  const overwriteEl = pane.querySelector("#productsOverwrite");
  if (overwriteEl) params.overwrite = overwriteEl.checked ? 1 : 0;
  if (jsonMode) params.excel = 0;
  const msg = document.querySelector(msgSel);
  const prog = startProgress(msg, "Обновляю");
  let resp;
  try {
    resp = await fetch("/api/" + api + "/" + kind + qs(params), {
      method: "POST",
      headers: { "X-Progress-Id": prog.op },
    });
  } finally {
    prog.stop();
  }
  try {
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    if (jsonMode) {
      const j = await resp.json();
      let m;
      if (j.count != null) {
        m = "База обновлена: строк " + fmt(j.count);
        if (j.window) m += " · период: " + j.window;
      } else if (j.report) {
        m = "Каталог обновлён: карточек " + fmt(j.rows || 0) +
          ", создано товаров " + fmt(j.report.created_products || 0) +
          ", обновлено " + fmt(j.report.updated_products || 0);
        if (j.report.sizes_added) m += ", размеров добавлено " + fmt(j.report.sizes_added);
      } else {
        m = "Обновлено";
      }
      if (writeDb && !writeDb.checked) m += " (без записи в базу)";
      msg.textContent = m;
      pullsCache = null;
      updateLastPull(currentTab);
      if (currentTab === "products" || currentTab.startsWith("wb-") || currentTab.startsWith("oz-")) loadTab(currentTab);
      return;
    }
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition"));
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Готово, строк: " + count + (writeDb && !writeDb.checked ? " (без записи в базу)" : "");
    pullsCache = null;
    updateLastPull(currentTab);
    if (currentTab.startsWith("wb-") || currentTab.startsWith("oz-")) loadTab(currentTab);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function apiUploadDisk(api, kind, msgSel) {
  const pane = document.querySelector(".pane.active");
  const days = pane.querySelector("input[data-days]");
  const month = pane.querySelector("input[data-month]");
  const year = pane.querySelector("input[data-year]");
  const writeDb = pane.querySelector(".write-db");
  const bySize = pane.querySelector(".by-size");
  const params = {};
  const pd = paneDates();
  if (pd.date_from) params.date_from = pd.date_from;
  if (pd.date_to) params.date_to = pd.date_to;
  if (days) params.days = days.value;
  if (month) params.month = month.value;
  if (year) params.year = year.value;
  if (writeDb) params.write_db = writeDb.checked ? 1 : 0;
  if (bySize) params.by_size = bySize.checked ? 1 : 0;
  const msg = document.querySelector(msgSel);
  const prog = startProgress(msg, "Формирую файл");
  let resp;
  try {
    resp = await fetch("/api/" + api + "/" + kind + qs(params), {
      method: "POST",
      headers: { "X-Progress-Id": prog.op },
    });
  } finally {
    prog.stop();
  }
  try {
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const name = filenameFromDisposition(resp.headers.get("Content-Disposition"));
    const fd = new FormData();
    fd.append("file", blob, name);
    msg.textContent = "Загружаю на Яндекс.Диск (" + name + ")…";
    const up = await fetch("/api/yandex/upload", { method: "POST", body: fd });
    const j = await up.json();
    if (!up.ok) throw new Error(j.detail || up.status);
    msg.textContent = "На Яндекс.Диске: " + (j.folder || "") + "/" + j.name;
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function wireWhDisk(btnSel, params, msgSel, tab, fromDisk) {
  const btn = $(btnSel);
  if (!btn) return;
  const msg = $(msgSel);
  btn.addEventListener("click", async () => {
    msg.textContent = fromDisk ? "Синхронизирую с Диска…" : "Формирую и загружаю на Диск…";
    try {
      if (fromDisk) {
        const r = await apiPost("/warehouse/fromdisk" + qs(params), {});
        const res = r.results || [];
        const ok = res.filter((x) => !x.error).length;
        const imports = res.map((x) => {
          const n = (x.docs_created || 0) + (x.docs_updated || 0);
          return x.file + (n ? " (" + n + " док.)" : "");
        }).join(", ");
        msg.textContent = "Импортировано с Диска: " + fmt(ok) + " из " + fmt(res.length) + (imports ? " — " + imports : "");
        await loadTab(tab);
      } else {
        const r = await apiPost("/warehouse/todisk" + qs(params), {});
        msg.textContent = "На Диске: " + (r.path || "ok");
      }
    } catch (err) {
      msg.textContent = "Ошибка: " + err.message;
    }
  });
}

function humanSize(n) {
  const v = Number(n) || 0;
  if (v < 1024) return v + " Б";
  if (v < 1024 * 1024) return (v / 1024).toFixed(1) + " КБ";
  return (v / (1024 * 1024)).toFixed(2) + " МБ";
}

async function renderYandexFiles() {
  const box = document.getElementById("yandexTable");
  const msg = statusEl();
  if (msg) msg.textContent = "Загружаю список…";
  let data;
  try {
    data = await api("/yandex/list");
  } catch (err) {
    box.innerHTML = '<div class="empty">Ошибка: ' + escapeHtml(err.message) + "</div>";
    if (msg) msg.textContent = "";
    return;
  }
  const files = (data.files || []).slice().sort((a, b) => String(b.modified).localeCompare(String(a.modified)));
  const where = data.folder || "папке отчётов";
  if (msg) msg.textContent = "Файлов в " + where + ": " + fmt(files.length);
  if (!files.length) {
    box.innerHTML = '<div class="empty">В папке ' + escapeHtml(where) +
      ' пока нет файлов. Воспользуйтесь кнопкой «Загрузить на диск» в панелях отчётов.</div>';
    return;
  }
  let html = '<table><thead><tr><th>Файл</th><th>Изменён</th><th>Размер</th><th></th><th></th></tr></thead><tbody>';
  for (const f of files) {
    html += "<tr><td>" + escapeHtml(f.name) + "</td><td>"
      + (f.modified ? new Date(f.modified).toLocaleString("ru-RU") : "—")
      + "</td><td>" + humanSize(f.size)
      + '</td><td><a class="btn small" href="/api/yandex/download' + qs({ path: f.path }) + '">Скачать</a></td>'
      + '<td><button class="btn small danger" data-yandex-del="' + escapeHtml(f.path) + '">Удалить</button></td></tr>';
  }
  html += "</tbody></table>";
  box.innerHTML = html;
}

function initYandexTab() {
  const del = document.getElementById("yandexTable");
  if (del) {
    del.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-yandex-del]");
      if (!btn) return;
      if (!confirm("Удалить файл с Яндекс.Диска?")) return;
      const path = btn.dataset.yandexDel;
      const msg = statusEl();
      msg.textContent = "Удаляю…";
      try {
        const resp = await fetch("/api/yandex/delete" + qs({ path }), { method: "DELETE" });
        const j = await resp.json();
        if (!resp.ok) throw new Error(j.detail || resp.status);
        msg.textContent = "Удалено: " + path.split("/").pop();
        await renderYandexFiles();
      } catch (err) {
        msg.textContent = "Ошибка: " + err.message;
      }
    });
  }
  const ref = document.getElementById("yandexRefresh");
  if (ref) ref.addEventListener("click", () => renderYandexFiles());
}

// ------------------------------------------------------------- Автоматизация

async function renderAutomationFoldering() {
  const box = document.getElementById("autoFoldPreviewBox");
  if (box) box.innerHTML = "";
}

async function renderAutomationNames() {
  const box = document.getElementById("autoNamesBox");
  if (box) box.innerHTML = "";
  const rbox = document.getElementById("autoRenameBox");
  if (rbox) rbox.innerHTML = "";
  const rrep = document.getElementById("autoRenameReport");
  if (rrep) rrep.innerHTML = "";
  _renameSetButtons(false, false);
  const folder = document.getElementById("autoNamesFolder");
  if (folder && !folder.value) folder.value = localStorage.getItem("renamePhotosFolder") || "";
}

async function renderAutomationCrop() { /* форма статична */ }

async function renderAutomationBarcodes() {
  const box = document.getElementById("autoBarPreviewBox");
  if (box) box.innerHTML = "";
}

function _autoBarFormData() {
  const fd = new FormData();
  fd.append("codes", (document.getElementById("autoBarCodes") || {}).value || "");
  fd.append("kind", (document.getElementById("autoBarType") || {}).value || "code128");
  fd.append("note", (document.getElementById("autoBarNote") || {}).value || "");
  const fileEl = document.getElementById("autoBarFile");
  if (fileEl && fileEl.files[0]) fd.append("file", fileEl.files[0]);
  return fd;
}

function _autoBarRenderPreview(j) {
  const box = document.getElementById("autoBarPreviewBox");
  if (!box) return;
  let html = "";
  for (const it of j.items || []) {
    if (it.ok && it.data_url) {
      html += '<div class="auto-bar-item" title="' + escapeHtml(it.code) + '">'
        + '<img src="' + it.data_url + '" alt="" loading="lazy">'
        + '<div class="auto-bar-code">' + escapeHtml(it.code) + "</div></div>";
    } else if (it.ok) {
      html += '<div class="auto-bar-item auto-bar-ok" title="Проверен, без превью">'
        + escapeHtml(it.code) + "</div>";
    } else {
      html += '<div class="auto-bar-item auto-bar-err" title="' + escapeHtml(it.error || "Ошибка") + '">'
        + escapeHtml(it.code || "∅")
        + '<div class="auto-bar-err-msg">' + escapeHtml(it.error || "Ошибка") + "</div></div>";
    }
  }
  box.innerHTML = html || '<div class="empty">Нет кодов</div>';
}

async function onAutoBarPreview() {
  const msg = statusEl();
  if (msg) { msg.textContent = "Генерирую штрихкоды…"; msg.classList.remove("error"); }
  try {
    const j = await _autoPostJson("/api/automation/barcodes/preview", _autoBarFormData());
    _autoBarRenderPreview(j);
    if (msg) {
      msg.textContent = "Готово: " + fmt(j.ok_count) + " из " + fmt(j.count)
        + (j.truncated ? " (превью показано частично)" : "");
    }
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
  }
}

async function onAutoBarBuild() {
  const msg = statusEl();
  if (msg) { msg.textContent = "Собираю архив…"; msg.classList.remove("error"); }
  try {
    const kind = (document.getElementById("autoBarType") || {}).value || "code128";
    await _autoPostDownload("/api/automation/barcodes/build", _autoBarFormData(), "barcodes_" + kind + ".zip");
    if (msg) msg.textContent = "Архив скачан";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
  }
}

async function onAutoBarFromCatalog() {
  const msg = statusEl();
  if (msg) { msg.textContent = "Читаю каталог…"; msg.classList.remove("error"); }
  try {
    const arts = (document.getElementById("autoBarCatalogArticles") || {}).value || "";
    const resp = await fetch("/api/automation/barcodes/catalog" + qs({ articles: arts }), { signal: apiSignal() });
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(j.detail || String(resp.status));
    const codes = (j.items || []).map((r) => r.barcode).filter(Boolean);
    const ta = document.getElementById("autoBarCodes");
    if (ta) ta.value = codes.join("\n");
    if (msg) {
      msg.textContent = "Кодов из каталога: " + fmt(codes.length)
        + (j.truncated ? " (список обрезан)" : "");
    }
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
  }
}

// ------------------------------------- перенос спецификации WB → Ozon (T-106)
const SPEC_TR_FOLDER_KEY = "agent-spec-tr-folder";
const SPEC_TR_PREVIEW_COLS = [
  "Артикул", "Объединить на одной карточке", "Цвет товара", "Российский размер",
  "Размер производителя", "Бренд в одежде и обуви", "Предельная цена, руб.",
  "НДС, %", "Вес в упаковке, г", "Штрихкод (Серийный номер / EAN)", "Тип",
  "Пол", "ТН ВЭД коды ЕАЭС",
];

function _specTrMsg(text, error) {
  const el = statusEl();
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("error", !!error);
}

function _specTrPayload() {
  const folder = (document.getElementById("specTrFolder") || {}).value || "";
  const profile = (document.getElementById("specTrProfile") || {}).value || "dzhinsy";
  const includeInvalid = document.getElementById("specTrIncludeInvalid");
  return {
    folder: folder.trim(),
    profile,
    include_invalid: !!(includeInvalid && includeInvalid.checked),
  };
}

async function _specTrPost(path, payload, signal) {
  const resp = await fetch("/api/spec-transfer/" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: signal || apiSignalLong(),
  });
  const j = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(j.detail || String(resp.status));
  return j;
}

function _specTrRemember(folder) {
  try { localStorage.setItem(SPEC_TR_FOLDER_KEY, folder || ""); } catch (e) { /* ignore */ }
}

function _specTrDownloadHref(kind) {
  const p = _specTrPayload();
  return "/api/spec-transfer/download" + qs({ folder: p.folder, profile: p.profile, kind });
}

function _specTrUpdateDownloads() {
  const filled = document.getElementById("specTrDownloadFilled");
  const report = document.getElementById("specTrDownloadReport");
  if (filled) { filled.href = _specTrDownloadHref("filled"); filled.classList.remove("hidden"); }
  if (report) { report.href = _specTrDownloadHref("report"); report.classList.remove("hidden"); }
}

function _specTrRenderInfo(j) {
  const box = document.getElementById("specTrInfo");
  if (!box) return;
  const t = j.template || {};
  const s = j.source || {};
  const statusText = t.status === "ok" ? "шаблон тот же"
    : t.status === "updated" ? "шаблон обновился, структура совместима"
    : "шаблон изменился, перенос невозможен";
  let html = "<p><b>Шаблон:</b> " + escapeHtml(t.name || "—")
    + " · категория «" + escapeHtml(t.category || "—") + "» · "
    + escapeHtml(statusText) + "</p>";
  html += "<p><b>Спецификация WB:</b> " + escapeHtml(s.name || "—")
    + " · строк: " + fmt(s.rows || 0) + "</p>";
  if ((j.notes || []).length) {
    html += '<p class="hint">' + j.notes.map((n) => escapeHtml(n)).join("<br>") + "</p>";
  }
  if (j.ready === false) {
    html += '<p class="hint"><b>Заполнение недоступно:</b> нужен шаблон Ozon той же категории.</p>';
  }
  box.innerHTML = html;
  box.classList.remove("hidden");
}

function _specTrRenderSummary(j) {
  const s = j.summary || {};
  _specTrMsg("Карточек: " + fmt(s.cards || 0)
    + " · вариантов: " + fmt(s.variants || 0)
    + " · записано: " + fmt(s.written || 0)
    + " · пропущено: " + fmt(s.skipped || 0)
    + " · ошибок: " + fmt(s.errors || 0)
    + " · предупреждений: " + fmt(s.warnings || 0)
    + (s.photo_missing_count ? " · без фото: " + fmt(s.photo_missing_count) : ""));
}

function _specTrRenderPreview(j) {
  const box = document.getElementById("specTrPreviewBox");
  if (!box) return;
  const rows = j.sample || [];
  if (!rows.length) {
    box.innerHTML = '<div class="empty">Нет строк для предпросмотра.</div>';
    return;
  }
  let html = "<table><thead><tr><th>Строка WB</th>";
  for (const col of SPEC_TR_PREVIEW_COLS) html += "<th>" + escapeHtml(col) + "</th>";
  html += "</tr></thead><tbody>";
  for (const row of rows) {
    html += "<tr" + (row.ok ? "" : ' class="row-error"') + "><td>" + fmt(row.source_row) + "</td>";
    for (const col of SPEC_TR_PREVIEW_COLS) {
      const value = (row.values || {})[col];
      html += "<td>" + (value === undefined || value === null || value === ""
        ? "—" : escapeHtml(String(value))) + "</td>";
    }
    html += "</tr>";
  }
  html += "</tbody></table>";
  if ((j.summary || {}).written > rows.length) {
    html += '<p class="hint">Показаны первые ' + fmt(rows.length) + " строк из "
      + fmt(j.summary.written) + " — полный список будет в файле.</p>";
  }
  box.innerHTML = html;
}

function _specTrRenderReport(j) {
  const pre = document.getElementById("specTrReport");
  if (!pre) return;
  pre.textContent = j.report || "";
  pre.classList.toggle("hidden", !j.report);
}

async function _specTrLoadFolders() {
  const box = document.getElementById("specTrFolders");
  if (!box) return;
  const folder = (document.getElementById("specTrFolder") || {}).value || "";
  try {
    const resp = await fetch("/api/spec-transfer/folders" + qs({ path: folder.trim() }), { signal: apiSignal() });
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(j.detail || String(resp.status));
    const folders = j.folders || [];
    const files = j.files || [];
    let html = '<p class="hint">Папка: ' + escapeHtml(j.folder || "") + "</p>";
    if ((j.rel || "").trim()) {
      html += '<button class="btn small" data-spec-folder="' + escapeHtml(j.parent || "") + '">&larr; Наверх</button> ';
    }
    for (const f of folders) {
      html += '<button class="btn small" data-spec-folder="' + escapeHtml(f.rel || "") + '">'
        + escapeHtml(f.name) + "</button> ";
    }
    if (files.length) {
      html += '<p class="hint">xlsx в папке: '
        + files.map((f) => escapeHtml(f.name)).join(", ") + "</p>";
    } else if (!folders.length) {
      html += '<p class="hint">Подпапок нет.</p>';
    }
    box.innerHTML = html;
    box.classList.remove("hidden");
    box.querySelectorAll("[data-spec-folder]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const input = document.getElementById("specTrFolder");
        if (input) input.value = btn.getAttribute("data-spec-folder") || "";
        await _specTrLoadFolders();
        await onSpecTrScan();
      });
    });
  } catch (err) {
    box.innerHTML = '<p class="hint">' + escapeHtml(err.message) + "</p>";
    box.classList.remove("hidden");
  }
}

async function renderAutomationSpecTransfer() {
  const input = document.getElementById("specTrFolder");
  if (input && !input.value) {
    try { input.value = localStorage.getItem(SPEC_TR_FOLDER_KEY) || ""; } catch (e) { /* ignore */ }
  }
  const select = document.getElementById("specTrProfile");
  if (select && !select.options.length) {
    try {
      const resp = await fetch("/api/spec-transfer/profiles", { signal: apiSignal() });
      const j = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(j.detail || String(resp.status));
      for (const p of j.profiles || []) {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.title || p.id;
        select.appendChild(opt);
      }
    } catch (err) {
      _specTrMsg("Не удалось загрузить профили: " + err.message, true);
    }
  }
  await _specTrLoadFolders();
}

async function onSpecTrScan() {
  const p = _specTrPayload();
  _specTrMsg("Читаю шаблон и спецификацию…");
  try {
    const j = await _specTrPost("scan", p);
    _specTrRemember(p.folder);
    _specTrRenderInfo(j);
    if (j.ready) {
      _specTrMsg("Готово к переносу. Проверьте предпросмотр или заполните шаблон.");
      _specTrUpdateDownloads();
    } else {
      _specTrMsg("Шаблон не подходит — перенос невозможен.", true);
    }
    return j;
  } catch (err) {
    _specTrMsg("Ошибка: " + err.message, true);
    return null;
  }
}

async function onSpecTrPreview() {
  const p = _specTrPayload();
  _specTrMsg("Собираю строки без записи…");
  try {
    const j = await _specTrPost("preview", p);
    _specTrRemember(p.folder);
    _specTrRenderInfo(j);
    _specTrRenderSummary(j);
    _specTrRenderPreview(j);
    _specTrRenderReport(j);
    _specTrUpdateDownloads();
  } catch (err) {
    _specTrMsg("Ошибка: " + err.message, true);
  }
}

async function onSpecTrBuild() {
  const p = _specTrPayload();
  _specTrMsg("Заполняю шаблон…");
  try {
    const j = await _specTrPost("build", p);
    _specTrRemember(p.folder);
    _specTrRenderInfo(j);
    _specTrRenderSummary(j);
    _specTrRenderReport(j);
    _specTrUpdateDownloads();
    const out = j.outputs || {};
    _specTrMsg("Готово. Файлы сохранены рядом с шаблоном: "
      + (out.filled || "") + " и " + (out.report || ""));
  } catch (err) {
    _specTrMsg("Ошибка: " + err.message, true);
  }
}


function _autoFoldFormData() {
  const fd = new FormData();
  fd.append("articles", (document.getElementById("autoFoldArticles") || {}).value || "");
  const fileEl = document.getElementById("autoFoldFile");
  if (fileEl && fileEl.files[0]) fd.append("file", fileEl.files[0]);
  fd.append("marketplace", (document.getElementById("autoFoldMarket") || {}).value || "WB");
  fd.append("is_replace", document.getElementById("autoFoldAll").checked ? "ALL" : "ONLY_NEW");
  fd.append("order", (document.getElementById("autoFoldOrder") || {}).value || "ASCENDING");
  fd.append("leading_nulls", document.getElementById("autoFoldNulls").checked ? "true" : "false");
  const pairs = _foldNumPairs();
  if (pairs.length) fd.append("photo_pairs", JSON.stringify(pairs));
  return fd;
}

// --------------------------------------------------- фолдеринг: замены номеров
// Пара N ↔ M меняет местами содержимое позиций N и M (номера — позиции в
// архиве после сортировки). Настройки живут в одном ключе localStorage:
// { mode: "none" | "swap1" | "custom", swapN: "3", pairs: [[1,2], …] }.
const FOLD_NUM_KEY = "agent-fold-num";
const FOLD_PAIRS_MAX = 20;

function _foldNumState() {
  let j = {};
  try { j = JSON.parse(localStorage.getItem(FOLD_NUM_KEY) || "{}") || {}; } catch (e) { j = {}; }
  return {
    mode: j.mode === "swap1" || j.mode === "custom" ? j.mode : "none",
    swapN: String(j.swapN || 2),
    pairs: Array.isArray(j.pairs) ? j.pairs : [],
  };
}

function _foldMode() {
  const el = document.getElementById("autoFoldNumMode");
  return (el && el.value) || "none";
}

function _foldPairRows() {
  return Array.from(document.querySelectorAll("#autoFoldPairs .fold-pair"));
}

function _foldPairsRaw() {
  return _foldPairRows().map((row) => {
    const ins = row.querySelectorAll("input");
    return [ins[0] ? ins[0].value.trim() : "", ins[1] ? ins[1].value.trim() : ""];
  });
}

function _foldNumPairs() {
  const mode = _foldMode();
  if (mode === "swap1") {
    const n = parseInt((document.getElementById("autoFoldSwapN") || {}).value, 10);
    return n >= 2 ? [[1, n]] : [];
  }
  if (mode !== "custom") return [];
  const out = [];
  for (const [a, b] of _foldPairsRaw()) {
    const n = parseInt(a, 10);
    const m = parseInt(b, 10);
    if (!(n >= 1 && m >= 1) || n === m) continue;
    if (out.some((p) => (p[0] === n && p[1] === m) || (p[0] === m && p[1] === n))) continue;
    out.push([n, m]);
    if (out.length >= FOLD_PAIRS_MAX) break;
  }
  return out;
}

function _foldAddPairRow(a, b) {
  const box = document.getElementById("autoFoldPairs");
  if (!box || _foldPairRows().length >= FOLD_PAIRS_MAX) return;
  const row = document.createElement("div");
  row.className = "fold-pair";
  row.innerHTML = '<input type="number" min="1" step="1" value="' + escapeHtml(a == null ? "" : String(a))
    + '" placeholder="N" title="Позиция, которую меняем">'
    + '<span class="fold-pair-sep">\u2194</span>'
    + '<input type="number" min="1" step="1" value="' + escapeHtml(b == null ? "" : String(b))
    + '" placeholder="M" title="Позиция, на которую меняем">'
    + '<button type="button" class="btn fold-pair-del" title="Убрать замену">\u00d7</button>';
  box.appendChild(row);
}

function _foldSyncPairsUi() {
  const rows = _foldPairRows();
  rows.forEach((row) => {
    const del = row.querySelector(".fold-pair-del");
    if (del) del.disabled = rows.length <= 1;
  });
  const add = document.getElementById("autoFoldPairAdd");
  if (add) add.disabled = rows.length >= FOLD_PAIRS_MAX;
}

function _foldSaveNumState() {
  const st = {
    mode: _foldMode(),
    swapN: String((document.getElementById("autoFoldSwapN") || {}).value || "2"),
    pairs: _foldPairsRaw(),
  };
  try { localStorage.setItem(FOLD_NUM_KEY, JSON.stringify(st)); } catch (e) { /* нет места — не критично */ }
}

function _foldApplyMode() {
  const mode = _foldMode();
  const swap = document.getElementById("autoFoldSwapN");
  if (swap) swap.classList.toggle("hidden", mode !== "swap1");
  const box = document.getElementById("autoFoldPairsBox");
  if (box) box.classList.toggle("hidden", mode !== "custom");
  _foldSyncPairsUi();
  _foldSaveNumState();
}

function initAutoFoldNum() {
  const mode = document.getElementById("autoFoldNumMode");
  const st = _foldNumState();
  if (mode) {
    mode.value = st.mode;
    if (mode._menuSync) mode._menuSync();
    mode.addEventListener("change", _foldApplyMode);
  }
  const swap = document.getElementById("autoFoldSwapN");
  if (swap) {
    swap.value = st.swapN;
    swap.addEventListener("input", _foldSaveNumState);
  }
  const box = document.getElementById("autoFoldPairs");
  if (box) box.innerHTML = "";
  const saved = (st.pairs || []).slice(0, FOLD_PAIRS_MAX);
  if (!saved.length) _foldAddPairRow("1", "2");
  else saved.forEach((p) => _foldAddPairRow(Array.isArray(p) ? p[0] : "", Array.isArray(p) ? p[1] : ""));
  if (box) {
    box.addEventListener("input", _foldSaveNumState);
    box.addEventListener("click", (ev) => {
      const del = ev.target.closest(".fold-pair-del");
      if (!del || _foldPairRows().length <= 1) return;
      del.closest(".fold-pair").remove();
      _foldSyncPairsUi();
      _foldSaveNumState();
    });
  }
  const add = document.getElementById("autoFoldPairAdd");
  if (add) {
    add.addEventListener("click", () => {
      const rows = _foldPairsRaw();
      const last = rows.length ? rows[rows.length - 1] : ["1", "2"];
      const a = parseInt(last[0], 10) || 1;
      const b = parseInt(last[1], 10) || 2;
      _foldAddPairRow(String(a + 2), String(b + 2));
      _foldSyncPairsUi();
      _foldSaveNumState();
    });
  }
  _foldApplyMode();
}

function _autoNamesFormData() {
  const fd = new FormData();
  fd.append("articles", (document.getElementById("autoNamesArticles") || {}).value || "");
  const fileEl = document.getElementById("autoNamesFile");
  if (fileEl && fileEl.files[0]) fd.append("file", fileEl.files[0]);
  fd.append("multiply", (document.getElementById("autoNamesMultiply") || {}).value || "1");
  fd.append("start_from", (document.getElementById("autoNamesStart") || {}).value || "1");
  const up = document.getElementById("autoNamesUpper");
  fd.append("upper", up && !up.checked ? "false" : "true");
  return fd;
}

async function _autoPostJson(url, fd, signal) {
  const resp = await fetch(url, { method: "POST", body: fd, signal: signal || apiSignal() });
  const j = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(j.detail || String(resp.status));
  return j;
}

async function _autoPostDownload(url, fd, filename) {
  const resp = await fetch(url, { method: "POST", body: fd, signal: apiSignal() });
  if (!resp.ok) {
    let msg = String(resp.status);
    try { const j = await resp.json(); msg = j.detail || msg; } catch (e) { /* not json */ }
    throw new Error(msg);
  }
  const blob = await resp.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

function _renderFoldReport(rep, box) {
  let html = "";
  const rows = rep.with_photos || [];
  if (rows.length) {
    html += '<table><thead><tr><th>Артикул</th><th>Папка</th><th>Фото</th>'
      + '<th title="Итоговый порядок: позиция в архиве ← исходный файл">Порядок</th></tr></thead><tbody>';
    for (const r of rows) {
      const order = (r.order || []).map((o) => {
        const same = !o.src || o.src === o.name;
        return same ? escapeHtml(o.name) : escapeHtml(o.name) + ' <span class="fold-src">\u2190 ' + escapeHtml(o.src) + "</span>";
      }).join(", ");
      const more = r.more ? ' <span class="fold-src">… +' + fmt(r.more) + "</span>" : "";
      const skipped = (r.skipped || []).length
        ? '<div class="fold-skip">не применено (мало фото): ' + escapeHtml(r.skipped.join(", ")) + "</div>"
        : "";
      html += "<tr><td>" + escapeHtml(r.article) + "</td><td>" + escapeHtml(r.folder)
        + "</td><td>" + fmt(r.photos) + "</td><td class=\"fold-order\">"
        + (order || "—") + more + skipped + "</td></tr>";
    }
    html += "</tbody></table>";
  } else {
    html += '<div class="empty">Нет артикулов с найденными фото.</div>';
  }
  if ((rep.missing || []).length) {
    html += '<p class="hint">Не найдены фото (' + rep.missing.length + "): "
      + escapeHtml(rep.missing.slice(0, 40).join(", ")) + "</p>";
  }
  if ((rep.no_nm || []).length) {
    html += '<p class="hint">Нет nmID в базе (' + rep.no_nm.length + "): "
      + escapeHtml(rep.no_nm.slice(0, 40).join(", ")) + "</p>";
  }
  box.innerHTML = html;
}

async function onAutoTemplate() {
  const msg = statusEl();
  if (msg) { msg.textContent = "Готовлю шаблон…"; msg.classList.remove("error"); }
  try {
    const resp = await fetch("/api/automation/template", { signal: apiSignal() });
    if (!resp.ok) throw new Error(String(resp.status));
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "template.xlsx";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    if (msg) msg.textContent = "Шаблон скачан";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
  }
}

async function onAutoFoldPreview() {
  const msg = statusEl();
  const box = document.getElementById("autoFoldPreviewBox");
  if (msg) { msg.textContent = "Считаю…"; msg.classList.remove("error"); }
  try {
    const rep = await _autoPostJson("/api/automation/foldering/preview", _autoFoldFormData(), apiSignalLong());
    _renderFoldReport(rep, box);
    if (msg) msg.textContent = "Найдено артикулов: " + fmt(rep.found) + ", папок нет у " + fmt(rep.missing.length);
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
    if (box) box.innerHTML = "";
  }
}

async function onAutoFoldBuild() {
  const msg = statusEl();
  if (msg) { msg.textContent = "Собираю архив…"; msg.classList.remove("error"); }
  try {
    const mp = (document.getElementById("autoFoldMarket") || {}).value || "WB";
    const start = await _autoPostJson("/api/automation/foldering/build", _autoFoldFormData(), apiSignalLong());
    const jobId = start.job_id;
    if (!jobId) throw new Error(start.rejected || "Не удалось запустить сборку");
    // Сборка идёт в фоне: опрашиваем статус, затем качаем готовый файл. Так
    // долгое чтение фото не упирается в таймаут браузера.
    const st = await _autoPollBuild(jobId, msg);
    if (st.status === "failed") throw new Error(st.error || "Сборка не удалась");
    const resp = await fetch("/api/automation/foldering/build/" + jobId + "/download",
      { signal: apiSignal() });
    if (!resp.ok) {
      let m = String(resp.status);
      try { const j = await resp.json(); m = j.detail || m; } catch (e) { /* not json */ }
      throw new Error(m);
    }
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "foldering_" + mp.toLowerCase() + ".zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    if (msg) {
      let text = "Архив скачан (" + fmt(st.found) + " арт., " + fmt(st.photos) + " фото";
      const miss = (st.missing || []).length;
      const noNm = (st.no_nm || []).length;
      if (miss) text += ", " + fmt(miss) + " арт. без фото";
      if (noNm) text += ", " + fmt(noNm) + " арт. без nmID";
      msg.textContent = text + ")";
      if (miss || noNm) {
        const lost = [].concat(st.missing || [], st.no_nm || []);
        msg.title = "Не вошли в архив:\n" + lost.join("\n");
      }
    }
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + apiErrorMessage(err); msg.classList.add("error"); }
  }
}

// Опрос фоновой сборки архива: раз в секунду до 10 минут.
async function _autoPollBuild(jobId, msg) {
  const deadline = Date.now() + 10 * 60 * 1000;
  while (Date.now() < deadline) {
    const resp = await fetch("/api/automation/foldering/build/" + jobId, { signal: apiSignalLong() });
    const st = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(st.detail || String(resp.status));
    if (st.status === "done" || st.status === "failed") return st;
    if (msg) msg.textContent = "Собираю архив… (готово " + fmt(st.found) + " арт.)";
    await new Promise((r) => setTimeout(r, 1000));
  }
  throw new Error("Сборка не завершилась за 10 минут");
}

async function onAutoNamesBuild() {
  const msg = statusEl();
  const box = document.getElementById("autoNamesBox");
  if (msg) { msg.textContent = "Генерирую…"; msg.classList.remove("error"); }
  try {
    const res = await _autoPostJson("/api/automation/names/multiply", _autoNamesFormData());
    const items = res.items || [];
    box.innerHTML = '<p class="hint">Имён: ' + fmt(res.count || items.length) + "</p>"
      + '<textarea readonly rows="12" style="width:100%">' + escapeHtml(items.join("\n")) + "</textarea>";
    if (msg) msg.textContent = "Имён: " + fmt(res.count || items.length);
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
    if (box) box.innerHTML = "";
  }
}

async function onAutoNamesDownload() {
  const msg = statusEl();
  if (msg) { msg.textContent = "Готовлю файл…"; msg.classList.remove("error"); }
  try {
    await _autoPostDownload("/api/automation/names/download", _autoNamesFormData(), "names.txt");
    if (msg) msg.textContent = "Файл скачан";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
  }
}

// --------------------------------- переименование фото в папке (T-113)
// План и проверки живут на сервере: preview ничего не меняет, apply
// пересчитывает план заново и отказывается, если фото и имена не сходятся.
let _renameCanApply = false;

function _renameFormData() {
  const fd = _autoNamesFormData();
  const folderEl = document.getElementById("autoNamesFolder");
  const folder = ((folderEl || {}).value || "").trim();
  if (folder) localStorage.setItem("renamePhotosFolder", folder);
  fd.append("folder", folder);
  return fd;
}

function _renameMsgs(msgs) {
  return (msgs || []).map((m) => '<div class="fold-skip">' + escapeHtml(m) + "</div>").join("");
}

function _renderRenamePlan(plan) {
  const report = document.getElementById("autoRenameReport");
  const box = document.getElementById("autoRenameBox");
  if (!report || !box) return;
  const pairs = plan.pairs || [];
  const msgs = plan.messages || [];
  const changed = pairs.filter((p) => p.changed).length;

  let head = "Фото: " + fmt(plan.photos_count || 0) + ", имён: " + fmt(plan.names_count || 0);
  if (pairs.length) head += ", к переименованию: " + fmt(changed);
  if (plan.unchanged) head += ", без изменений: " + fmt(plan.unchanged);
  if (plan.skipped_files) head += ", пропущено файлов: " + fmt(plan.skipped_files);
  if (plan.subfolders) head += ", подпапок: " + fmt(plan.subfolders);
  if (plan.already_renamed) head += ". Файлы уже носят эти имена — изменений нет";
  report.innerHTML = escapeHtml(head) + _renameMsgs(msgs);

  if (!pairs.length) { box.innerHTML = ""; return; }
  let html = '<table><thead><tr><th style="width:45%">Было</th><th style="width:45%">Станет</th>'
    + '<th title="Останется ли файл на месте">Изменение</th></tr></thead><tbody>';
  const limit = 500;
  for (const p of pairs.slice(0, limit)) {
    html += "<tr><td>" + escapeHtml(p.from) + "</td><td>" + escapeHtml(p.to) + "</td><td>"
      + (p.changed ? "переименуется" : '<span class="fold-src">без изменений</span>') + "</td></tr>";
  }
  html += "</tbody></table>";
  if (pairs.length > limit) {
    html += '<p class="hint">Показаны первые ' + fmt(limit) + " из " + fmt(pairs.length) + " строк.</p>";
  }
  box.innerHTML = html;
}

function _renameSetButtons(canApply, canUndo) {
  _renameCanApply = !!canApply;
  const b = document.getElementById("autoNamesRename");
  if (b) b.disabled = !canApply;
  const u = document.getElementById("autoNamesUndo");
  if (u) u.disabled = !canUndo;
}

async function onAutoNamesCheck() {
  const msg = statusEl();
  if (msg) { msg.textContent = "Проверяю папку…"; msg.classList.remove("error"); }
  _renameSetButtons(false, false);
  try {
    const plan = await _autoPostJson("/api/automation/names/rename/preview", _renameFormData());
    _renderRenamePlan(plan);
    _renameSetButtons(plan.can_apply, plan.can_undo);
    if (msg) {
      if (plan.can_apply) {
        msg.textContent = "Готово к переименованию: " + fmt((plan.pairs || []).filter((p) => p.changed).length);
        msg.classList.remove("error");
      } else {
        msg.textContent = (plan.messages || [])[0] || "Переименование невозможно";
        msg.classList.add("error");
      }
    }
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
    const box = document.getElementById("autoRenameBox");
    if (box) box.innerHTML = "";
    _renameSetButtons(false, false);
  }
}

async function onAutoNamesRename() {
  const msg = statusEl();
  if (!_renameCanApply) {
    if (msg) { msg.textContent = "Сначала «Проверить»: есть расхождения или конфликты"; msg.classList.add("error"); }
    return;
  }
  const folder = ((document.getElementById("autoNamesFolder") || {}).value || "").trim();
  if (!window.confirm("Переименовать фото в папке?\n" + folder + "\n\nОтменить можно кнопкой «Отменить последнее».")) return;
  if (msg) { msg.textContent = "Переименовываю…"; msg.classList.remove("error"); }
  _renameSetButtons(false, false);
  try {
    const res = await _autoPostJson("/api/automation/names/rename/apply", _renameFormData());
    if (!res.ok) {
      if (msg) { msg.textContent = "Не переименовано: " + ((res.errors || [])[0] || ""); msg.classList.add("error"); }
    } else {
      if (msg) { msg.textContent = "Переименовано фото: " + fmt(res.renamed); msg.classList.remove("error"); }
    }
    const plan = await _autoPostJson("/api/automation/names/rename/preview", _renameFormData());
    _renderRenamePlan(plan);
    _renameSetButtons(plan.can_apply, plan.can_undo || (res.ok && plan.already_renamed));
    if (res.ok) {
      const report = document.getElementById("autoRenameReport");
      if (report) {
        report.innerHTML = '<div>Переименовано: ' + fmt(res.renamed) + "</div>"
          + (res.journal_saved ? "" : '<div class="fold-skip">Журнал отмены не сохранён (нет доступа к data/rename)</div>');
      }
    }
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
    _renameSetButtons(false, false);
  }
}

async function onAutoNamesUndo() {
  const msg = statusEl();
  const folder = ((document.getElementById("autoNamesFolder") || {}).value || "").trim();
  if (!window.confirm("Вернуть прежние имена в папке?\n" + folder)) return;
  if (msg) { msg.textContent = "Возвращаю имена…"; msg.classList.remove("error"); }
  _renameSetButtons(false, false);
  try {
    const fd = new FormData();
    fd.append("folder", folder);
    const res = await _autoPostJson("/api/automation/names/rename/undo", fd);
    if (res.ok) {
      if (msg) { msg.textContent = "Возвращено имён: " + fmt(res.restored); msg.classList.remove("error"); }
    } else {
      if (msg) { msg.textContent = "Не отменено: " + ((res.errors || [])[0] || ""); msg.classList.add("error"); }
    }
    const plan = await _autoPostJson("/api/automation/names/rename/preview", _renameFormData());
    _renderRenamePlan(plan);
    _renameSetButtons(plan.can_apply, plan.can_undo);
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
    _renameSetButtons(false, false);
  }
}


async function onAutoCropBuild() {
  const msg = statusEl();
  const modeEl = document.getElementById("autoCropMode");
  const mode = (modeEl || {}).value || "simple";
  if (msg) {
    msg.textContent = mode === "cutout"
      ? "Вырезаю модель нейросетью… (первый запуск скачивает модель)"
      : mode === "center"
        ? "Ищу силуэт от центра кадра…"
        : "Обрабатываю изображения…";
    msg.classList.remove("error");
  }
  try {
    const fd = new FormData();
    fd.append("mode", mode);
    fd.append("margin", (document.getElementById("autoCropMargin") || {}).value || "6");
    fd.append("margin_top", (document.getElementById("autoCropMarginTop") || {}).value || "5");
    fd.append("margin_bottom", (document.getElementById("autoCropMarginBottom") || {}).value || "5");
    fd.append("white_sens_top", (document.getElementById("autoCropWhiteSensTop") || {}).value || "9");
    fd.append("white_sens_bottom", (document.getElementById("autoCropWhiteSensBottom") || {}).value || "9");
    fd.append("type_clothes", (document.getElementById("autoCropType") || {}).value || "Одежда по пояс");
    fd.append("articles", (document.getElementById("autoCropArticles") || {}).value || "");
    const fileEl = document.getElementById("autoCropFiles");
    if (fileEl) for (const f of fileEl.files) fd.append("files", f);
    await _autoPostDownload("/api/automation/crop/build", fd, "crop.zip");
    if (msg) msg.textContent = "Архив скачан";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + err.message; msg.classList.add("error"); }
  }
}

// Поля запаса имеют смысл только когда силуэт вырезается (u2net или от центра).
function syncAutoCropMode() {
  const mode = (document.getElementById("autoCropMode") || {}).value || "simple";
  const simple = mode === "simple";
  // Пороги белого нужны только эвристике «от центра»: у u2net маска всё равно
  // строится моделью, а не сравнением яркости с порогом.
  for (const id of ["autoCropMarginWrap", "autoCropMarginYWrap", "autoCropMarginBottomWrap", "autoCropWhiteSensWrap"]) {
    const el = document.getElementById(id);
    if (el) el.classList.toggle("hidden", simple || (id === "autoCropWhiteSensWrap" && mode !== "center"));
  }
  updateAutoCropMarginInfo();
}

// Сколько места займёт силуэт по высоте при текущих полях сверху и снизу:
// 1 − (top + bottom)/100. Запас по бокам на вертикальный кадр не влияет
// (высота — узкое место), а u2net добавляет 2 % отступа вокруг маски — это
// те же 4 % в знаменателе.
function updateAutoCropMarginInfo() {
  const info = document.getElementById("autoCropMarginInfo");
  if (!info) return;
  const mode = (document.getElementById("autoCropMode") || {}).value || "simple";
  const read = (id, dflt) => {
    const el = document.getElementById(id) || {};
    const text = String(el.value == null ? "" : el.value).trim();
    const raw = text === "" ? NaN : Number(text);
    return isFinite(raw) ? Math.min(25, Math.max(0, raw)) : dflt;
  };
  const top = read("autoCropMarginTop", 5);
  const bottom = read("autoCropMarginBottom", 5);
  const pad = mode === "cutout" ? 1.04 : 1;
  info.textContent = "≈ " + Math.round(((1 - (top + bottom) / 100) / pad) * 100) + " % высоты кадра";
}

// ------------------------------------------------------- обработка лиц
// Обработка идёт в подпроцессе face-retouch (12–18 с на фото), поэтому
// задание фоновое: UI опрашивает состояние и показывает прогресс.
let _faceJobId = null;
//: Есть ли etalon_prep.py (иначе кнопку «Загрузить свой эталон» не включаем).
let _faceCanAddEtalon = true;

async function renderAutomationFaces() {
  const res = document.getElementById("autoFaceResult");
  if (res) res.innerHTML = "";
  await loadFaceOptions();
}

async function loadFaceOptions() {
  const vSel = document.getElementById("autoFaceVariant");
  const rSel = document.getElementById("autoFaceReference");
  const src = document.getElementById("autoFaceSource");
  if (!vSel || !rSel) return;
  try {
    const opt = await api("/automation/face/options");
    const keepV = vSel.value;
    const keepR = rSel.value;
    vSel.innerHTML = "";
    for (const v of opt.variants || []) {
      const o = document.createElement("option");
      o.value = v.id;
      o.textContent = v.label;
      if (v.hint) o.title = v.hint;
      vSel.appendChild(o);
    }
    const hasV = (opt.variants || []).some((v) => v.id === keepV);
    vSel.value = hasV ? keepV : (opt.default_variant || "v1");
    if (vSel._menuSync) vSel._menuSync();
    rSel.innerHTML = "";
    for (const r of opt.references || []) {
      const o = document.createElement("option");
      o.value = r.id;
      o.textContent = r.custom ? r.label + " (свой)" : r.label;
      if (r.custom) o.dataset.custom = "1";
      rSel.appendChild(o);
    }
    const hasR = (opt.references || []).some((r) => r.id === keepR);
    if (hasR) rSel.value = keepR;
    else if (opt.default_reference) rSel.value = opt.default_reference;
    if (rSel._menuSync) rSel._menuSync();
    const addBtn = document.getElementById("autoFaceEtalonAdd");
    _faceCanAddEtalon = !!opt.can_add_etalon;
    if (addBtn) {
      addBtn.disabled = !_faceCanAddEtalon;
      addBtn.title = _faceCanAddEtalon
        ? "Портрет анфас: JPG, PNG или WEBP. Эталон сохранится в " + (opt.custom_dir || "models\\custom")
        : "Нет etalon_prep.py в " + (opt.face_dir || "");
    }
    _faceSyncEtalonButtons();
    if (src && !src.value && opt.default_source) src.value = opt.default_source;
    if (!opt.ready) {
      _faceProgress("Пайплайн не найден: " + (opt.face_dir || "") +
        ". Нужны .venv\\Scripts\\python.exe, brand_batch.py и models\\*.npz.", true);
    }
  } catch (err) {
    _faceProgress("Не удалось загрузить настройки: " + apiErrorMessage(err), true);
  }
}

function _faceProgress(text, isError) {
  const box = document.getElementById("autoFaceProgress");
  if (!box) return;
  box.classList.remove("hidden", "error", "done");
  if (isError) box.classList.add("error");
  box.innerHTML = '<div class="afp-line"><span>' + escapeHtml(text) + "</span></div>";
}

function _faceProgressState(st) {
  const box = document.getElementById("autoFaceProgress");
  if (!box) return;
  box.classList.remove("hidden", "error", "done");
  const total = st.total || 0;
  const done = st.done || 0;
  const pct = Math.max(0, Math.min(100, st.percent || 0));
  let title = "Обрабатываю…";
  if (st.status === "done") title = "Готово";
  else if (st.status === "failed") title = "Ошибка";
  else if (st.status === "cancelled") title = "Остановлено";
  if (st.status === "failed") box.classList.add("error");
  else if (st.status === "done") box.classList.add("done");
  let html = '<div class="afp-line"><span>' + escapeHtml(title) + "</span><span>"
    + (total ? fmt(done) + " / " + fmt(total) : "") + "</span></div>"
    + '<div class="afp-bar"><div class="afp-fill" style="width:' + pct + '%"></div></div>';
  if (st.current) {
    html += '<div class="afp-current" title="' + escapeHtml(st.current) + '">'
      + escapeHtml(st.current) + "</div>";
  }
  if (st.error) {
    html += '<div class="afp-current">' + escapeHtml(st.error) + "</div>";
  }
  box.innerHTML = html;
}

function _faceSelectedRef() {
  const rSel = document.getElementById("autoFaceReference");
  if (!rSel) return { id: "", custom: false, label: "" };
  const opt = rSel.options[rSel.selectedIndex];
  return {
    id: rSel.value || "",
    custom: !!(opt && opt.dataset && opt.dataset.custom === "1"),
    label: opt ? opt.textContent.replace(/\s*\(свой\)$/, "") : "",
  };
}

// «Удалить эталон» показываем только для своего: встроенные неудаляемы.
function _faceSyncEtalonButtons() {
  const del = document.getElementById("autoFaceEtalonDelete");
  if (!del) return;
  const ref = _faceSelectedRef();
  del.classList.toggle("hidden", !ref.custom);
}

function _faceSetBusy(busy) {
  for (const id of ["autoFaceRunFolder", "autoFaceRunFiles"]) {
    const b = document.getElementById(id);
    if (b) b.disabled = busy;
  }
  const add = document.getElementById("autoFaceEtalonAdd");
  if (add) add.disabled = busy || !_faceCanAddEtalon;
  const stop = document.getElementById("autoFaceStop");
  if (stop) stop.classList.toggle("hidden", !busy);
  if (busy) {
    const open = document.getElementById("autoFaceOpen");
    if (open) open.classList.add("hidden");
    const del = document.getElementById("autoFaceEtalonDelete");
    if (del) del.classList.add("hidden");
  } else {
    _faceSyncEtalonButtons();
  }
}

async function _facePoll(jobId) {
  const deadline = Date.now() + 3 * 60 * 60 * 1000;
  while (Date.now() < deadline) {
    const st = await api("/automation/face/state/" + jobId);
    _faceProgressState(st);
    if (st.status !== "running") return st;
    await new Promise((r) => setTimeout(r, 1000));
  }
  throw new Error("Обработка не завершилась за 3 часа");
}

async function onAutoFaceStart(useFiles) {
  const msg = statusEl();
  if (msg) { msg.textContent = "Запускаю обработку…"; msg.classList.remove("error"); }
  const res = document.getElementById("autoFaceResult");
  if (res) res.innerHTML = "";
  try {
    const fd = new FormData();
    fd.append("variant", (document.getElementById("autoFaceVariant") || {}).value || "v1");
    fd.append("reference", (document.getElementById("autoFaceReference") || {}).value || "");
    if (useFiles) {
      const fileEl = document.getElementById("autoFaceFiles");
      if (!fileEl || !fileEl.files.length) throw new Error("Перетащите фото в зону или выберите файлы");
      for (const f of fileEl.files) fd.append("files", f);
    } else {
      const src = ((document.getElementById("autoFaceSource") || {}).value || "").trim();
      if (!src) throw new Error("Укажите папку с исходниками");
      fd.append("source_dir", src);
    }
    const start = await _autoPostJson("/api/automation/face/start", fd, apiSignalLong());
    _faceJobId = start.job_id;
    _faceSetBusy(true);
    _faceProgress("Обрабатываю…");
    const st = await _facePoll(_faceJobId);
    _faceSetBusy(false);
    if (st.status === "failed") throw new Error(st.error || "Обработка не удалась");
    if (st.status === "cancelled") {
      if (msg) msg.textContent = "Остановлено";
      return;
    }
    if (st.mode === "upload") {
      await _faceDownload(st.id, st.filename);
      if (msg) msg.textContent = "Готово: " + fmt(st.done) + " фото, архив скачан";
    } else {
      if (msg) msg.textContent = "Готово: " + fmt(st.done) + " фото → " + st.out_dir;
      const open = document.getElementById("autoFaceOpen");
      if (open) open.classList.remove("hidden");
    }
    if (res) {
      let html = '<p class="hint">Обработано: <b>' + fmt(st.done) + "</b>"
        + (st.total && st.done !== st.total ? " из " + fmt(st.total) : "");
      if (st.no_face) html += "; без лица (скопированы как есть): " + fmt(st.no_face);
      if (st.failed_files) html += "; ошибок: " + fmt(st.failed_files);
      html += "</p>";
      if (st.mode === "folder") {
        html += '<p class="hint">Результат: <code>' + escapeHtml(st.out_dir) + "</code></p>";
      }
      if ((st.log || []).length && (st.no_face || st.failed_files)) {
        html += '<p class="hint">' + escapeHtml((st.log || []).join(" · ")) + "</p>";
      }
      res.innerHTML = html;
    }
  } catch (err) {
    _faceSetBusy(false);
    const text = apiErrorMessage(err);
    _faceProgress(text, true);
    if (msg) { msg.textContent = "Ошибка: " + text; msg.classList.add("error"); }
  }
}

async function _faceDownload(jobId, filename) {
  const resp = await fetch("/api/automation/face/zip/" + jobId, { signal: apiSignal() });
  if (!resp.ok) {
    let m = String(resp.status);
    try { const j = await resp.json(); m = j.detail || m; } catch (e) { /* not json */ }
    throw new Error(m);
  }
  const blob = await resp.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename || "faces.zip";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

async function onAutoFaceStop() {
  if (!_faceJobId) return;
  const msg = statusEl();
  try {
    await _autoPostJson("/api/automation/face/stop/" + _faceJobId, new FormData());
    if (msg) msg.textContent = "Останавливаю…";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + apiErrorMessage(err); msg.classList.add("error"); }
  }
}

async function onAutoFaceOpen() {
  if (!_faceJobId) return;
  const msg = statusEl();
  try {
    await _autoPostJson("/api/automation/face/open/" + _faceJobId, new FormData());
    if (msg) msg.textContent = "Папка открыта";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + apiErrorMessage(err); msg.classList.add("error"); }
  }
}

// Свой эталон: фото → etalon_prep.py на сервере → models\custom\<имя>.npz.
async function onAutoFaceEtalonFile() {
  const input = document.getElementById("autoFaceEtalonFile");
  const file = input && input.files && input.files[0];
  if (!file) return;
  const msg = statusEl();
  const addBtn = document.getElementById("autoFaceEtalonAdd");
  if (msg) { msg.textContent = "Готовлю эталон…"; msg.classList.remove("error"); }
  _faceProgress("Готовлю эталон из «" + file.name + "»…");
  if (addBtn) addBtn.disabled = true;
  try {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("name", file.name.replace(/\.[^.]+$/, ""));
    const res = await _autoPostJson("/api/automation/face/etalons", fd, apiSignalLong());
    await loadFaceOptions();
    const rSel = document.getElementById("autoFaceReference");
    if (rSel && res.id) {
      rSel.value = res.id;
      if (rSel._menuSync) rSel._menuSync();
    }
    _faceSyncEtalonButtons();
    _faceProgress("Эталон добавлен: " + (res.label || ""));
    if (msg) msg.textContent = "Эталон добавлен: " + (res.label || "");
  } catch (err) {
    const text = apiErrorMessage(err);
    _faceProgress(text, true);
    if (msg) { msg.textContent = "Ошибка: " + text; msg.classList.add("error"); }
  } finally {
    input.value = "";
    if (addBtn) addBtn.disabled = !_faceCanAddEtalon;
  }
}

async function onAutoFaceEtalonDelete() {
  const ref = _faceSelectedRef();
  if (!ref.custom) return;
  if (!confirm("Удалить эталон «" + ref.label + "»? Файл будет удалён с диска.")) return;
  const msg = statusEl();
  try {
    const resp = await fetch("/api/automation/face/etalons/" + encodeURIComponent(ref.id),
      { method: "DELETE" });
    if (!resp.ok) {
      let m = String(resp.status);
      try { const j = await resp.json(); m = j.detail || m; } catch (e) { /* not json */ }
      throw new Error(m);
    }
    await loadFaceOptions();
    _faceProgress("Эталон удалён: " + ref.label);
    if (msg) msg.textContent = "Эталон удалён: " + ref.label;
  } catch (err) {
    const text = apiErrorMessage(err);
    _faceProgress(text, true);
    if (msg) { msg.textContent = "Ошибка: " + text; msg.classList.add("error"); }
  }
}

// ------------------------------------------------------------ ретушь тела
// Как и лица: задание фоновое (12-МП кадр ~3–5 с), UI опрашивает состояние.
let _bodyJobId = null;

async function renderAutomationBody() {
  const res = document.getElementById("autoBodyResult");
  if (res) res.innerHTML = "";
  await loadBodyOptions();
}

async function loadBodyOptions() {
  const vSel = document.getElementById("autoBodyVariant");
  const src = document.getElementById("autoBodySource");
  if (!vSel) return;
  try {
    const opt = await api("/automation/body/options");
    const keep = vSel.value;
    vSel.innerHTML = "";
    for (const v of opt.variants || []) {
      const o = document.createElement("option");
      o.value = v.id;
      o.textContent = v.label;
      if (v.hint) o.title = v.hint;
      vSel.appendChild(o);
    }
    const has = (opt.variants || []).some((v) => v.id === keep);
    vSel.value = has ? keep : (opt.default_variant || "s2");
    if (vSel._menuSync) vSel._menuSync();
    if (src && !src.value && opt.default_source) src.value = opt.default_source;
    if (!opt.ready) {
      _bodyProgress("Пайплайн не найден: " + (opt.pipeline_dir || "") +
        ". Нужны .venv\\Scripts\\python.exe, body_retouch.py и модели " +
        "selfie_multiclass_256x256.tflite.", true);
    }
  } catch (err) {
    _bodyProgress("Не удалось загрузить настройки: " + apiErrorMessage(err), true);
  }
}

function _bodyProgress(text, isError) {
  const box = document.getElementById("autoBodyProgress");
  if (!box) return;
  box.classList.remove("hidden", "error", "done");
  if (isError) box.classList.add("error");
  box.innerHTML = '<div class="afp-line"><span>' + escapeHtml(text) + "</span></div>";
}

function _bodyProgressState(st) {
  const box = document.getElementById("autoBodyProgress");
  if (!box) return;
  box.classList.remove("hidden", "error", "done");
  const total = st.total || 0;
  const done = st.done || 0;
  const pct = Math.max(0, Math.min(100, st.percent || 0));
  let title = "Обрабатываю…";
  if (st.status === "done") title = "Готово";
  else if (st.status === "failed") title = "Ошибка";
  else if (st.status === "cancelled") title = "Остановлено";
  if (st.status === "failed") box.classList.add("error");
  else if (st.status === "done") box.classList.add("done");
  let html = '<div class="afp-line"><span>' + escapeHtml(title) + "</span><span>"
    + (total ? fmt(done) + " / " + fmt(total) : "") + "</span></div>"
    + '<div class="afp-bar"><div class="afp-fill" style="width:' + pct + '%"></div></div>';
  if (st.current) {
    html += '<div class="afp-current" title="' + escapeHtml(st.current) + '">'
      + escapeHtml(st.current) + "</div>";
  }
  if (st.error) {
    html += '<div class="afp-current">' + escapeHtml(st.error) + "</div>";
  }
  box.innerHTML = html;
}

function _bodySetBusy(busy) {
  for (const id of ["autoBodyRunFolder", "autoBodyRunFiles"]) {
    const b = document.getElementById(id);
    if (b) b.disabled = busy;
  }
  const stop = document.getElementById("autoBodyStop");
  if (stop) stop.classList.toggle("hidden", !busy);
  if (busy) {
    const open = document.getElementById("autoBodyOpen");
    if (open) open.classList.add("hidden");
  }
}

async function _bodyPoll(jobId) {
  const deadline = Date.now() + 3 * 60 * 60 * 1000;
  while (Date.now() < deadline) {
    const st = await api("/automation/body/state/" + jobId);
    _bodyProgressState(st);
    if (st.status !== "running") return st;
    await new Promise((r) => setTimeout(r, 1000));
  }
  throw new Error("Обработка не завершилась за 3 часа");
}

async function onAutoBodyStart(useFiles) {
  const msg = statusEl();
  if (msg) { msg.textContent = "Запускаю обработку…"; msg.classList.remove("error"); }
  const res = document.getElementById("autoBodyResult");
  if (res) res.innerHTML = "";
  try {
    const fd = new FormData();
    fd.append("variant", (document.getElementById("autoBodyVariant") || {}).value || "s2");
    const m = document.getElementById("autoBodyMatch");
    fd.append("match", m && m.checked ? "1" : "0");
    if (useFiles) {
      const fileEl = document.getElementById("autoBodyFiles");
      if (!fileEl || !fileEl.files.length) throw new Error("Перетащите фото в зону или выберите файлы");
      for (const f of fileEl.files) fd.append("files", f);
    } else {
      const src = ((document.getElementById("autoBodySource") || {}).value || "").trim();
      if (!src) throw new Error("Укажите папку с исходниками");
      fd.append("source_dir", src);
    }
    const start = await _autoPostJson("/api/automation/body/start", fd, apiSignalLong());
    _bodyJobId = start.job_id;
    _bodySetBusy(true);
    _bodyProgress("Обрабатываю…");
    const st = await _bodyPoll(_bodyJobId);
    _bodySetBusy(false);
    if (st.status === "failed") throw new Error(st.error || "Обработка не удалась");
    if (st.status === "cancelled") {
      if (msg) msg.textContent = "Остановлено";
      return;
    }
    if (st.mode === "upload") {
      await _bodyDownload(st.id, st.filename);
      if (msg) msg.textContent = "Готово: " + fmt(st.done) + " фото, архив скачан";
    } else {
      if (msg) msg.textContent = "Готово: " + fmt(st.done) + " фото → " + st.out_dir;
      const open = document.getElementById("autoBodyOpen");
      if (open) open.classList.remove("hidden");
    }
    if (res) {
      let html = '<p class="hint">Обработано: <b>' + fmt(st.done) + "</b>"
        + (st.total && st.done !== st.total ? " из " + fmt(st.total) : "");
      if (st.no_skin) html += "; без кожи в кадре (не тронуты): " + fmt(st.no_skin);
      if (st.failed_files) html += "; ошибок: " + fmt(st.failed_files);
      html += st.match
        ? "; тон лица подтянут к коже тела"
        : "; тон лица не менялся";
      html += "</p>";
      if (st.mode === "folder") {
        html += '<p class="hint">Результат: <code>' + escapeHtml(st.out_dir) + "</code>, "
          + "превью «до/после» — в подпапке <code>preview</code></p>";
      }
      if ((st.log || []).length && (st.no_skin || st.failed_files)) {
        html += '<p class="hint">' + escapeHtml((st.log || []).join(" · ")) + "</p>";
      }
      res.innerHTML = html;
    }
  } catch (err) {
    _bodySetBusy(false);
    const text = apiErrorMessage(err);
    _bodyProgress(text, true);
    if (msg) { msg.textContent = "Ошибка: " + text; msg.classList.add("error"); }
  }
}

async function _bodyDownload(jobId, filename) {
  const resp = await fetch("/api/automation/body/zip/" + jobId, { signal: apiSignal() });
  if (!resp.ok) {
    let m = String(resp.status);
    try { const j = await resp.json(); m = j.detail || m; } catch (e) { /* not json */ }
    throw new Error(m);
  }
  const blob = await resp.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename || "body.zip";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

async function onAutoBodyStop() {
  if (!_bodyJobId) return;
  const msg = statusEl();
  try {
    await _autoPostJson("/api/automation/body/stop/" + _bodyJobId, new FormData());
    if (msg) msg.textContent = "Останавливаю…";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + apiErrorMessage(err); msg.classList.add("error"); }
  }
}

async function onAutoBodyOpen() {
  if (!_bodyJobId) return;
  const msg = statusEl();
  try {
    await _autoPostJson("/api/automation/body/open/" + _bodyJobId, new FormData());
    if (msg) msg.textContent = "Папка открыта";
  } catch (err) {
    if (msg) { msg.textContent = "Ошибка: " + apiErrorMessage(err); msg.classList.add("error"); }
  }
}

function initAutoDropzone(inputId, dropId) {
  const input = document.getElementById(inputId);
  const drop = document.getElementById(dropId);
  if (!input || !drop) return;
  const label = drop.querySelector(".dz-label");
  const defaultText = label ? label.textContent : "";
  const refresh = () => {
    if (!label) return;
    const names = Array.from(input.files || []).map((f) => f.name);
    label.textContent = names.length ? names.join(", ") : defaultText;
  };
  drop.addEventListener("click", () => input.click());
  input.addEventListener("change", refresh);
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      input.files = e.dataTransfer.files;
      refresh();
    }
  });
}

// Единый вид селекторов: нативный <select> превращается в кнопку `.btn` с
// раскрывающейся панелью `.view-menu-panel` — тот же вид, что у «Вид таблицы».
// Сам <select> остаётся в DOM (скрыт), поэтому весь прежний код продолжает
// читать его .value и слушать `change`. Принимает id или сам элемент.
function initMenuSelect(selectOrId) {
  const sel = typeof selectOrId === "string"
    ? document.getElementById(selectOrId)
    : selectOrId;
  if (!sel || sel.dataset.menuSelect) return;
  sel.dataset.menuSelect = "1";
  const menu = document.createElement("div");
  menu.className = "view-menu";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn";
  if (sel.title) btn.title = sel.title;
  const panel = document.createElement("div");
  panel.className = "view-menu-panel hidden";
  menu.appendChild(btn);
  menu.appendChild(panel);
  sel.parentNode.insertBefore(menu, sel);
  sel.classList.add("hidden");
  const sync = () => {
    const cur = sel.options[sel.selectedIndex];
    const curShown = cur && !cur.hidden && !cur.disabled;
    btn.textContent = ((curShown ? cur.textContent : "") || "") + " \u25BE";
    btn.disabled = !!sel.disabled;
    panel.innerHTML = "";
    for (const o of Array.from(sel.options)) {
      if (o.hidden || o.disabled) continue;
      const item = document.createElement("button");
      item.type = "button";
      item.className = "menu-item" + (o.value === sel.value ? " active" : "");
      if (o.title) item.title = o.title;
      item.textContent = o.textContent;
      item.addEventListener("click", () => {
        sel.value = o.value;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        panel.classList.add("hidden");
        menu.classList.remove("open");
      });
      panel.appendChild(item);
    }
  };
  // Позволяет коду, меняющему .value без события change, обновить подпись кнопки.
  sel._menuSync = sync;
  // Селект внутри поповера-меню (напр. параметры PDF) — подменю раскрываем поверх
  // (position:fixed), иначе его обрежет overflow родительской панели.
  const nested = !!(sel.closest && sel.closest(".view-menu-panel"));
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    // Закрываем прочие меню, но НЕ родительские панели-поповеры (иначе вложенное
    // подменю свернуло бы то меню, внутри которого оно само находится).
    document.querySelectorAll(".view-menu-panel").forEach((p) => { if (p !== panel && !p.contains(menu)) p.classList.add("hidden"); });
    document.querySelectorAll(".view-menu.open").forEach((m) => { if (m !== menu && !m.contains(menu)) m.classList.remove("open"); });
    if (panel.classList.contains("hidden")) {
      sync();
      panel.classList.remove("hidden");
      menu.classList.add("open");
      panel.style.right = "auto";
      if (nested) {
        const r = btn.getBoundingClientRect();
        panel.style.position = "fixed";
        panel.style.zIndex = "60";
        panel.style.left = Math.round(r.left) + "px";
        panel.style.top = Math.round(r.bottom + 4) + "px";
        panel.style.maxHeight = Math.max(160, window.innerHeight - r.bottom - 16) + "px";
      } else {
        panel.style.position = "";
        panel.style.zIndex = "";
        panel.style.top = "";
        panel.style.maxHeight = "";
        panel.style.left = "0";
        // не даём панели выехать за края окна (левые селекторы, узкие экраны)
        const pr = panel.getBoundingClientRect();
        let shift = 0;
        if (pr.right > window.innerWidth - 8) shift = (window.innerWidth - 8) - pr.right;
        if (pr.left + shift < 8) shift = 8 - pr.left;
        if (shift) panel.style.left = Math.round(shift) + "px";
      }
    } else {
      panel.classList.add("hidden");
      menu.classList.remove("open");
    }
  });
  menu.addEventListener("click", (e) => e.stopPropagation());
  document.addEventListener("click", () => panel.classList.add("hidden"));
  sel.addEventListener("change", sync);
  // Набор/доступность опций могут меняться динамически (связки, режимы) —
  // пересобираем меню, чтобы кнопка и панель не расходились с <select>.
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(sync).observe(sel, {
      childList: true, subtree: true, attributes: true,
      attributeFilter: ["disabled", "hidden"],
    });
  }
  sync();
}

// Один проход по всем <select> документа — чтобы вид был одинаковым во всех
// разделах. Динамически создаваемые селекты (внутри поповеров) конвертируются
// там, где создаются.
function initAllMenuSelects(root) {
  const scope = root || document;
  scope.querySelectorAll("select").forEach((s) => initMenuSelect(s));
}

function initAutomationTabs() {
  const p = document.getElementById("autoFoldPreview");
  if (p) p.addEventListener("click", onAutoFoldPreview);
  const b = document.getElementById("autoFoldBuild");
  if (b) b.addEventListener("click", onAutoFoldBuild);
  const nb = document.getElementById("autoNamesBuild");
  if (nb) nb.addEventListener("click", onAutoNamesBuild);
  const nd = document.getElementById("autoNamesDownload");
  if (nd) nd.addEventListener("click", onAutoNamesDownload);
  const nchk = document.getElementById("autoNamesCheck");
  if (nchk) nchk.addEventListener("click", onAutoNamesCheck);
  const nren = document.getElementById("autoNamesRename");
  if (nren) nren.addEventListener("click", onAutoNamesRename);
  const nundo = document.getElementById("autoNamesUndo");
  if (nundo) nundo.addEventListener("click", onAutoNamesUndo);
  const cb = document.getElementById("autoCropBuild");
  if (cb) cb.addEventListener("click", onAutoCropBuild);
  const cmode = document.getElementById("autoCropMode");
  if (cmode) cmode.addEventListener("change", syncAutoCropMode);
  const cmargin = document.getElementById("autoCropMargin");
  if (cmargin) cmargin.addEventListener("input", updateAutoCropMarginInfo);
  const cmarginY = document.getElementById("autoCropMarginTop");
  if (cmarginY) cmarginY.addEventListener("input", updateAutoCropMarginInfo);
  const cmarginB = document.getElementById("autoCropMarginBottom");
  if (cmarginB) cmarginB.addEventListener("input", updateAutoCropMarginInfo);
  const fr = document.getElementById("autoFaceRunFolder");
  if (fr) fr.addEventListener("click", () => onAutoFaceStart(false));
  const ff = document.getElementById("autoFaceRunFiles");
  if (ff) ff.addEventListener("click", () => onAutoFaceStart(true));
  const fstop = document.getElementById("autoFaceStop");
  if (fstop) fstop.addEventListener("click", onAutoFaceStop);
  const fopen = document.getElementById("autoFaceOpen");
  if (fopen) fopen.addEventListener("click", onAutoFaceOpen);
  const feAdd = document.getElementById("autoFaceEtalonAdd");
  const feFile = document.getElementById("autoFaceEtalonFile");
  if (feAdd && feFile) feAdd.addEventListener("click", () => feFile.click());
  if (feFile) feFile.addEventListener("change", onAutoFaceEtalonFile);
  const feDel = document.getElementById("autoFaceEtalonDelete");
  if (feDel) feDel.addEventListener("click", onAutoFaceEtalonDelete);
  const feRef = document.getElementById("autoFaceReference");
  if (feRef) feRef.addEventListener("change", _faceSyncEtalonButtons);
  const brf = document.getElementById("autoBodyRunFolder");
  if (brf) brf.addEventListener("click", () => onAutoBodyStart(false));
  const brfiles = document.getElementById("autoBodyRunFiles");
  if (brfiles) brfiles.addEventListener("click", () => onAutoBodyStart(true));
  const bstop = document.getElementById("autoBodyStop");
  if (bstop) bstop.addEventListener("click", onAutoBodyStop);
  const bopen = document.getElementById("autoBodyOpen");
  if (bopen) bopen.addEventListener("click", onAutoBodyOpen);
  for (const id of ["autoFoldTemplate", "autoNamesTemplate"]) {
    const t = document.getElementById(id);
    if (t) t.addEventListener("click", onAutoTemplate);
  }
  initMenuSelect("autoFoldMarket");
  initMenuSelect("autoFoldOrder");
  initMenuSelect("autoFoldNumMode");
  initAutoFoldNum();
  initMenuSelect("autoCropType");
  initMenuSelect("autoCropMode");
  syncAutoCropMode();
  initMenuSelect("autoBarType");
  initMenuSelect("autoFaceVariant");
  initMenuSelect("autoFaceReference");
  initMenuSelect("autoBodyVariant");
  initAutoDropzone("autoFoldFile", "autoFoldDrop");
  initAutoDropzone("autoNamesFile", "autoNamesDrop");
  initAutoDropzone("autoCropFiles", "autoCropDrop");
  initAutoDropzone("autoBarFile", "autoBarDrop");
  initAutoDropzone("autoFaceFiles", "autoFaceDrop");
  initAutoDropzone("autoBodyFiles", "autoBodyDrop");
  const bPreview = document.getElementById("autoBarPreview");
  if (bPreview) bPreview.addEventListener("click", onAutoBarPreview);
  const bBuild = document.getElementById("autoBarBuild");
  if (bBuild) bBuild.addEventListener("click", onAutoBarBuild);
  const bCatalog = document.getElementById("autoBarFromCatalog");
  if (bCatalog) bCatalog.addEventListener("click", onAutoBarFromCatalog);
  const sScan = document.getElementById("specTrScan");
  if (sScan) sScan.addEventListener("click", onSpecTrScan);
  const sPreview = document.getElementById("specTrPreview");
  if (sPreview) sPreview.addEventListener("click", onSpecTrPreview);
  const sBuild = document.getElementById("specTrBuild");
  if (sBuild) sBuild.addEventListener("click", onSpecTrBuild);
  const sFolder = document.getElementById("specTrFolder");
  if (sFolder) {
    sFolder.addEventListener("change", () => _specTrLoadFolders());
    sFolder.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); onSpecTrScan(); }
    });
  }
}

let pullsCache = null;

async function updateLastPull(name) {
  if (!name.startsWith("wb-") && !name.startsWith("oz-")) return;
  if (!pullsCache) {
    try {
      pullsCache = await api("/pulls");
    } catch (err) {
      return;
    }
  }
  const pane = document.getElementById("tab-" + name);
  const form = pane ? pane.querySelector(".wb-form") : null;
  if (!form) return;
  let el = form.querySelector(".last-pull");
  if (!el) {
    el = document.createElement("div");
    el.className = "last-pull";
    form.insertBefore(el, form.firstChild);
  }
  const [shortApi, kind] = name.split("-");
  const apiName = shortApi === "oz" ? "ozon" : "wb";
  let p = pullsCache.find((x) => x.api === apiName && x.kind === kind);
  if (kind === "cards") {
    const cand = pullsCache
      .filter((x) => x.api === apiName && (x.kind === "cards" || x.kind === "cards_excel"))
      .sort((a, b) => ((new Date(b.last_success_at.replace(" ", "T"))).getTime() || 0) - ((new Date(a.last_success_at.replace(" ", "T"))).getTime() || 0));
    p = cand[0] || null;
  }
  if (!p || !p.last_success_at) {
    el.textContent = "Ещё не загружалось (данные в базу появятся после первого успешного скачивания)";
    return;
  }
  const t = new Date(p.last_success_at.replace(" ", "T"));
  const parts = ["Последняя загрузка: " + t.toLocaleString("ru-RU"), "строк: " + fmt(p.rows)];
  if (p.db_rows > 0) {
    parts.push("в базу записано: " + fmt(p.db_rows));
  } else {
    parts.push("(в базу не пишет)");
  }
  if (p.window) parts.push("период: " + p.window);
  el.textContent = parts.join(" · ");
}

// ------------------------------------------------------------- тикеты
const TICKET_COLS = [
  ["draft", "Черновики"],
  ["open", "Открытые"],
  ["in_progress", "В работе"],
  ["blocked", "Заблокированные"],
  ["closed", "Закрытые"],
];
let ticketSection = "draft";

function applyTicketSection() {
  const sel = document.getElementById("ticketSectionSelect");
  if (sel) sel.value = ticketSection;
  document.querySelectorAll("#ticketsBoard .ticket-col").forEach((col) => {
    col.classList.toggle("ticket-col-selected", col.dataset.section === ticketSection);
  });
}

function ticketPriBadge(pri) {
  if (!pri) return "";
  return '<span class="ticket-pri pri-' + escapeHtml(pri) + '">' + escapeHtml(pri) + "</span>";
}

function ticketCard(key, t) {
  let bodyText = t.body || "";
  if (key === "draft" && t.title && bodyText.startsWith(t.title)) {
    bodyText = bodyText.slice(t.title.length).replace(/^\s*\n/, "");
  }
  let body = "";
  if (bodyText) body = '<div class="ticket-body">' + escapeHtml(bodyText) + "</div>";
  let commit = "";
  if (t.commit) commit = '<span class="ticket-commit">' + escapeHtml(t.commit) + "</span>";
  const id = escapeHtml(t.id);
  const actions = [];
  if (key === "draft") {
    actions.push('<button class="btn" data-act="edit-draft" data-id="' + id + '">Редактировать</button>');
    actions.push('<button class="btn btn-primary" data-act="promote" data-id="' + id + '">В тикет</button>');
    actions.push('<button class="btn" data-act="discard" data-id="' + id + '">Отклонить</button>');
  } else if (key === "open") {
    actions.push('<button class="btn" data-act="start" data-id="' + id + '">Взять в работу</button>');
    actions.push('<button class="btn" data-act="block" data-id="' + id + '">Заблокировать</button>');
  } else if (key === "in_progress") {
    actions.push('<button class="btn" data-act="close" data-id="' + id + '">Закрыть</button>');
    actions.push('<button class="btn" data-act="decline" data-id="' + id + '">Отклонить</button>');
    actions.push('<button class="btn" data-act="block" data-id="' + id + '">Заблокировать</button>');
  } else if (key === "blocked") {
    actions.push('<button class="btn" data-act="start" data-id="' + id + '">В работу</button>');
    actions.push('<button class="btn" data-act="unblock" data-id="' + id + '">Вернуть в очередь</button>');
  } else {
    actions.push('<button class="btn" data-act="reopen" data-id="' + id + '">Открыть снова</button>');
  }
  let closeForm = "";
  if (key === "in_progress") {
    closeForm = '<div class="ticket-close-form hidden">'
      + '<input type="text" placeholder="хеш коммита (необязательно)">'
      + '<button class="btn btn-primary" data-act="confirm-close" data-id="' + id + '">Подтвердить</button></div>';
  }
  return '<div class="ticket-card state-' + key + '">'
    + '<div class="ticket-head"><b>' + id + "</b>" + ticketPriBadge(t.priority) + "</div>"
    + '<div class="ticket-title">' + escapeHtml(t.title) + "</div>"
    + body + commit
    + '<div class="ticket-actions">' + actions.join("") + "</div>"
    + closeForm
    + "</div>";
}

let ticketsData = null;

async function renderTickets() {
  const board = document.getElementById("ticketsBoard");
  const msg = statusEl();
  if (!board) return;
  board.innerHTML = '<div class="empty">Загружаю…</div>';
  let d;
  try {
    d = await api("/tickets");
  } catch (err) {
    board.innerHTML = '<div class="empty">Ошибка: ' + escapeHtml(err.message) + "</div>";
    if (msg) msg.textContent = "";
    return;
  }
  ticketsData = d;
  if (msg) msg.textContent = d.counter ? "Счётчик следующих номеров: T-" + d.counter : "Файл TICKETS.md ещё не создан";
  let html = '<div class="tickets-board">';
  for (const [key, label] of TICKET_COLS) {
    const list = (d.sections && d.sections[key]) || [];
    html += '<div class="ticket-col' + (key === ticketSection ? " ticket-col-selected" : "")
      + '" data-section="' + key + '"><h3 class="ticket-col-h">' + label
      + ' <span class="ticket-count">' + fmt(list.length) + "</span></h3>";
    if (!list.length) {
      html += '<div class="empty">пусто</div>';
    } else {
      for (const t of list) html += ticketCard(key, t);
    }
    html += "</div>";
  }
  html += "</div>";
  board.innerHTML = html;
  applyTicketSection();
}

async function ticketAction(act, id, card, openDraft) {
  const msg = statusEl();
  try {
    if (act === "edit-draft") {
      if (!openDraft) return;
      const draft = ((ticketsData || {}).sections || {}).draft || [];
      const found = draft.find((t) => t.id === id);
      openDraft(id, found ? found.body : (card.querySelector(".ticket-body") || {}).innerText || "");
      return;
    }
    if (act === "close") {
      const form = card.querySelector(".ticket-close-form");
      if (!form) return;
      form.classList.remove("hidden");
      const inp = form.querySelector("input");
      if (inp) inp.focus();
      return;
    }
    let commit = "";
    if (act === "confirm-close") {
      const inp = card.querySelector(".ticket-close-form input");
      commit = inp ? inp.value.trim() : "";
      act = "close";
    }
    await apiPost("/tickets/" + encodeURIComponent(id) + "/" + act, act === "close" ? { commit: commit } : undefined);
    if (msg) { msg.textContent = "Тикет " + id + ": ok"; msg.classList.remove("error"); }
  } catch (err) {
    if (msg) { msg.textContent = err.message; msg.classList.add("error"); }
    return;
  }
  await renderTickets();
}

async function copyTicketDraft(text) {
  let ok = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) { ok = false; }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  ta.remove();
  return ok;
}

function initTicketsTab() {
  const board = document.getElementById("ticketsBoard");
  if (!board) return;
  const ticketMenuBtn = document.getElementById("ticketMenuBtn");
  const ticketActions = document.getElementById("ticketActions");
  if (ticketMenuBtn && ticketActions) {
    ticketMenuBtn.addEventListener("click", () => ticketActions.classList.toggle("open"));
    ticketActions.addEventListener("click", (ev) => {
      if (ev.target.closest("button")) ticketActions.classList.remove("open");
    });
  }
  const sectionSelect = document.getElementById("ticketSectionSelect");
  if (sectionSelect) {
    TICKET_COLS.forEach(([key, label]) => {
      const opt = document.createElement("option");
      opt.value = key;
      opt.textContent = label;
      sectionSelect.appendChild(opt);
    });
    sectionSelect.value = ticketSection;
    sectionSelect.addEventListener("change", () => {
      ticketSection = sectionSelect.value;
      applyTicketSection();
    });
  }
  board.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-act]");
    if (!btn) return;
    const id = btn.dataset.id;
    const act = btn.dataset.act;
    const card = btn.closest(".ticket-card");
    if (id && card && act) await ticketAction(act, id, card, openDraft);
  });
  board.addEventListener("keydown", async (ev) => {
    if (ev.key === "Enter" && ev.target.matches(".ticket-close-form input")) {
      const btn = ev.target.closest(".ticket-card").querySelector('[data-act="confirm-close"]');
      if (btn) btn.click();
    }
  });
  const openModal = () => {
    document.getElementById("ticketModal").classList.remove("hidden");
    document.getElementById("ticketTitle").focus();
  };
  const closeModal = () => {
    document.getElementById("ticketModal").classList.add("hidden");
  };
  document.getElementById("ticketAdd").addEventListener("click", openModal);
  document.getElementById("ticketsRefresh").addEventListener("click", () => renderTickets());
  document.getElementById("ticketModalClose").addEventListener("click", closeModal);
  document.getElementById("ticketModalCancel").addEventListener("click", closeModal);
  document.getElementById("ticketModal").addEventListener("click", (e) => {
    if (e.target.id === "ticketModal") closeModal();
  });
  const draftModal = document.getElementById("draftModal");
  const draftText = document.getElementById("draftText");
  const draftModalTitle = document.getElementById("draftModalTitle");
  const draftModalHint = document.getElementById("draftModalHint");
  let draftEditId = null;
  const openDraft = (id, text) => {
    draftEditId = id || null;
    draftText.value = text || "";
    if (draftModalTitle) {
      draftModalTitle.textContent = draftEditId
        ? "Редактировать черновик " + draftEditId
        : "Новая заметка";
    }
    if (draftModalHint) {
      draftModalHint.textContent = draftEditId
        ? "Измените текст и нажмите «ОК» — черновик сохранится под тем же номером."
        : "Пиши как есть. После «ОК» текст сохранится в разделе «Черновики», а номер и текст попадут в буфер — вставь их агенту, он оформит тикет.";
    }
    draftModal.classList.remove("hidden");
    draftText.focus();
  };
  const closeDraft = () => {
    draftModal.classList.add("hidden");
    draftText.value = "";
    draftEditId = null;
  };
  document.getElementById("ticketDraft").addEventListener("click", () => openDraft(null, ""));
  document.getElementById("draftModalClose").addEventListener("click", closeDraft);
  document.getElementById("draftModalCancel").addEventListener("click", closeDraft);
  // Клик мимо окна не закрывает черновик — иначе легко потерять текст.
  document.getElementById("draftSave").addEventListener("click", async () => {
    const text = draftText.value.trim();
    if (!text) {
      setStatus("Напишите текст заметки", { error: true });
      draftText.focus();
      return;
    }
    try {
      const editId = draftEditId;
      const res = editId
        ? await apiPost("/tickets/" + encodeURIComponent(editId) + "/draft", { text })
        : await apiPost("/tickets/draft", { text });
      const copied = await copyTicketDraft(res.copy || (res.id + "\n" + res.body));
      closeDraft();
      await renderTickets();
      const verb = editId ? "обновлён" : "создан";
      setStatus("Черновик " + res.id + (copied
        ? " " + verb + " и скопирован в буфер"
        : " " + verb + "; скопируйте вручную: " + res.id + "\n" + text), { error: !copied });
    } catch (err) {
      setStatus(err.message, { error: true });
    }
  });
  document.getElementById("ticketCreate").addEventListener("click", async () => {
    const msg = statusEl();
    const title = document.getElementById("ticketTitle").value.trim();
    if (!title) {
      if (msg) { msg.textContent = "Заголовок обязателен"; msg.classList.add("error"); }
      document.getElementById("ticketTitle").focus();
      return;
    }
    const priority = document.getElementById("ticketPriority").value;
    const body = document.getElementById("ticketBody").value;
    try {
      await apiPost("/tickets", { title, body, priority });
      closeModal();
      document.getElementById("ticketTitle").value = "";
      document.getElementById("ticketBody").value = "";
      const priorityEl = document.getElementById("ticketPriority");
      priorityEl.value = "medium";
      if (priorityEl._menuSync) priorityEl._menuSync();
      if (msg) { msg.textContent = ""; msg.classList.remove("error"); }
      await renderTickets();
    } catch (err) {
      if (msg) { msg.textContent = err.message; msg.classList.add("error"); }
    }
  });
}

// ----------------------------------------------------- карточки маркетплейса (Excel)
const cardsHeaders = [
  { k: "chrt_id", label: "Код размера", render: cellFmts.text , tip: "Идентификатор размера: у WB — chrtId из выгрузки ЛК, у Ozon — Ozon Product ID. Строка = один размер/SKU."},
  { k: "vendor_code", label: "Артикул продавца", render: cellFmts.text , tip: "Ваш артикул: у WB — vendorCode из ЛК, у Ozon — Offer ID из отчёта о товарах."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , tip: "Артикул WB (nmID). Для карточек Ozon подставляется при загрузке из API: сначала по штрихкоду, иначе по артикулу без хвостовых сегментов (размера)."},
  { k: "brand", label: "Бренд", render: cellFmts.text , tip: "Бренд из карточки товара; у Ozon берётся «Бренд», а если его нет — «Категория»."},
  { k: "subject", label: "Предмет", render: cellFmts.text , tip: "Предмет WB из выгрузки ЛК. У карточек Ozon поле всегда пустое — Ozon предмета не отдаёт."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер (techSize) из ЛК WB. У Ozon пусто: размер зашит в конец артикула Offer ID."},
  { k: "barcode", label: "Баркод", render: cellFmts.text , tip: "Штрихкод размера: ШК WB или «Штрихкод (Серийный номер / EAN)» у Ozon. По нему карточки WB и Ozon сопоставляются."},
  { k: "volume_l", label: "Объём, л.", num: true, render: (v) => v == null || v === 0 ? "—" : fmt(v) , tip: "Объём товара в литрах из ЛК WB — по нему считается стоимость хранения. У карточек Ozon всегда 0."},
  { k: "composition", label: "Состав", render: (v) => cellFmts.text(String(v || "").slice(0, 60)) , tip: "Состав из выгрузки ЛК WB; в таблице обрезается до 60 символов. У карточек Ozon пусто."},
  { k: "name", label: "Название", render: cellFmts.text , tip: "Название товара: у WB — «Название товара» из ЛК, у Ozon — «Name» из отчёта о товарах."},
];

function cardIds(name) {
  const apiName = name.split("-")[0];
  const tag = apiName === "oz" ? "oz" : "wb";
  const mp = apiName === "oz" ? "ozon" : "wb";
  return {
    apiName, mp, tag,
    prefix: apiName + "Cards",
    msgExcel: "#headerMsg",
    msgTable: "#headerMsg",
  };
}

function cardsTotals(headers, rows) {
  const t = {};
  for (const h of headers) {
    if (!h.num) continue;
    t[h.k] = (rows || []).reduce((s, r) => s + (Number(r[h.k]) || 0), 0);
  }
  return t;
}

async function renderCards(name) {
  const ids = cardIds(name);
  const artsMenu = ids.mp === "ozon" ? ozCardsArtsMenu : wbCardsArtsMenu;
  const box = document.getElementById(ids.prefix + "Table");
  const likeEl = document.getElementById(ids.prefix + "Like");
  const msg = document.querySelector(ids.msgTable);
  const st = { rows: [], total: 0, limit: 500, loading: false, fetching: null };
  box._st = st;

  const paint = () => {
    const prevCol = box._sc ? box._sc.col : 0;
    const prevTop = box._sc ? box._sc.top : 0;
    box.innerHTML = "";
    if (!st.total && !st.loading) {
      setPagerInfo("");
      box.innerHTML = '<div class="empty">Нет загруженных карточек</div>';
      return;
    }
    const from = st.rows.length ? 1 : 0;
    setPagerInfo("Показано " + fmt(from) + "…" + fmt(st.rows.length) + " из " + fmt(st.total));
    if (st.rows.length < st.total) {
      const bar = document.createElement("div");
      bar.className = "pager";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn pager-all";
      btn.title = "Догрузить следующую порцию строк с сервера";
      btn.textContent = st.loading ? "Загрузка…" : "Загрузить ещё (" + fmt(Math.min(st.limit, st.total - st.rows.length)) + ")";
      btn.disabled = st.loading;
      btn.addEventListener("click", () => st.fetching());
      bar.appendChild(btn);
      box.appendChild(bar);
    }
    box.classList.add("paged");
    const headers = colViewHeaders(name, cardsHeaders);
    const tscroll = document.createElement("div");
    tscroll.className = "tscroll";
    const wrap = document.createElement("div");
    wrap.innerHTML = table(headers, st.rows, null, cardsTotals(headers, st.rows));
    tscroll.appendChild(wrap);
    box.appendChild(tscroll);
    const tr = wrap.querySelector("tr.totals-row");
    if (tr) {
      const hdr = wrap.querySelector("thead tr:not(.totals-row)");
      const h = hdr ? hdr.offsetHeight : 0;
      tr.querySelectorAll("th").forEach((th) => { th.style.top = h + "px"; });
    }
    applyStickyCols(wrap, headers, colViewPinKeys(name));
    const cs = box.querySelector(".tscroll");
    if (cs && prevCol) cs.scrollLeft = prevCol;
    if (prevTop) box.scrollTop = prevTop;
    box._sc = { col: cs ? cs.scrollLeft : 0, top: box.scrollTop };
    mountXBar(box, tscroll);
  };

  st.fetching = async () => {
    if (st.loading) return;
    st.loading = true;
    const q = likeEl ? likeEl.value.trim() : "";
    try {
      const data = await api("/cards" + qs({
        marketplace: ids.mp,
        like: q || undefined,
        articles: artsParam(artsMenu),
        limit: st.limit,
        offset: st.rows.length,
      }));
      syncArtsMenu(artsMenu, data);
      st.total = data.total || 0;
      if (st.rows.length === 0) st.rows = data.rows || [];
      else st.rows = st.rows.concat(data.rows || []);
      if (msg) msg.textContent = st.total ? "Карточек: " + fmt(st.total) : "Нет загруженных карточек";
    } catch (err) {
      box.innerHTML = '<div class="empty">Не удалось загрузить карточки: ' + escapeHtml(err.message) + "</div>";
    } finally {
      st.loading = false;
      paint();
    }
  };

  await st.fetching();
}

function numDec(d) {
  return (v) => v == null || v === "" || !Number(v) ? "—" : Number(v).toFixed(d).replace(".", ",");
}

function fmtMinutes(v) {
  const n = Number(v || 0);
  if (!n) return "—";
  const d = Math.floor(n / 1440);
  const h = Math.floor((n % 1440) / 60);
  const m = n % 60;
  let s = d ? d + " дн " : "";
  s += h ? h + " ч " : "";
  return s + m + " мин";
}

const wbFunnelCompact = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца (vendorCode) из отчёта WB; если поле не пришло — из таблицы соответствия nmId → артикул."},
  { k: "name", label: "Название", render: cellFmts.text , tip: "Название из локального каталога товаров по этому артикулу, а не из отчёта WB. Пусто, если товара нет в каталоге."},
  { k: "orders", label: "Заказы", num: true, render: cellFmts.int , tip: "Заказы за срез (WB orderCount) — оформленные заказы, включая отменённые и возвращённые."},
  { k: "revenue", label: "Выручка", num: true, render: cellFmts.money , tip: "Сумма заказов за срез (orderSum), ₽. Включает отменённые; фактические деньги — в колонке «Сумма выкупа»."},
  { k: "avg_price", label: "Ср. цена", num: true, render: cellFmts.money , tip: "Средняя цена заказа в отчёте WB (avgPrice), ₽: сумма заказов ÷ число заказов за срез."},
];

const wbFunnelHeaders = [
  { k: "date_from", label: "С", render: cellFmts.text , tip: "Начало окна среза, который реально лежит в базе. Может отличаться от запрошенного периода — тогда итоги считаются за этот срез."},
  { k: "date_to", label: "По", render: cellFmts.text , tip: "Конец окна среза из базы. Если точного среза за выбранный период нет, здесь показан другой доступный диапазон."},
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца (vendorCode) из отчёта WB; если поле не пришло — из таблицы соответствия nmId → артикул."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , tip: "Артикул WB (product.nmID) — внутренний идентификатор карточки на маркетплейсе, не путать с артикулом продавца."},
  { k: "name", label: "Название", render: cellFmts.text , tip: "Название из локального каталога товаров по этому артикулу, а не из отчёта WB. Пусто, если товара нет в каталоге."},
  { k: "title", label: "Название (API)", render: cellFmts.text , tip: "Название карточки из самого отчёта WB (product.title). Колонка «Название» берётся из локального каталога, значения могут расходиться."},
  { k: "subject_name", label: "Предмет", render: cellFmts.text , tip: "Предмет товара по классификатору WB (product.subjectName) — категория карточки из отчёта."},
  { k: "subject_id", label: "ID предмета", render: cellFmts.text , tip: "Числовой ID предмета в классификаторе WB (product.subjectId); используется в фильтрах отчёта воронки."},
  { k: "brand_name", label: "Бренд", render: cellFmts.text , tip: "Бренд из карточки отчёта воронки (product.brandName)."},
  { k: "tags", label: "Теги", render: cellFmts.text , tip: "Теги карточки из product.tags: список склеивается через запятую, иначе выводится строкой JSON."},
  { k: "product_rating", label: "Рейтинг карточки", num: true, render: numDec(1) , tip: "Рейтинг товара по оценкам покупателей (product.productRating), шкала 0–10. Приходит вместе со срезом воронки."},
  { k: "feedback_rating", label: "Рейтинг по отзывам", num: true, render: numDec(2) , tip: "Средняя оценка по отзывам (product.feedbackRating), шкала 0–5. Это не то же самое, что рейтинг товара."},
  { k: "stock_wb", label: "Остатки WB", num: true, render: cellFmts.intZero , tip: "Остаток на складах WB из карточки отчёта (product.stocks.wb), шт — на момент среза воронки, а не на сегодня."},
  { k: "stock_mp", label: "Остатки свой склад", num: true, render: cellFmts.intZero , tip: "Второе поле блока остатков карточки в отчёте (product.stocks.mp), шт. Часто приходит 0 — тогда ориентируйтесь на остаток WB."},
  { k: "stock_balance_sum", label: "Сумма остатков", num: true, render: cellFmts.moneyZero , tip: "Сумма баланса остатков карточки (product.stocks.balanceSum), ₽ — приходит из отчёта воронки, у нас не пересчитывается."},
  { k: "views", label: "Просмотры", num: true, render: cellFmts.int , tip: "Просмотры карточки за срез (openCount) — сколько раз карточку открывали в каталоге и поиске WB."},
  { k: "opens", label: "Открытия", num: true, render: cellFmts.intZero , tip: "Открытия карточки (openCardCount). Поле есть не во всех ответах WB, при его отсутствии сохраняется 0."},
  { k: "adds", label: "В корзину", num: true, render: cellFmts.int , tip: "Добавления в корзину за срез (cartCount), шт."},
  { k: "orders", label: "Заказы", num: true, render: cellFmts.int , tip: "Заказы за срез (WB orderCount) — оформленные заказы, включая отменённые и возвращённые."},
  { k: "buyouts", label: "Выкупы", num: true, render: cellFmts.intZero , tip: "Выкупы — заказы, полученные покупателем (buyoutCount). С текущим ключом WB их не отдаёт, поэтому обычно 0."},
  { k: "cancelled", label: "Отмены", num: true, render: cellFmts.int , tip: "Отменённые заказы за срез (cancelCount), шт — включая возвраты покупателем."},
  { k: "cancel_sum", label: "Сумма отмен", num: true, render: cellFmts.moneyZero , tip: "Сумма отменённых заказов (cancelSum), ₽ за срез."},
  { k: "avg_price", label: "Ср. цена", num: true, render: cellFmts.moneyZero , tip: "Средняя цена заказа из отчёта WB (avgPrice), ₽: сумма заказов ÷ число заказов за срез."},
  { k: "revenue", label: "Выручка", num: true, render: cellFmts.money , tip: "Сумма заказов за срез (orderSum), ₽. Включает отменённые; фактические поступления — в колонке «Сумма выкупа»."},
  { k: "buyout_sum", label: "Сумма выкупа", num: true, render: cellFmts.moneyZero , tip: "Сумма выкупленных заказов (buyoutSum), ₽ — реальные деньги по товару. Обычно 0: у ключа нет доступа к выкупам."},
  { k: "avg_orders_per_day", label: "Заказов в день", num: true, render: numDec(2) , tip: "Среднее число заказов в день (avgOrdersCountPerDay) — метрика WB, посчитанная ими по выбранному периоду."},
  { k: "share_order_percent", label: "Доля в выручке, %", num: true, render: cellFmts.pct , tip: "Доля заказов этой карточки в заказах магазина за период (shareOrderPercent), % — метрика WB."},
  { k: "add_to_wishlist", label: "В отложенные", num: true, render: cellFmts.intZero , tip: "Добавления в избранное и ожидание (addToWishlist) за срез, шт — отложенные покупки покупателя."},
  { k: "time_to_ready_min", label: "Доставка, средн.", num: true, render: fmtMinutes , tip: "Срок, отведённый WB на поставку товара на склад (timeToReady): дни × 1440 + часы × 60 + минуты."},
  { k: "localization_percent", label: "Локальные, %", num: true, render: cellFmts.pct , tip: "Доля локальных заказов (localizationPercent), % — метрика WB, а не наш расчёт по складам."},
  { k: "conv_to_cart_percent", label: "Просмотр→Корзина, %", num: true, render: cellFmts.pct , tip: "Конверсия «просмотр → корзина» (conversions.addToCartPercent), % — метрика WB: корзина ÷ просмотры."},
  { k: "conv_cart_to_order_percent", label: "Корзина→Заказ, %", num: true, render: cellFmts.pct , tip: "Конверсия «корзина → заказ» (conversions.cartToOrderPercent), %: заказы ÷ добавления в корзину."},
  { k: "conv_buyout_percent", label: "Заказ→Выкуп, %", num: true, render: cellFmts.pct , tip: "Конверсия «заказ → выкуп» (conversions.buyoutPercent), %: выкупы ÷ заказы. Обычно 0 — у ключа нет выкупов."},
  { k: "past_views", label: "Просмотры (пред. период)", num: true, render: cellFmts.int , tip: "Просмотры за предыдущий период сравнения (statistic.past.openCount), шт."},
  { k: "past_adds", label: "В корзину (пред. период)", num: true, render: cellFmts.int , tip: "Добавления в корзину за предыдущий период (statistic.past.cartCount), шт."},
  { k: "past_orders", label: "Заказы (пред. период)", num: true, render: cellFmts.int , tip: "Заказы за предыдущий период (statistic.past.orderCount), шт."},
  { k: "past_cancelled", label: "Отмены (пред. период)", num: true, render: cellFmts.int , tip: "Отмены за предыдущий период (statistic.past.cancelCount), шт."},
  { k: "past_buyouts", label: "Выкупы (пред. период)", num: true, render: cellFmts.int , tip: "Выкупы за предыдущий период (statistic.past.buyoutCount), шт. Обычно 0 — у ключа нет выкупов."},
  { k: "past_revenue", label: "Выручка (пред. период)", num: true, render: cellFmts.money , tip: "Сумма заказов за предыдущий период (statistic.past.orderSum), ₽."},
  { k: "past_buyout_sum", label: "Сумма выкупа (пред. период)", num: true, render: cellFmts.money , tip: "Сумма выкупа за предыдущий период (statistic.past.buyoutSum), ₽. Обычно 0 — нет доступа к выкупам."},
  { k: "past_cancel_sum", label: "Сумма отмен (пред. период)", num: true, render: cellFmts.money , tip: "Сумма отмен за предыдущий период (statistic.past.cancelSum), ₽."},
  { k: "past_avg_price", label: "Ср. цена (пред. период)", num: true, render: cellFmts.money , tip: "Средняя цена заказа за предыдущий период (statistic.past.avgPrice), ₽."},
  { k: "dy_views", label: "Динамика просмотров, %", num: true, render: cellFmts.signedPct , tip: "Динамика просмотров к предыдущему периоду, % (comparison.openCountDynamic)."},
  { k: "dy_adds", label: "Динамика «в корзину», %", num: true, render: cellFmts.signedPct , tip: "Динамика добавлений в корзину, % (comparison.cartCountDynamic)."},
  { k: "dy_orders", label: "Динамика заказов, %", num: true, render: cellFmts.signedPct , tip: "Динамика заказов, % (comparison.orderCountDynamic)."},
  { k: "dy_cancelled", label: "Динамика отмен, %", num: true, render: cellFmts.signedPct , tip: "Динамика отмен, % (comparison.cancelCountDynamic)."},
  { k: "dy_buyouts", label: "Динамика выкупов, %", num: true, render: cellFmts.signedPct , tip: "Динамика выкупов, % (comparison.buyoutCountDynamic). Обычно 0 — выкупов в отчёте нет."},
  { k: "dy_revenue", label: "Динамика выручки, %", num: true, render: cellFmts.signedPct , tip: "Динамика суммы заказов, % (comparison.orderSumDynamic)."},
  { k: "dy_avg_price", label: "Динамика ср. цены, %", num: true, render: cellFmts.signedPct , tip: "Динамика средней цены заказа, % (comparison.avgPriceDynamic)."},
  { k: "wb_club_order_count", label: "WB Клуб: заказы", num: true, render: cellFmts.intZero , tip: "Заказы участников WB Клуба (wbClub.orderCount), шт — подмножество общих заказов."},
  { k: "wb_club_order_sum", label: "WB Клуб: заказы, ₽", num: true, render: cellFmts.moneyZero , tip: "Сумма заказов участников WB Клуба (wbClub.orderSum), ₽."},
  { k: "wb_club_buyout_count", label: "WB Клуб: выкупы", num: true, render: cellFmts.intZero , tip: "Выкупы участников WB Клуба (wbClub.buyoutCount), шт. Обычно 0 — у ключа нет выкупов."},
  { k: "wb_club_buyout_sum", label: "WB Клуб: выкупы, ₽", num: true, render: cellFmts.moneyZero , tip: "Сумма выкупленных заказов участников WB Клуба (wbClub.buyoutSum), ₽."},
  { k: "wb_club_cancel_count", label: "WB Клуб: отмены", num: true, render: cellFmts.intZero , tip: "Отмены среди заказов участников WB Клуба (wbClub.cancelCount), шт."},
  { k: "wb_club_cancel_sum", label: "WB Клуб: отмены, ₽", num: true, render: cellFmts.moneyZero , tip: "Сумма отмен среди заказов участников WB Клуба (wbClub.cancelSum), ₽."},
  { k: "wb_club_avg_price", label: "WB Клуб: ср. цена", num: true, render: cellFmts.moneyZero , tip: "Средняя цена заказа участника WB Клуба (wbClub.avgPrice), ₽."},
  { k: "wb_club_buyout_percent", label: "WB Клуб: % выкупа", num: true, render: cellFmts.pct , tip: "Доля выкупов среди заказов WB Клуба (wbClub.buyoutPercent), %. Обычно 0."},
  { k: "wb_club_avg_orders_per_day", label: "WB Клуб: заказов/день", num: true, render: numDec(2) , tip: "Среднее число заказов в день от участников WB Клуба (wbClub.avgOrderCountPerDay)."},
];

async function renderWbFunnel() {
  const box = document.getElementById("wbFunnelTable");
  const likeEl = document.getElementById("wbFunnelLike");
  const expandedEl = document.getElementById("wbFunnelExpanded");
  const f = filters();
  const p = { date_from: f.date_from, date_to: f.date_to };
  const like = likeEl ? likeEl.value.trim() : "";
  let data;
  try {
    data = await api("/funnel" + qs({
      date_from: p.date_from || undefined,
      date_to: p.date_to || undefined,
      article_like: like || undefined,
      articles: artsParam(wbFunnelArtsMenu),
    }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить воронку: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  syncArtsMenu(wbFunnelArtsMenu, data);
  const msg = statusEl();
  if (msg) msg.textContent = data.count ? "По артикулам: " + fmt(data.count) : "Нет данных в базе";
  const note = document.getElementById("wbFunnelBuyoutNote");
  if (note) {
    const total = (data.rows || []).reduce((s, r) => s + Number(r.buyouts || 0), 0);
    note.style.display = total ? "none" : "block";
  }
  const tipEl = document.getElementById("wbFunnelTip");
  if (tipEl) tipEl.classList.toggle("hidden", !(data.rows && data.rows.length));
  const tipNote = document.getElementById("wbFunnelTipNote");
  if (tipNote) {
    const wantFull = p.date_from && p.date_to && data.snapshot_from;
    const partial = wantFull && (data.snapshot_from !== p.date_from || data.snapshot_to !== p.date_to);
    tipNote.textContent = partial
      ? "В базе срез только за " + data.snapshot_from + " — " + data.snapshot_to + ". Полный период загрузите через «Обновить базу» в шапке."
      : "";
    tipNote.classList.toggle("hidden", !partial);
    const warn = document.getElementById("wbFunnelPeriodWarn");
    if (warn) {
      if (partial && data.rows && data.rows.length) {
        warn.style.display = "block";
        warn.textContent = "В базе нет среза точно за " + p.date_from + " — " + p.date_to
          + ". Показан срез " + data.snapshot_from + " — " + data.snapshot_to
          + " (итоги — по нему). Чтобы увидеть свой период, нажмите «Обновить базу» в шапке.";
      } else {
        warn.style.display = "none";
        warn.textContent = "";
      }
    }
  }
  const headers = colViewHeaders("wb-funnel", expandedEl && expandedEl.checked ? wbFunnelHeaders : wbFunnelCompact);
  pagedTable(box, headers, data.rows || [], data.totals || null, "#wbFunnelTablePager", colViewPinKeys("wb-funnel"));
}

function aggregateStocks(rows) {
  const map = new Map();
  for (const r of rows) {
    const key = r.marketplace + "|" + r.article + "|" + r.warehouse;
    const a = map.get(key);
    if (a) { a.quantity += r.quantity; a.quantity_full += r.quantity_full; a.in_way += r.in_way; continue; }
    map.set(key, {
      date: r.date, marketplace: r.marketplace, article: r.article, name: r.name,
      warehouse: r.warehouse, quantity: r.quantity,
      quantity_full: r.quantity_full || 0, in_way: r.in_way || 0,
    });
  }
  return Array.from(map.values());
}

function stockFooters(rows) {
  if (!rows || !rows.length) return null;
  return {
    quantity: _footSum(rows, "quantity"),
    quantity_full: _footSum(rows, "quantity_full"),
    in_way: _footSum(rows, "in_way"),
  };
}

function stockSummary(rows, date, label) {
  if (!date || !rows.length) return "Нет данных";
  let q = 0, qf = 0, iw = 0;
  const arts = new Set();
  for (const r of rows) {
    q += Number(r.quantity || 0);
    qf += Number(r.quantity_full || 0);
    iw += Number(r.in_way || 0);
    if (r.article) arts.add(String(r.article));
  }
  let s = label + " на " + date + " · всего: " + fmt(q) + " шт";
  if (qf !== q) s += " · полн: " + fmt(qf) + " шт";
  s += " · в пути: " + fmt(iw) + " шт · позиций: " + fmt(rows.length)
     + " · артикулов: " + fmt(arts.size);
  return s;
}

const wbStockHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца: vendorCode на WB, offer_id на Ozon. На Ozon он может включать размер."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название из локального каталога товаров по артикулу (таблица products), не из отчёта маркетплейса."},
  { k: "chrt_id", label: "Код размера", render: cellFmts.text , tip: "Код размера WB (chrtId) из отчёта об остатках. На Ozon всегда пусто — там размер определяется по offer_id."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер: на WB подставляется из карточек по chrtId, на Ozon — из offer_id. Может остаться пустым."},
  { k: "barcode", label: "Баркод", render: cellFmts.text , tip: "Баркод размера: на WB берётся из карточек WB по chrtId, на Ozon — из данных Ozon. Пусто, если размер не распознан."},
  { k: "warehouse", label: "Склад", render: cellFmts.text , tip: "Склад из отчёта об остатках. Строка — одна на пару «артикул + размер + склад», они же ключ записи."},
  { k: "quantity", label: "Доступно", num: true, render: cellFmts.int , tip: "Доступно к продаже: на WB — quantity из отчёта об остатках, на Ozon — свободный остаток free_to_sell_amount."},
  { k: "quantity_full", label: "Всего на складах", num: true, render: cellFmts.int , tip: "Всего на складах: на WB — quantityFull, на Ozon — свободный + зарезервированный + обещанный остаток."},
  { k: "in_way", label: "В пути", num: true, render: cellFmts.int , tip: "В пути: на WB — inWayToClient + inWayFromClient, на Ozon — обещанное количество promised_amount."},
  { k: "date", label: "Дата", render: cellFmts.text , tip: "Дата среза остатков из отчёта маркетплейса."},
  { k: "marketplace", label: "Маркетплейс", render: (v) => (v == null || v === "") ? "—" : (MP_LABELS[v] || v) , tip: "Маркетплейс среза: WB или Ozon."},
];

const wbStockAggHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул, по которому свёрнуты остатки: WB — vendorCode, Ozon — offer_id."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название из локального каталога товаров по артикулу."},
  { k: "warehouse", label: "Склад", render: cellFmts.text , tip: "Склад, по которому сгруппированы остатки. В свёрнутом виде суммируются все размеры артикула на складе."},
  { k: "quantity", label: "Доступно", num: true, render: cellFmts.int , tip: "Сумма доступного к продаже по всем размерам артикула на складе; свёртка считается в браузере."},
  { k: "quantity_full", label: "Всего на складах", num: true, render: cellFmts.int , tip: "Сумма «всего на складах» по всем размерам артикула на складе; свёртка считается в браузере."},
  { k: "in_way", label: "В пути", num: true, render: cellFmts.int , tip: "Сумма «в пути» по всем размерам артикула на складе; свёртка считается в браузере."},
];

async function renderWbStocks() {
  const box = document.getElementById("wbStockTable");
  const likeEl = document.getElementById("wbStockLike");
  const agg = document.getElementById("wbStockAgg");
  const q = likeEl ? likeEl.value.trim() : "";
  let data;
  try {
    data = await api("/stocks" + qs({ marketplace: "wb", articles: artsParam(wbStockArtsMenu) }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить остатки: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  syncArtsMenu(wbStockArtsMenu, data);
  let rows = data.rows || [];
  if (agg && agg.checked) {
    rows = aggregateStocks(rows);
  }
  if (q) {
    rows = rows.filter((r) => likeMatchFields(q, [r.article, r.name, r.size]));
  }
  const head = colViewHeaders("wb-stock", agg && agg.checked ? wbStockAggHeaders : wbStockHeaders);
  const msg = statusEl();
  if (msg) msg.textContent = stockSummary(rows, data.date, "Остатки");
  pagedTable(box, head, rows, stockFooters(rows), null, colViewPinKeys("wb-stock"));
}

function aggregatePrices(rows) {
  const map = new Map();
  for (const r of rows) {
    let a = map.get(r.article);
    if (!a) {
      map.set(r.article, {
        article: r.article, name: r.name || "", sizes: 1,
        disc_min: r.discounted_price, disc_max: r.discounted_price,
        price_min: r.price, price_max: r.price,
        disc_min_p: r.discount, disc_max_p: r.discount,
      });
      continue;
    }
    a.sizes += 1;
    for (const [mn, mx, v] of [
      ["disc_min", "disc_max", r.discounted_price],
      ["price_min", "price_max", r.price],
      ["disc_min_p", "disc_max_p", r.discount],
    ]) {
      if (v < a[mn]) a[mn] = v;
      if (v > a[mx]) a[mx] = v;
    }
  }
  return Array.from(map.values());
}

function rangeLabel(mn, mx, fmtFn) {
  if (mn == null) return "—";
  return mn === mx ? fmtFn(mn) : fmtFn(Math.min(mn, mx)) + "–" + fmtFn(Math.max(mn, mx));
}

const wbPricesHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца: vendorCode на WB, offer_id на Ozon."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название из локального каталога товаров по артикулу (products), не из прайса маркетплейса."},
  { k: "size", label: "Размер", render: cellFmts.text , tip: "Размер из прайса: на WB — techSize, на Ozon — восстанавливается из offer_id. Снимок хранит пару «артикул + размер»."},
  { k: "discounted_price", label: "Цена со скид.", num: true, render: cellFmts.money , tip: "Цена со скидкой: на WB — discountedPrice из discounts-prices-api. На Ozon поле равно текущей цене."},
  { k: "price", label: "Цена без скид.", num: true, render: cellFmts.money , tip: "Цена без скидки: на WB — price из discounts-prices-api, на Ozon — текущая цена price_price."},
  { k: "discount", label: "Скидка, %", num: true, render: (v) => v == null ? "—" : fmt(v, 1) + "%" , tip: "Скидка в %: WB — (price − discounted_price) ÷ price × 100; Ozon — (1 − цена ÷ зачёркнутая цена) × 100."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , tip: "Код номенклатуры WB (nmId) из прайса — по нему товар ищется на маркетплейсе."},
];

const wbPricesAggHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул, по которому свёрнуты цены по всем размерам."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название из локального каталога товаров по артикулу."},
  { k: "sizes", label: "Размеров", num: true, render: cellFmts.int , tip: "Сколько строк (размеров) свёрнуто в артикул; считается в браузере по позициям снимка цен."},
  { k: "disc_min", label: "Цена со скид.", num: true, render: (v, r) => rangeLabel(r.disc_min, r.disc_max, fmtMoney) , tip: "Минимальная цена со скидкой по размерам артикула. Если значения разные, ячейка показывает диапазон min–max."},
  { k: "price_min", label: "Цена без скид.", num: true, render: (v, r) => rangeLabel(r.price_min, r.price_max, fmtMoney) , tip: "Минимальная цена без скидки по размерам артикула. Если значения разные, ячейка показывает диапазон min–max."},
  { k: "disc_min_p", label: "Скидка, %", num: true, render: (v, r) => rangeLabel(r.disc_min_p, r.disc_max_p, (x) => fmt(x, 1) + "%") , tip: "Минимальная скидка в % по размерам артикула. Если значения разные, ячейка показывает диапазон min–max."},
];

function priceFooters(rows) {
  if (!rows || !rows.length) return null;
  return {
    discounted_price: _footAvg(rows, "discounted_price"),
    price: _footAvg(rows, "price"),
    discount: _footAvg(rows, "discount", "pct"),
  };
}

async function renderWbPrices() {
  const box = document.getElementById("wbPricesTable");
  const likeEl = document.getElementById("wbPricesLike");
  const aggEl = document.getElementById("wbPriceAgg");
  const q = likeEl ? likeEl.value.trim() : "";
  let data;
  try {
    data = await api("/prices" + qs({ article_like: q || undefined,
      articles: artsParam(wbPricesArtsMenu) }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить цены: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  syncArtsMenu(wbPricesArtsMenu, data);
  let rows = data.rows || [];
  const agg = aggEl ? aggEl.checked : false;
  if (agg) rows = aggregatePrices(rows);
  const msg = statusEl();
  if (msg) {
    const when = data.updated_at ? " · срез: " + data.updated_at : "";
    msg.textContent = data.count ? "Позиций: " + fmt(data.count) + when : "Нет данных в базе";
  }
  pagedTable(box, colViewHeaders("wb-prices", agg ? wbPricesAggHeaders : wbPricesHeaders), rows, agg ? null : priceFooters(rows), null, colViewPinKeys("wb-prices"));
}

async function renderOzStocks() {
  const box = document.getElementById("ozStockTable");
  const likeEl = document.getElementById("ozStockLike");
  const agg = document.getElementById("ozStockAgg");
  const q = likeEl ? likeEl.value.trim() : "";
  let data;
  try {
    data = await api("/stocks" + qs({ marketplace: "ozon", articles: artsParam(ozStockArtsMenu) }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить остатки: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  syncArtsMenu(ozStockArtsMenu, data);
  let rows = data.rows || [];
  if (agg && agg.checked) {
    rows = aggregateStocks(rows);
  }
  if (q) {
    rows = rows.filter((r) => likeMatchFields(q, [r.article, r.name, r.size]));
  }
const head = colViewHeaders("oz-stock", agg && agg.checked ? wbStockAggHeaders : wbStockHeaders);
  const msg = statusEl();
  if (msg) msg.textContent = stockSummary(rows, data.date, "Снимок") + " · «С»/«По» не применяются: раздел снимка на дату";
  pagedTable(box, head, rows, stockFooters(rows), null, colViewPinKeys("oz-stock"));
}

async function renderOzPrices() {
  const box = document.getElementById("ozPricesTable");
  const likeEl = document.getElementById("ozPricesLike");
  const aggEl = document.getElementById("ozPriceAgg");
  const q = likeEl ? likeEl.value.trim() : "";
  let data;
  try {
    data = await api("/prices" + qs({ marketplace: "ozon", article_like: q || undefined,
      articles: artsParam(ozPricesArtsMenu) }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить цены: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  syncArtsMenu(ozPricesArtsMenu, data);
  let rows = data.rows || [];
  const agg = aggEl ? aggEl.checked : false;
  if (agg) rows = aggregatePrices(rows);
const msg = statusEl();
  if (msg) {
    const when = data.updated_at ? " · на дату: " + data.updated_at : "";
    const note = " · «С»/«По» не применяются: раздел текущих цен";
    msg.textContent = data.count ? "Карточек: " + fmt(data.count) + when + note : "Нет данных" + note;
  }
  pagedTable(box, colViewHeaders("oz-prices", agg ? wbPricesAggHeaders : wbPricesHeaders), rows, agg ? null : priceFooters(rows), null, colViewPinKeys("oz-prices"));
}

async function renderOzSales() {
  const box = document.getElementById("ozRealTable");
  const likeEl = document.getElementById("ozRealLike");
  const p = paneDates();
  const q = { date_from: p.date_from || undefined, date_to: p.date_to || undefined };
  let data;
  try {
    data = await api("/sales" + qs({ marketplace: "ozon", date_from: q.date_from,
      date_to: q.date_to, articles: artsParam(ozRealArtsMenu) }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить реализацию: ' + escapeHtml(err.message) + "</div>";
    setStatus("Ошибка: " + err.message, { error: true });
    return;
  }
  syncArtsMenu(ozRealArtsMenu, data);
  let rows = data.rows || [];
  if (likeEl) {
    const s = likeEl.value.trim().toLowerCase();
    if (s) rows = rows.filter((r) => likeMatchFields(s, [r.article, r.name]));
  }
  const win = (p.date_from && p.date_to) ? p.date_from + " … " + p.date_to : "";
  if (!rows.length && !data.count) {
    setStatus(win
      ? "Нет данных: реализации Ozon за " + win + " в базе нет. Обновите продажи: «Обновить базу» → WB/OZON API ▸ Продажи."
      : "Нет данных: реализации Ozon в базе нет. Задайте период в шапке и нажмите «Применить».");
  } else {
    setStatus((win ? win + " · " : "") + "Строк: " + fmt(data.count));
  }
  pagedTable(box, colViewHeaders("oz-realization", salesHeaders), rows, salesFooters(rows), null, colViewPinKeys("oz-realization"));
}

const wbStorageHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца (vendorCode) из отчёта по платному хранению WB."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название из локального каталога товаров по артикулу (products)."},
  { k: "barcodes_count", label: "Баркодов", num: true, render: cellFmts.int , tip: "Число баркодов артикула в отчёте paid_storage, усреднённое по складам и дням отчёта."},
  { k: "volume", label: "Объём, л", num: true, render: (v) => v == null ? "—" : fmtVol(v) , tip: "Объём товара по данным WB, л. Тоже среднее по складам и дням отчёта — по умолчанию за 7 дней."},
  { k: "storage_price", label: "Хранение за баркод", num: true, render: cellFmts.money4 , tip: "Хранение за один баркод, ₽: warehousePrice ÷ barcodesCount. Метрика WB за 7 дней, за баркод, не за литр."},
  { k: "warehouse_price", label: "Сумма хранения", num: true, render: cellFmts.money4 , tip: "Сумма хранения warehousePrice, ₽ за отчётный период (7 дней), усреднённая по складам и сохранённая по nm_id."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , tip: "Код номенклатуры WB (nmId), по которому хранение сохраняется в базе."},
];

function storageFooters(rows) {
  if (!rows || !rows.length) return null;
  return {
    barcodes_count: _footSum(rows, "barcodes_count"),
    volume: _footSum(rows, "volume"),
    storage_price: _footAvg(rows, "storage_price"),
    warehouse_price: _footSum(rows, "warehouse_price"),
  };
}

async function renderWbStorage() {
  const box = document.getElementById("wbStorageTable");
  const likeEl = document.getElementById("wbStorageLike");
  const q = likeEl ? likeEl.value.trim() : "";
  let data;
  try {
    data = await api("/storage-cost" + qs({ article_like: q || undefined,
      articles: artsParam(wbStorageArtsMenu) }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить хранение: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  syncArtsMenu(wbStorageArtsMenu, data);
  const msg = statusEl();
  if (msg) {
    const when = data.updated_at ? " · срез: " + data.updated_at : "";
    msg.textContent = data.count ? "Позиций: " + fmt(data.count) + when : "Нет данных в базе";
  }
  pagedTable(box, colViewHeaders("wb-storage", wbStorageHeaders), data.rows || [], storageFooters(data.rows || []), null, colViewPinKeys("wb-storage"));
}

const salesHeaders = [
  { k: "date", label: "Дата", render: cellFmts.text , tip: "WB — дата продажи из отчёта о реализации, Ozon — дата конца месяца отчёта. Строка = дата + маркетплейс + артикул; строки из детализации (source=detail) исключены."},
  { k: "marketplace", label: "Маркетплейс", render: cellFmts.tag , tip: "Код маркетплейса строки: wb или ozon."},
  { k: "article", label: "Артикул", render: cellFmts.text , tip: "Артикул продавца из отчёта (vendorCode / Offer ID), по нему суммируются все строки за дату."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Название из каталога товаров по артикулу. Строки, у которых артикула нет в каталоге, в выборку не попадают."},
  { k: "quantity", label: "Продано, шт", num: true, render: cellFmts.int , tip: "Сумма количества за дату и артикул: у WB количество нетто (отчёт уже вычитал возвраты), у Ozon — количество проданных единиц."},
  { k: "revenue", label: "Выручка", num: true, render: cellFmts.money , tip: "Сумма по дню и артикулу: WB — «Вайлдберриз реализовал (Пр)», Ozon — цена продавца × количество (без скидок Ozon)."},
  { k: "income", label: "К перечислению", num: true, render: cellFmts.money , tip: "Сумма к перечислению: WB — «К перечислению» (forPay), Ozon — «К перечислению» минус сумма возвратов по строке."},
];

async function renderWbSales() {
  const box = document.getElementById("wbSalesTable");
  const likeEl = document.getElementById("wbSalesLike");
  const p = paneDates();
  let data;
  try {
    data = await api("/sales" + qs({
      marketplace: "wb",
      date_from: p.date_from || undefined,
      date_to: p.date_to || undefined,
      articles: artsParam(wbSalesArtsMenu),
    }));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить продажи: ' + escapeHtml(err.message) + "</div>";
    return;
  }
  syncArtsMenu(wbSalesArtsMenu, data);
  let rows = data.rows || [];
  if (likeEl) {
    const q = likeEl.value.trim().toLowerCase();
    if (q) rows = rows.filter((r) => likeMatchFields(q, [r.article, r.name]));
  }
  const msg = statusEl();
  if (msg) msg.textContent = data.count ? "Строк: " + fmt(data.count) : "Нет данных за период";
  pagedTable(box, colViewHeaders("wb-sales", salesHeaders), rows, salesFooters(rows), null, colViewPinKeys("wb-sales"));
}

async function renderWbDetail() {
  const box = document.getElementById("wbDetailTable");
  const likeEl = document.getElementById("wbDetailLike");
  const rawEl = document.getElementById("wbDetailRaw");
  const f = filters();
  const p = { date_from: f.date_from, date_to: f.date_to };
  const q = likeEl ? likeEl.value.trim() : "";
  const raw = rawEl ? rawEl.checked : false;
  const msg = statusEl();
  const tipEl = document.getElementById("wbDetailTip");
  try {
    if (raw) {
      const data = await api("/wb/detail-rows" + qs({
        date_from: p.date_from || undefined,
        date_to: p.date_to || undefined,
        article_like: q || undefined,
        articles: wbDetailArtsMenu.param() || undefined,
        limit: 500,
      }));
      const rows = data.rows || [];
      wbDetailArtsMenu.setInfo(data.articles);
      wbDetailArtsMenu.updateButton();
      wbDetailArtsMenu.syncNote();
      tipEl.classList.add("hidden");
      if (!rows.length) {
        setStatus(artsEmptyReason(q, data.articles)
          || "Нет строк в базе за выбранный период.");
      } else if (msg) {
        const artsMsg = (data.articles && data.articles.tokens)
          ? " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens) : "";
        msg.textContent = "Строк в базе: " + fmt(data.total || 0) +
          (rows.length < (data.total || 0) ? " (показаны первые " + fmt(rows.length) + " — меняйте период или поиск)" : "") +
          artsMsg;
      }
      pagedTable(box, colViewHeaders("wb-detail", wbDetailRowHeaders), rows, null, "#wbDetailTablePager", colViewPinKeys("wb-detail"));
    } else {
      const cmpOn = !!cmpQuery("wb-detail").compare;
      const data = await api("/wb/detail-summary" + qs({
        date_from: p.date_from || undefined,
        date_to: p.date_to || undefined,
        article_like: q || undefined,
        articles: wbDetailArtsMenu.param() || undefined,
        ...cmpQuery("wb-detail"),
      }));
      const rows = data.rows || [];
      tipEl.classList.remove("hidden");
      if (msg) {
        const zeroWhy = (data.rows && data.rows.length) ? "" : artsEmptyReason(q, data.articles);
        let m = zeroWhy || ("По артикулам: " + fmt(data.count || 0));
        if (data.stock_only) m += " · только с остатком: " + fmt(data.stock_only);
        if (data.articles) m += " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens);
        if (data.prev_window) m += " · сравнение с " + data.prev_window.date_from + ".." + data.prev_window.date_to;
        msg.textContent = m;
      }
      wbDetailArtsMenu.setInfo(data.articles);
      wbDetailArtsMenu.updateButton();
      wbDetailArtsMenu.syncNote();
      let headers = colViewHeaders("wb-detail", wbDetailSummaryHeaders);
      if (cmpOn) {
        headers = headers.concat(wbDetailCompareHeaders.filter((h) => !headers.some((x) => x.k === h.k)));
      }
      pagedTable(box, headers, rows, data.totals, "#wbDetailTablePager", colViewPinKeys("wb-detail"));
    }
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить детализацию: ' + escapeHtml(err.message) + "</div>";
  }
}

async function checkWbDetailGaps() {
  const btn = document.getElementById("wbGapsCheck");
  const info = document.getElementById("wbGapsInfo");
  const box = document.getElementById("wbGapsBox");
  const dl = document.getElementById("wbGapsDownload");
  const msg = statusEl();
  const say = (t) => {
    if (info) info.textContent = t;
    if (msg) msg.textContent = t;
  };
  if (btn) btn.disabled = true;
  if (box) box.classList.add("hidden");
  if (dl) dl.classList.add("hidden");
  // Обратная связь — сразу при нажатии, ещё до начала запроса.
  say("Проверка пропущенных детализаций…");
  try {
    const f = filters();
    const data = await api("/wb/detail-gaps" + qs({
      date_from: f.date_from || undefined,
      date_to: f.date_to || undefined,
    }));
    const missing = data.missing || [];
    const range = (data.from || data.to) ? (data.from + " — " + data.to) : "—";
    if (!missing.length) {
      say("Пропущенных отчётов нет: загружено " +
        fmt(data.available || 0) + " из " + fmt(data.available || 0) +
        " (период " + range + ").");
      return;
    }
    say("Не загружено отчётов: " + fmt(missing.length) +
      " из " + fmt(data.available || 0) + " (период " + range + ").");
    if (box) {
      const rows = missing.map((m) => ({
        report_id: m.report_id,
        period: (m.date_from || "?") + " — " + (m.date_to || "?"),
        create_date: m.create_date || "",
      }));
      pagedTable(box, [
        { k: "report_id", label: "Отчёт", render: cellFmts.text },
        { k: "period", label: "Период", render: cellFmts.text },
        { k: "create_date", label: "Сформирован", render: cellFmts.text },
      ], rows, null, null, []);
      box.classList.remove("hidden");
    }
    if (dl) dl.classList.remove("hidden");
  } catch (err) {
    // Любая ошибка (ключи/права/502/сеть/таймаут) обязана быть видна.
    say("Не удалось проверить пропуски: " + apiErrorMessage(err));
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function downloadMissingWbDetail() {
  const btn = document.getElementById("wbGapsDownload");
  const info = document.getElementById("wbGapsInfo");
  const msg = statusEl();
  const say = (t) => {
    if (info) info.textContent = t;
    if (msg) msg.textContent = t;
  };
  if (btn) btn.disabled = true;
  try {
    say("Проверяю, какие отчёты нужно догрузить…");
    const f = filters();
    const data = await api("/wb/detail-gaps" + qs({
      date_from: f.date_from || undefined,
      date_to: f.date_to || undefined,
    }));
    const missing = data.missing || [];
    if (!missing.length) {
      say("Пропущенных отчётов нет.");
      return;
    }
    // Одним запросом окон (пагинация rrdId внутри сервера): историю за годы WB
    // отдаёт за минуты, а не по одному отчёту (для него лимит 1 запрос/мин).
    say("Догружаю пропущенные отчёты за " + data.from + " — " + data.to +
      " (" + missing.length + " шт). Это ~5-10 минут, вкладку можно не закрывать — " +
      "данные пишутся по мере получения…");
    await apiPost("/wb/detail" + qs({
      date_from: data.from, date_to: data.to, write_db: 1, excel: 0,
    }), {});
    say("Догружено пропущенных отчётов: " + missing.length + ".");
    await renderWbDetail();
    await checkWbDetailGaps();
  } catch (err) {
    say("Ошибка догрузки: " + apiErrorMessage(err));
  } finally {
    if (btn) btn.disabled = false;
  }
}

function wbDetailExportUrl() {
  const rawEl = document.getElementById("wbDetailRaw");
  const likeEl = document.getElementById("wbDetailLike");
  const f = filters();
  const raw = rawEl ? rawEl.checked : false;
  const q = likeEl ? likeEl.value.trim() : "";
  const path = raw ? "/api/export/wb/detail-rows" : "/api/export/wb/detail-summary";
  const cmpOn = !raw && !!cmpQuery("wb-detail").compare;
  const p = qs({
    date_from: f.date_from || undefined,
    date_to: f.date_to || undefined,
    article_like: q || undefined,
    articles: raw ? undefined : (wbDetailArtsMenu.param() || undefined),
    ...(raw ? {} : cmpQuery("wb-detail")),
  });
  const cp = colViewParam("wb-detail",
    cmpOn ? wbDetailCompareHeaders.map((h) => h.k) : null);
  return path + p + (cp ? (p ? "&" : "?") + cp : "");
}

async function downloadWbDetailExcel() {
  const msg = statusEl();
  msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch(wbDetailExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition"));
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Excel выгружен" + (count != null ? " · строк: " + fmt(count) : "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadWbDetailToDisk() {
  const msg = statusEl();
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(wbDetailExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const stamp = now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + "-" + pad(now.getHours()) + pad(now.getMinutes());
    const f = filters();
    const rawEl = document.getElementById("wbDetailRaw");
    const kind = rawEl && rawEl.checked ? "rows" : "summary";
    const name = "wb_detail_" + kind + "_" + (f.date_from || "na") + "_" + (f.date_to || "na") + "_" + stamp + ".xlsx";
    const fd = new FormData();
    fd.append("file", blob, name);
    msg.textContent = "Загружаю на Яндекс.Диск (" + name + ")…";
    const up = await fetch("/api/yandex/upload", { method: "POST", body: fd });
    const j = await up.json();
    if (!up.ok) throw new Error(j.detail || up.status);
    msg.textContent = "На Яндекс.Диске: " + (j.folder || "") + "/" + j.name;
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

const WB_VIEW_MSG = {
  "wb-cards": "#headerMsg",
  "wb-stock": "#headerMsg",
  "wb-funnel": "#headerMsg",
  "wb-sales": "#headerMsg",
  "wb-prices": "#headerMsg",
  "wb-storage": "#headerMsg",
  "wb-detail": "#headerMsg",
  "oz-detail": "#headerMsg",
  "oz-cards": "#headerMsg",
  "oz-stock": "#headerMsg",
  "oz-prices": "#headerMsg",
  "oz-realization": "#headerMsg",
};

async function renderOzDetail() {
  const box = document.getElementById("ozDetailTable");
  const likeEl = document.getElementById("ozDetailLike");
  const rawEl = document.getElementById("ozDetailRaw");
  const f = filters();
  const q = likeEl ? likeEl.value.trim() : "";
  const raw = rawEl ? rawEl.checked : false;
  const msg = statusEl();
  const tipEl = document.getElementById("ozDetailTip");
  try {
    if (raw) {
      const data = await api("/ozon/detail-rows" + qs({
        date_from: f.date_from || undefined,
        date_to: f.date_to || undefined,
        article_like: q || undefined,
        articles: ozDetailArtsMenu.param() || undefined,
        limit: 500,
      }));
      const rows = data.rows || [];
      ozDetailArtsMenu.setInfo(data.articles);
      ozDetailArtsMenu.updateButton();
      ozDetailArtsMenu.syncNote();
      tipEl.classList.add("hidden");
      if (!rows.length) {
        setStatus(artsEmptyReason(q, data.articles)
          || emptyPeriodReason(data, "детализации продаж Ozon",
            "Обновите детализацию: «Обновить базу» → OZON API ▸ Детализация продаж."));
      } else if (msg) {
        const artsMsg = (data.articles && data.articles.tokens)
          ? " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens) : "";
        msg.textContent = "Строк в базе: " + fmt(data.total || 0) +
          (rows.length < (data.total || 0) ? " (показаны первые " + fmt(rows.length) + " — меняйте период или поиск)" : "") +
          artsMsg;
      }
      pagedTable(box, colViewHeaders("oz-detail", ozDetailRowHeaders), rows, null, "#ozDetailTablePager", colViewPinKeys("oz-detail"));
    } else {
      const cmpOn = !!cmpQuery("oz-detail").compare;
      const data = await api("/ozon/detail-summary" + ozBySizeParam("oz-detail", qs({
        date_from: f.date_from || undefined,
        date_to: f.date_to || undefined,
        article_like: q || undefined,
        articles: ozDetailArtsMenu.param() || undefined,
        ...cmpQuery("oz-detail"),
      })));
      const rows = data.rows || [];
      tipEl.classList.remove("hidden");
      if (msg) {
        if (!rows.length && !data.count) {
          setStatus(artsEmptyReason(q, data.articles)
            || emptyPeriodReason(data, "детализации продаж Ozon",
              "Обновите детализацию: «Обновить базу» → OZON API ▸ Детализация продаж."));
        } else {
          let m = (ozBySize("oz-detail") ? "По размерам: " : "По товарам: ") + fmt(data.count || 0);
          if (data.articles) m += " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens);
          if (data.prev_window) m += " · сравнение с " + data.prev_window.date_from + ".." + data.prev_window.date_to;
          if (data.cashflow_received != null) {
            m += " · на р/с фактически получено: " + fmtMoney(data.cashflow_received) +
              " (движение средств, " + fmt(data.cashflow_periods || 0) + " пер.)";
          }
          msg.textContent = m;
        }
      }
      ozDetailArtsMenu.setInfo(data.articles);
      ozDetailArtsMenu.updateButton();
      ozDetailArtsMenu.syncNote();
      let headers = colViewHeaders("oz-detail", ozDetailSummaryHeaders);
      if (cmpOn) {
        headers = headers.concat(ozDetailCompareHeaders.filter((h) => !headers.some((x) => x.k === h.k)));
      }
      pagedTable(box, headers, rows, data.totals, "#ozDetailTablePager", colViewPinKeys("oz-detail"));
    }
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить детализацию Ozon: ' + escapeHtml(err.message) + "</div>";
    setStatus("Ошибка: " + err.message, { error: true });
  }
}

function ozDetailExportUrl() {
  const rawEl = document.getElementById("ozDetailRaw");
  const likeEl = document.getElementById("ozDetailLike");
  const f = filters();
  const raw = rawEl ? rawEl.checked : false;
  const q = likeEl ? likeEl.value.trim() : "";
  const path = raw ? "/api/export/ozon/detail-rows" : "/api/export/ozon/detail-summary";
  // режим группировки касается только свода; построчные данные всегда по карточкам
  const cmpOn = !raw && !!cmpQuery("oz-detail").compare;
  const base = qs({
    date_from: f.date_from || undefined,
    date_to: f.date_to || undefined,
    article_like: q || undefined,
    articles: raw ? undefined : (ozDetailArtsMenu.param() || undefined),
    ...(raw ? {} : cmpQuery("oz-detail")),
  });
  const p = raw ? base : ozBySizeParam("oz-detail", base);
  const cp = colViewParam("oz-detail",
    cmpOn ? ozDetailCompareHeaders.map((h) => h.k) : null);
  return path + p + (cp ? (p ? "&" : "?") + cp : "");
}

async function downloadOzDetailExcel() {
  const msg = statusEl();
  msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch(ozDetailExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition"));
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Excel выгружен" + (count != null ? " · строк: " + fmt(count) : "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadOzDetailToDisk() {
  const msg = statusEl();
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(ozDetailExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const stamp = now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + "-" + pad(now.getHours()) + pad(now.getMinutes());
    const f = filters();
    const rawEl = document.getElementById("ozDetailRaw");
    const kind = rawEl && rawEl.checked ? "rows" : "summary";
    const name = "oz_detail_" + kind + "_" + (f.date_from || "na") + "_" + (f.date_to || "na") + "_" + stamp + ".xlsx";
    const fd = new FormData();
    fd.append("file", blob, name);
    msg.textContent = "Загружаю на Яндекс.Диск (" + name + ")…";
    const up = await fetch("/api/yandex/upload", { method: "POST", body: fd });
    const j = await up.json();
    if (!up.ok) throw new Error(j.detail || up.status);
    msg.textContent = "На Яндекс.Диске: " + (j.folder || "") + "/" + j.name;
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function renderOzPlacement() {
  const box = document.getElementById("ozPlacementTable");
  const likeEl = document.getElementById("ozPlacementLike");
  const rawEl = document.getElementById("ozPlacementRaw");
  const p = paneDates();
  const q = likeEl ? likeEl.value.trim() : "";
  const raw = rawEl ? rawEl.checked : false;
  const msg = statusEl();
  try {
    if (raw) {
      const data = await api("/ozon/placement-rows" + qs({
        date_from: p.date_from || undefined,
        date_to: p.date_to || undefined,
        article_like: q || undefined,
        articles: artsParam(ozPlacementArtsMenu),
        limit: 500,
      }));
      syncArtsMenu(ozPlacementArtsMenu, data);
      const rows = data.rows || [];
      if (!rows.length) {
        setStatus(emptyPeriodReason(data, "размещения Ozon",
          "Обновите размещение: «Обновить базу» → OZON API ▸ Размещение."));
      } else if (msg) msg.textContent = "Строк в базе: " + fmt(data.total || 0) +
        (rows.length < (data.total || 0) ? " (показаны первые " + fmt(rows.length) + " — меняйте период или поиск)" : "");
      pagedTable(box, colViewHeaders("oz-placement", ozPlacementRowHeaders), rows, data.totals, "#ozPlacementTablePager", colViewPinKeys("oz-placement"));
    } else {
      const data = await api("/ozon/placement-summary" + ozBySizeParam("oz-placement", qs({
        date_from: p.date_from || undefined,
        date_to: p.date_to || undefined,
        article_like: q || undefined,
        articles: artsParam(ozPlacementArtsMenu),
      })));
      syncArtsMenu(ozPlacementArtsMenu, data);
      const rows = data.rows || [];
      if (!rows.length && !data.count) {
        setStatus(emptyPeriodReason(data, "размещения Ozon",
          "Обновите размещение: «Обновить базу» → OZON API ▸ Размещение."));
      } else if (msg) msg.textContent = (ozBySize("oz-placement") ? "По размерам: " : "По товарам: ") + fmt(data.count || 0);
      pagedTable(box, colViewHeaders("oz-placement", ozPlacementSummaryHeaders), rows, data.totals, "#ozPlacementTablePager", colViewPinKeys("oz-placement"));
    }
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить размещение Ozon: ' + escapeHtml(err.message) + "</div>";
    setStatus("Ошибка: " + err.message, { error: true });
  }
}

function ozPlacementExportUrl() {
  const rawEl = document.getElementById("ozPlacementRaw");
  const likeEl = document.getElementById("ozPlacementLike");
  const raw = rawEl ? rawEl.checked : false;
  const q = likeEl ? likeEl.value.trim() : "";
  const p = paneDates();
  const path = raw ? "/api/export/ozon/placement-rows" : "/api/export/ozon/placement-summary";
  // режим группировки касается только свода; построчные данные всегда по карточкам
  const base = qs({
    date_from: p.date_from || undefined,
    date_to: p.date_to || undefined,
    article_like: q || undefined,
    articles: artsParam(ozPlacementArtsMenu),
  });
  const p2 = raw ? base : ozBySizeParam("oz-placement", base);
  const cp = colViewParam("oz-placement");
  return path + p2 + (cp ? (p2 ? "&" : "?") + cp : "");
}

async function downloadOzPlacementExcel() {
  const msg = statusEl();
  msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch(ozPlacementExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition"));
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Excel выгружен" + (count != null ? " · строк: " + fmt(count) : "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadOzPlacementToDisk() {
  const msg = statusEl();
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(ozPlacementExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const stamp = now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + "-" + pad(now.getHours()) + pad(now.getMinutes());
    const f = filters();
    const kind = (document.getElementById("ozPlacementRaw") || {}).checked ? "rows" : "summary";
    const name = "oz_placement_" + kind + "_" + (f.date_from || "na") + "_" + (f.date_to || "na") + "_" + stamp + ".xlsx";
    const fd = new FormData();
    fd.append("file", blob, name);
    msg.textContent = "Загружаю на Яндекс.Диск (" + name + ")…";
    const up = await fetch("/api/yandex/upload", { method: "POST", body: fd });
    const j = await up.json();
    if (!up.ok) throw new Error(j.detail || up.status);
    msg.textContent = "На Яндекс.Диске: " + (j.folder || "") + "/" + j.name;
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function renderOzCashflow() {
  const box = document.getElementById("ozCashflowTable");
  const p = paneDates();
  const msg = statusEl();
  try {
    const data = await api("/ozon/cashflow-rows" + qs({
      date_from: p.date_from || undefined,
      date_to: p.date_to || undefined,
    }));
    const rows = data.rows || [];
    if (!rows.length && !data.count) {
      setStatus(emptyPeriodReason(data, "движения средств Ozon",
        "Обновите: «Обновить базу» → OZON API ▸ Движение средств."));
    } else {
      let m = "Периодов: " + fmt(data.count || 0);
      if (data.received != null && data.received) {
        m += " · фактически получено: " + fmtMoney(data.received);
      }
      if (msg) msg.textContent = m;
    }
    pagedTable(box, colViewHeaders("oz-cashflow", ozCashflowHeaders), rows, data.totals, null, colViewPinKeys("oz-cashflow"));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить движение средств: ' + escapeHtml(err.message) + "</div>";
    setStatus("Ошибка: " + err.message, { error: true });
  }
}

const ozAccrualHeaders = [
  { k: "date", label: "Дата", render: cellFmts.text , tip: "День начисления из /v1/finance/accrual/by-day. Отчёт запрашивается по одному дню; в строке хранится дата операции."},
  { k: "bucket", label: "Корзина", render: cellFmts.tag , tip: "Тип начисления, разложенный при загрузке: sale — продажа, commission — комиссия, logistics — доставка, services — услуги/эквайринг, other — без привязки к товару."},
  { k: "sku", label: "SKU", render: cellFmts.text , tip: "SKU Ozon из позиции постинга или услуги. У корзины other (страховка, размещение и пр.) SKU пустой."},
  { k: "offer_id", label: "Артикул", render: cellFmts.text , tip: "Ваш артикул: Ozon его не отдаёт, он подставляется по SKU из загруженной детализации. Нет SKU в детализации — артикул пустой."},
  { k: "unit_number", label: "Постинг", render: cellFmts.text , tip: "Номер постинга (unit_number) из отчёта. У начислений без постинга (услуги, прочее) поле пустое."},
  { k: "type_id", label: "Тип", num: true, render: cellFmts.int , tip: "Код типа начисления Ozon: 0 — продажа, 69 — комиссия с продаж, далее коды услуг доставки, платных услуг и прочих начислений."},
  { k: "quantity", label: "Кол-во", num: true, render: cellFmts.int , tip: "Количество единиц, к которым относится начисление (из позиции постинга или услуги). У корзины other всегда 0."},
  { k: "amount", label: "Сумма", num: true, render: cellFmts.moneyCls , tip: "Начисленная сумма (accrued) со знаком: продажа — плюс, комиссия, логистика, услуги, прочее — минус. В итоге строки они складываются."},
  { k: "seller_price", label: "Цена", num: true, render: cellFmts.money , tip: "Цена продавца за штуку (seller_price) из позиции постинга. У корзин services и other — 0."},
  { k: "sale_price", label: "Цена покуп.", num: true, render: cellFmts.money , tip: "Цена покупателя за штуку (sale_price). У комиссии и логистики — цена той же позиции, у услуг и прочего — 0."},
  { k: "accrual_id", label: "ID начисления", render: cellFmts.text , tip: "accrual_id из отчёта Ozon. Входит в ключ идемпотентности вместе с датой, корзиной, типом и SKU: перезагрузка дня перезаписывает строки."},
];

async function renderOzAccrual() {
  const box = document.getElementById("ozAccrualTable");
  const p = paneDates();
  const msg = statusEl();
  try {
    const data = await api("/ozon/accrual-rows" + qs({
      date_from: p.date_from || undefined,
      date_to: p.date_to || undefined,
      articles: artsParam(ozAccrualArtsMenu),
    }));
    syncArtsMenu(ozAccrualArtsMenu, data);
    const rows = data.rows || [];
    if (!rows.length && !data.count) {
      setStatus(emptyPeriodReason(data, "начислений Ozon",
        "Обновите: «Обновить базу» → OZON API ▸ Начисления."));
    } else if (msg) {
      let m = "Строк: " + fmt(data.count || 0);
      const s = data.totals && data.totals.amount;
      if (s != null) m += " · итог: " + fmtMoney(s);
      msg.textContent = m;
    }
    pagedTable(box, colViewHeaders("oz-accrual", ozAccrualHeaders), rows, data.totals, "#ozAccrualTablePager", colViewPinKeys("oz-accrual"));
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить начисления: ' + escapeHtml(err.message) + "</div>";
    setStatus("Ошибка: " + err.message, { error: true });
  }
}

function ozAccrualExportUrl() {
  const p = paneDates();
  const q = qs({ date_from: p.date_from || undefined, date_to: p.date_to || undefined,
    articles: artsParam(ozAccrualArtsMenu) });
  const cp = colViewParam("oz-accrual");
  return "/api/export/ozon/accrual-rows" + q + (cp ? (q ? "&" : "?") + cp : "");
}

async function downloadOzAccrualExcel() {
  const msg = statusEl();
  msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch(ozAccrualExportUrl());
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition"));
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Excel выгружен" + (count != null ? " · строк: " + fmt(count) : "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

function wbLikeVal(id) {
  const el = document.getElementById(id);
  return el ? el.value.trim() : "";
}

function wbViewExportUrl() {
  const f = filters();
  const p = paneDates();
  switch (currentTab) {
    case "wb-cards":
      return "/api/export/wb/cards" + qs({ marketplace: "wb", like: wbLikeVal("wbCardsLike") || undefined,
        articles: artsParam(wbCardsArtsMenu) })
        + (colViewParam("wb-cards") ? "&" + colViewParam("wb-cards") : "");
    case "wb-stock": {
      const agg = document.getElementById("wbStockAgg");
      const q = qs({ marketplace: "wb", by_size: agg && agg.checked ? 0 : 1,
        articles: artsParam(wbStockArtsMenu) });
      const cp = colViewParam("wb-stock");
      return "/api/export/wb/stock" + q + (cp ? "&" + cp : "");
    }
    case "wb-funnel": {
      const q = qs({
        date_from: f.date_from || undefined,
        date_to: f.date_to || undefined,
        article_like: wbLikeVal("wbFunnelLike") || undefined,
        articles: artsParam(wbFunnelArtsMenu),
      });
      const cp = colViewParam("wb-funnel");
      return "/api/export/wb/funnel" + q + (cp ? "&" + cp : "");
    }
    case "wb-sales": {
      const q = qs({
        marketplace: "wb",
        date_from: p.date_from || undefined,
        date_to: p.date_to || undefined,
        article_like: wbLikeVal("wbSalesLike") || undefined,
        articles: artsParam(wbSalesArtsMenu),
      });
      const cp = colViewParam("wb-sales");
      return "/api/export/sales" + q + (cp ? "&" + cp : "");
    }
    case "wb-prices": {
      const q = qs({ article_like: wbLikeVal("wbPricesLike") || undefined,
        articles: artsParam(wbPricesArtsMenu) });
      const cp = colViewParam("wb-prices", null, "base");
      return "/api/export/wb/prices" + q + (cp ? "&" + cp : "");
    }
    case "wb-storage": {
      const q = qs({ article_like: wbLikeVal("wbStorageLike") || undefined,
        articles: artsParam(wbStorageArtsMenu) });
      const cp = colViewParam("wb-storage");
      return "/api/export/wb/storage" + q + (cp ? "&" + cp : "");
    }
    case "wb-detail":
      return wbDetailExportUrl();
    case "oz-cards":
      return "/api/export/wb/cards" + qs({ marketplace: "ozon", like: wbLikeVal("ozCardsLike") || undefined,
        articles: artsParam(ozCardsArtsMenu) })
        + (colViewParam("oz-cards") ? "&" + colViewParam("oz-cards") : "");
    case "oz-stock": {
      const agg = document.getElementById("ozStockAgg");
      const q = qs({ marketplace: "ozon", by_size: agg && agg.checked ? 0 : 1,
        articles: artsParam(ozStockArtsMenu) });
      const cp = colViewParam("oz-stock");
      return "/api/export/wb/stock" + q + (cp ? "&" + cp : "");
    }
    case "oz-prices": {
      const q = qs({ marketplace: "ozon", article_like: wbLikeVal("ozPricesLike") || undefined,
        articles: artsParam(ozPricesArtsMenu) });
      const cp = colViewParam("oz-prices", null, "base");
      return "/api/export/wb/prices" + q + (cp ? "&" + cp : "");
    }
    case "oz-realization": {
      const q = qs({
        marketplace: "ozon",
        date_from: p.date_from || undefined,
        date_to: p.date_to || undefined,
        article_like: wbLikeVal("ozRealLike") || undefined,
        articles: artsParam(ozRealArtsMenu),
      });
      const cp = colViewParam("oz-realization");
      return "/api/export/sales" + q + (cp ? "&" + cp : "");
    }
    default:
      return "";
  }
}

async function downloadViewExcel() {
  const msg = document.querySelector(WB_VIEW_MSG[currentTab] || "");
  const url = wbViewExportUrl();
  if (!url || !msg) return;
  msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition")) || (currentTab + ".xlsx");
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Excel выгружен" + (count != null ? " · строк: " + fmt(count) : "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadViewToDisk() {
  const msg = document.querySelector(WB_VIEW_MSG[currentTab] || "");
  const url = wbViewExportUrl();
  if (!url || !msg) return;
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const stamp = now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + "-" + pad(now.getHours()) + pad(now.getMinutes());
    const f = filters();
    const p = paneDates();
    const mp = currentTab.startsWith("oz-") ? "oz" : "wb";
    const kind = currentTab.replace(/^(wb|oz)-/, "");
    const name = mp + "_" + kind + "_" + (p.date_from || f.date_from || "na") + "_" + (p.date_to || f.date_to || "na") + "_" + stamp + ".xlsx";
    const fd = new FormData();
    fd.append("file", blob, name);
    msg.textContent = "Загружаю на Яндекс.Диск (" + name + ")…";
    const up = await fetch("/api/yandex/upload", { method: "POST", body: fd });
    const j = await up.json();
    if (!up.ok) throw new Error(j.detail || up.status);
    msg.textContent = "На Яндекс.Диске: " + (j.folder || "") + "/" + j.name;
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadCardFiles(files, name) {
  if (!files || !files.length) return;
  const ids = cardIds(name);
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  const msg = document.querySelector(ids.msgExcel);
  msg.textContent = "Загружаю " + files.length + " файл(ов)…";
  try {
    const resp = await fetch("/api/import/cards?marketplace=" + ids.mp, { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || resp.status);
    let m = "Карточек: " + fmt(data.imported) + ", в каталог: " + fmt(data.products);
    if (data.total != null && data.total !== data.imported) m += " (строк: " + fmt(data.total) + ")";
    if (data.errors && data.errors.length) m += "; с ошибками: " + fmt(data.errors.length);
    msg.textContent = m;
    const input = document.getElementById(ids.prefix + "File");
    if (input) input.value = "";
    pullsCache = null;
    updateLastPull(name);
    await renderCards(name);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadDetailFiles(files) {
  if (!files || !files.length) return;
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  const msg = statusEl();
  msg.textContent = "Загружаю " + files.length + " файл(ов)…";
  try {
    const resp = await fetch("/api/wb/detail-upload", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || resp.status);
    let m = "Детализация: строк " + fmt(data.rows || 0);
    if (data.imported != null) m += ", записано в БД: " + fmt(data.imported);
    if (data.errors && data.errors.length) m += "; с ошибками: " + fmt(data.errors.length);
    msg.textContent = m;
    const input = document.getElementById("wbDetailFile");
    if (input) input.value = "";
    pullsCache = null;
    updateLastPull("wb-detail");
    if (currentTab === "wb-detail") await renderWbDetail();
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

function initDetailUpload() {
  const file = document.getElementById("wbDetailFile");
  const drop = document.getElementById("wbDetailDrop");
  const rawEl = document.getElementById("wbDetailRaw");
  if (file) file.addEventListener("change", () => busyRun(() => uploadDetailFiles(file.files)));
  if (rawEl) rawEl.addEventListener("change", () => loadTab("wb-detail"));
  if (drop) {
    drop.addEventListener("click", () => { if (file) file.click(); });
    drop.addEventListener("dragover", (e) => {
      e.preventDefault();
      drop.classList.add("over");
    });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      drop.classList.remove("over");
      if (e.dataTransfer && e.dataTransfer.files) busyRun(() => uploadDetailFiles(e.dataTransfer.files));
    });
  }
}

async function uploadProductsFiles(files) {
  if (!files || !files.length) return;
  const fd = new FormData();
  fd.append("file", files[0]);
  const msg = statusEl();
  msg.textContent = "Загружаю " + files[0].name + "…";
  try {
    const resp = await fetch("/api/import/products", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || resp.status);
    let m = "Товаров: строк " + fmt(data.imported || data.rows || 0);
    if (data.total != null && Number(data.total) !== Number(data.imported)) m += " из " + fmt(data.total);
    if (data.errors && data.errors.length) m += "; с ошибками: " + fmt(data.errors.length);
    msg.textContent = m;
    const input = document.getElementById("productsFile");
    if (input) input.value = "";
    pullsCache = null;
    updateLastPull("products");
    if (currentTab === "products") await renderProducts();
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadNetCostFiles(files) {
  if (!files || !files.length) return;
  const fd = new FormData();
  fd.append("file", files[0]);
  const msg = statusEl();
  msg.textContent = "Загружаю " + files[0].name + "…";
  try {
    const resp = await fetch("/api/import/net-cost", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || resp.status);
    let m = "Себестоимость: строк " + fmt(data.imported || data.rows || 0);
    if (data.total != null && Number(data.total) !== Number(data.imported)) m += " из " + fmt(data.total);
    if (data.errors && data.errors.length) m += "; с ошибками: " + fmt(data.errors.length);
    msg.textContent = m;
    const input = document.getElementById("netCostFile");
    if (input) input.value = "";
    pullsCache = null;
    updateLastPull("products");
    if (currentTab === "products") await renderProducts();
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

function initProductsUpload() {
  const file = document.getElementById("productsFile");
  const drop = document.getElementById("productsDrop");
  if (file) file.addEventListener("change", () => busyRun(() => uploadProductsFiles(file.files)));
  if (drop) {
    drop.addEventListener("click", () => { if (file) file.click(); });
    drop.addEventListener("dragover", (e) => {
      e.preventDefault();
      drop.classList.add("over");
    });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      drop.classList.remove("over");
      if (e.dataTransfer && e.dataTransfer.files) busyRun(() => uploadProductsFiles(e.dataTransfer.files));
    });
  }
}

function initNetCostUpload() {
  const file = document.getElementById("netCostFile");
  const drop = document.getElementById("netCostDrop");
  if (file) file.addEventListener("change", () => busyRun(() => uploadNetCostFiles(file.files)));
  if (drop) {
    drop.addEventListener("click", () => { if (file) file.click(); });
    drop.addEventListener("dragover", (e) => {
      e.preventDefault();
      drop.classList.add("over");
    });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      drop.classList.remove("over");
      if (e.dataTransfer && e.dataTransfer.files) busyRun(() => uploadNetCostFiles(e.dataTransfer.files));
    });
  }
}

function initCardsUpload() {
  ["wb-cards", "oz-cards"].forEach((name) => {
    const ids = cardIds(name);
    const file = document.getElementById(ids.prefix + "File");
    const btn = document.getElementById(ids.prefix + "Import");
    const drop = document.getElementById(ids.prefix + "Drop");
    const likeEl = document.getElementById(ids.prefix + "Like");
    if (btn && file) btn.addEventListener("click", () => uploadCardFiles(file.files, name));
    if (file) file.addEventListener("change", () => busyRun(() => uploadCardFiles(file.files, name)));
    if (likeEl) onTabInput(ids.prefix + "Like", name, () => renderCards(name));
    if (drop) {
      drop.addEventListener("click", () => { if (file) file.click(); });
      drop.addEventListener("dragover", (e) => {
        e.preventDefault();
        drop.classList.add("over");
      });
      drop.addEventListener("dragleave", () => drop.classList.remove("over"));
      drop.addEventListener("drop", (e) => {
        e.preventDefault();
        drop.classList.remove("over");
        uploadCardFiles(e.dataTransfer.files, name);
      });
    }
  });
}

function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

const REFRESH_STATUS = {
  running: "выполняется",
  queued: "в очереди",
  done: "завершено",
};
const STEP_STATUS = {
  pending: "—", running: "выполняется…", ok: "ок", failed: "ошибка",
};
// Статус связки в «Массовых действиях» (шапка группы кабинетов).
const CAB_STATUS = { pending: "ожидание", running: "идёт", done: "готово", failed: "ошибка" };

let refreshPoll = null;
let refreshJobs = [];   // [{api, jobId, rejected, msg, state, done}]
let refreshCabId = null;      // кабинет, который обновляет модалка (иначе активный)
let refreshAllMode = false;   // «Обновить всё» (все кабинеты, /api/refresh-all)
let batchMode = false;        // «Массовые действия» — прогон разных действий по связкам
let batchViewOnly = false;    // модалка показывает историю прогона, а не живой опрос
let cabState = { companies: [], current: null, user: null };
const CABINET_COOKIE = "agent_cabinet";

async function loadCabinets() {
  try {
    cabState = await api("/cabinets");
  } catch (err) {
    return;
  }
  // Автопилот цен идёт по маркетплейсу активной связки: связка
  // (фирма × маркетплейс) закреплена за одним маркетплейсом, поэтому у
  // Ozon-связки автоматически выбрана кнопка Ozon, у WB — WB.
  const activeLink = cabState.current || cabLinkActive();
  const cabMp = activeLink && activeLink.marketplace;
  if (cabMp === "ozon") setPricingMp("oz");
  else if (cabMp === "wb") setPricingMp("wb");

  const label = $("#cabBtnLabel");
  if (label) {
    // current может не прийти (нет активной связки) — берём из списка активную.
    const cur = cabState.current || cabLinkActive();
    const who = (cabState.user && cabState.user.display_name)
      || shortUserName(cabState.user) || "";
    const mp = cur && cur.marketplace;
    const mpShort = mp ? (MP_SHORT[mp] || MP_LABELS[mp] || mp) : "";
    // Трёхсоставная подпись: пользователь * фирма * маркетплейс.
    const parts = [escapeHtml(who)];
    if (cur && cur.company_name) parts.push(escapeHtml(cur.company_name));
    label.innerHTML = parts.join(" * ") +
      (mpShort ? ' <span class="cab-btn-mp">' + escapeHtml(mpShort) + "</span>" : "");
    label.title = (cur && cur.owner) || who;
  }
  renderCabinets();
  fillMainCabinet();
  fillReplenishCabinet();
  updateMpNav();
  syncPricingMpUi();
  updateCabPricingControls();
  if (cabSyncPricingOn()) await ensurePricingSettings();
}

// Локальный выбор связки в «Потребности» (не меняет активную связку шапки).
function fillReplenishCabinet() {
  const el = $("#replenishCabinet");
  if (!el) return;
  const prev = el.value;
  let h = '<option value="">Активная (из шапки)</option>';
  for (const comp of (cabState.companies || [])) {
    const links = comp.links || [];
    if (!links.length) continue;
    h += '<optgroup label="' + escapeHtml(comp.name || "Без фирмы") + '">';
    for (const lk of links) {
      h += '<option value="' + lk.id + '">' +
        escapeHtml(lk.owner || lk.name || "") + "</option>";
    }
    h += "</optgroup>";
  }
  el.innerHTML = h;
  if (prev && el.querySelector('option[value="' + prev + '"]')) el.value = prev;
  if (el._menuSync) el._menuSync();
  syncReplenishView();
}

function fillMainCabinet() {
  const el = $("#cabMainSelect");
  if (!el) return;
  const cur = (cabState.main != null ? cabState.main
    : (cabState.user && cabState.user.main_cabinet_id)) || "";
  let h = '<option value="">Нет (не следовать)</option>';
  for (const comp of (cabState.companies || [])) {
    const links = comp.links || [];
    if (!links.length) continue;
    h += '<optgroup label="' + escapeHtml(comp.name || "Без фирмы") + '">';
    for (const lk of links) {
      // owner уже включает маркетплейс («Фирма · WB») — не дублируем его.
      h += '<option value="' + lk.id + '">' +
        escapeHtml(lk.owner || lk.name || "") + "</option>";
    }
    h += "</optgroup>";
  }
  el.innerHTML = h;
  const want = String(cur || "");
  if (want && el.querySelector('option[value="' + want + '"]')) el.value = want;
  else el.value = "";
  if (el._menuSync) el._menuSync();
}

function shortUserName(u) {
  const n = (u && u.display_name) || "";
  return n.split(" ")[0] || (u && u.username) || "…";
}

function cabLinkActive() {
  for (const comp of (cabState.companies || [])) {
    for (const lk of (comp.links || [])) if (lk.active) return lk;
  }
  return null;
}

// Показываем меню WB API / OZON API только если у активной связки есть
// соответствующий маркетплейс («Обзор», «Наш склад», «Прибыльность» всегда).
function updateMpNav() {
  const mp = cabState && cabState.current ? cabState.current.marketplace : null;
  const set = (sel, force) => {
    const el = $(sel);
    if (el) el.style.display = (mp && mp !== force) ? "none" : "";
  };
  set("#wbDropdown", "wb");
  set("#ozDropdown", "ozon");
}

function cabLinksByMp(mp) {
  const out = [];
  for (const comp of (cabState.companies || [])) {
    for (const lk of (comp.links || [])) {
      if (lk.marketplace === mp) out.push(lk);
    }
  }
  return out;
}

function renderCabinets() {
  const userBox = $("#cabUser");
  if (userBox) userBox.textContent = (cabState.user && cabState.user.display_name) || "";
  const box = $("#cabList");
  if (!box) return;
  const companies = cabState.companies || [];
  let total = 0;
  for (const comp of companies) total += (comp.links || []).length;
  if (!total) {
    box.innerHTML = '<div class="empty">Связок нет</div>';
    return;
  }
  // Мусор в выборе сравнения (удалённые связки) чистим при каждой загрузке.
  cabPruneCompareLinks();
  const chosen = cabCompareLinks();
  const linked = cabCompareOn();
  const hideNoKeys = cabHideNoKeys();
  // Активную связку показываем всегда, даже если она без ключей и их прячем.
  const visible = (c) => !hideNoKeys || c.has_keys || c.active;
  let eligible = 0;
  for (const comp of companies) {
    for (const c of (comp.links || [])) if (visible(c)) eligible++;
  }
  if (!eligible) {
    box.innerHTML = '<div class="empty">Все связки без ключей скрыты</div>';
    return;
  }
  let h = "";
  for (const comp of companies) {
    const links = (comp.links || []).filter(visible);
    if (!links.length) continue;
    h += '<div class="cab-group">' +
      '<div class="cab-group-name">' + escapeHtml(comp.name || "Без фирмы") + "</div>";
    for (const c of links) {
      const on = chosen.includes(c.id);
      const mp = MP_LABELS[c.marketplace] || c.marketplace || "";
      const mps = '<span class="cab-mp' + (c.has_keys ? "" : " off") + '" title="' +
        (c.has_keys ? "" : "ключи не заданы") + '">' + escapeHtml(mp) + "</span>";
      const cmpBox = linked
        ? '<label class="cab-compare" title="Включить в сравнение (' + escapeHtml(mp) + ')">' +
          '<input type="checkbox" data-compare="' + c.id + '"' + (on ? " checked" : "") + "></label>"
        : "";
      h += '<div class="cab-item' + (c.active ? " active" : "") + '" data-cab="' + c.id + '">' +
        '<div class="row1"><span class="name">' + escapeHtml(c.owner || c.name) + "</span>" +
        (c.active ? '<span class="cab-active-badge">активна</span>' : "") +
        '<span class="mps">' + mps + cmpBox + "</span>" +
        '<button class="refresh-one" title="Обновить связку" data-refresh="' + c.id + '">&#8635;</button>' +
        '<button class="cab-edit" title="Ключи и настройки связки" data-cab-edit="' + c.id + '">&#9881;</button>' +
        "</div></div>";
    }
    h += "</div>";
  }
  if (linked && eligible < 2) {
    h += '<div class="cab-note">Отметьте не менее двух связок одного маркетплейса — ' +
      'без этого сравнение продаж не запускается.</div>';
  }
  box.innerHTML = h;
  const act = box.querySelector(".cab-item.active");
  const drawer = $("#cabDrawer");
  if (act && drawer && !drawer.classList.contains("hidden")) {
    act.scrollIntoView({ block: "nearest" });
  }
}

function openCabinets() {
  $("#cabDrawer").classList.remove("hidden");
  $("#cabDrawerOverlay").classList.remove("hidden");
  loadCabinets();
  loadSystemSize(false);
  // «Ссылки и хранилища» свёрнуты: грузим только если блок раскрыт и данных ещё нет.
  const storage = $("#cabStorage");
  if (storage && storage.open && !cabStorageData) loadStorageSettings(false);
}

function closeCabinets() {
  closeCabEditor();
  $("#cabDrawer").classList.add("hidden");
  $("#cabDrawerOverlay").classList.add("hidden");
}

// Человекочитаемый размер: МБ, а от гигабайта — ГБ.
function fmtMb(mb) {
  const v = Number(mb) || 0;
  return v >= 1024 ? (v / 1024).toFixed(2) + " ГБ" : v.toFixed(1) + " МБ";
}

// Строки «Размер проекта / Размер базы» в шторке «Личные кабинеты».
// refresh=true (кнопка ⟳) обходит серверный кэш.
let _sysSizeBusy = false;
async function loadSystemSize(refresh) {
  const proj = $("#cabSizeProject");
  const dbb = $("#cabSizeDb");
  if (!proj || _sysSizeBusy) return;
  _sysSizeBusy = true;
  try {
    const d = await api("/system/size" + (refresh ? "?refresh=1" : ""));
    proj.textContent = fmtMb(d.project_mb);
    proj.title = d.project_path || "";
    dbb.textContent = fmtMb(d.db_mb);
    const block = $("#cabSizeBlock");
    if (block) block.title = "Проверено: " + (d.checked_at || "—");
    const btn = $("#cabSizeRefresh");
    if (btn) btn.classList.remove("hidden");
    const box = $("#cabSizeSchemas");
    const det = $("#cabSizeDetails");
    if (box && det && d.db_schemas && d.db_schemas.length) {
      box.innerHTML = d.db_schemas.map((s) =>
        '<div class="cab-size-sch"><span>' + escapeHtml(s.schema) + "</span><b>"
        + fmtMb(s.mb) + "</b></div>").join("");
      det.classList.remove("hidden");
    }
  } catch (err) {
    proj.textContent = "недоступно";
    dbb.textContent = "недоступно";
  } finally {
    _sysSizeBusy = false;
  }
}

// ── Ссылки и хранилища проекта (T-80) ────────────────────────────────────────
// Пути фото/аналитики/отчётов и ссылки правятся прямо в шторке; сервер хранит
// переопределения в app_settings('project'), сервисы читают их через
// storage_settings. Значения из config/.env остаются дефолтами для «Сбросить».
let cabStorageData = null;
let cabStorageEdit = null; // {kind: "root"|"company"|"link", id}
let cabStorageBusy = false;

const CAB_STORAGE_ROOT_ORDER = ["photos_root", "analytics_root", "products_file", "reports_folder", "stock_root"];

function cabStorageMsg(text, isError) {
  const el = $("#cabStorageMsg");
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("err", !!isError);
}

function cabStorageStatus(ok, isFile) {
  return ok
    ? '<span class="cab-storage-ok" title="' + (isFile ? "Файл доступен" : "Папка доступна") + '">✓</span>'
    : '<span class="cab-storage-bad" title="' + (isFile ? "Файл не найден" : "Папка не найдена") + '">✗</span>';
}

function cabStorageWhen(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d.getTime()) ? String(iso) : d.toLocaleString("ru-RU");
}

function cabStorageSize(bytes) {
  const n = Number(bytes) || 0;
  if (n <= 0) return "";
  if (n < 1024) return n + " Б";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " КБ";
  return (n / (1024 * 1024)).toFixed(1) + " МБ";
}

async function storagePut(payload) {
  const d = await apiPut("/settings/storage", payload);
  cabStorageData = d;
  cabStorageEdit = null;
  renderStorageSettings();
  return d;
}

async function storageDelete(path) {
  const resp = await fetch("/api" + path, { method: "DELETE" });
  if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
  return resp.json();
}

async function cabStorageRun(fn) {
  cabStorageMsg("");
  try {
    await fn();
  } catch (err) {
    cabStorageMsg("Ошибка: " + apiErrorMessage(err), true);
  }
}

async function loadStorageSettings(refresh) {
  const box = $("#cabStorageRoots");
  if (!box || cabStorageBusy) return;
  cabStorageBusy = true;
  try {
    cabStorageData = await api("/settings/storage");
    if (refresh) cabStorageEdit = null;
    renderStorageSettings();
  } catch (err) {
    cabStorageMsg("Ошибка: " + apiErrorMessage(err), true);
  } finally {
    cabStorageBusy = false;
  }
}

function renderStorageSettings() {
  const data = cabStorageData;
  if (!data) return;
  const edit = cabStorageEdit || {};
  const rootsBox = $("#cabStorageRoots");
  const compBox = $("#cabStorageCompanies");
  const linksBox = $("#cabStorageLinks");
  if (!rootsBox || !compBox || !linksBox) return;

  const customCount = CAB_STORAGE_ROOT_ORDER.filter(
    (key) => data.roots && data.roots[key] && data.roots[key].custom
  ).length + (data.links || []).filter((l) => !l.builtin).length;
  const countEl = $("#cabStorageCount");
  if (countEl) countEl.textContent = customCount ? customCount + " изм." : "";

  // Корни хранилищ.
  let h = "";
  for (const key of CAB_STORAGE_ROOT_ORDER) {
    const row = (data.roots || {})[key];
    if (!row) continue;
    if (edit.kind === "root" && edit.id === key) {
      h += '<div class="cab-storage-row editing">' +
        '<div class="cab-storage-main">' +
          '<div class="cab-storage-title">' + escapeHtml(row.title) + "</div>" +
          '<input class="cab-storage-input" id="cabStorageRootInput" value="' +
            escapeHtml(row.value) + '" spellcheck="false">' +
        "</div>" +
        '<div class="cab-storage-actions">' +
          '<button type="button" class="cab-storage-act primary" data-storage-save="' +
            escapeHtml(key) + '">Сохранить</button>' +
          '<button type="button" class="cab-storage-act" data-storage-cancel="1">Отмена</button>' +
        "</div></div>";
      continue;
    }
    const isDisk = row.kind === "yandex";
    const isFile = row.kind === "file";
    const isStockRoot = row.kind === "stock_root";
    let open = "";
    if (isDisk) {
      open = '<a class="cab-storage-act" href="' + escapeHtml(row.url || "") +
        '" target="_blank" rel="noopener noreferrer">Открыть</a>';
    } else {
      const target = isFile ? (row.folder || row.value) : row.value;
      open = '<button type="button" class="cab-storage-act" data-storage-open="' +
        escapeHtml(target) + '" title="Открыть папку в проводнике"' +
        (row.exists ? "" : " disabled") + ">Открыть</button>";
    }
    // T-82: у файла каталога — когда изменён, сколько весит и когда последний
    // раз синхронизировался с каталогом (плюс кнопка ручной синхронизации).
    let meta = "";
    let syncBtn = "";
    if (isFile) {
      const st = data.products_sync || {};
      const bits = [];
      if (row.mtime) bits.push("изменён " + cabStorageWhen(row.mtime));
      if (row.size) bits.push(cabStorageSize(row.size));
      if (st.synced_at) {
        bits.push("синхронизирован " + cabStorageWhen(st.synced_at) +
          (st.rows ? " (" + fmt(st.rows) + " строк)" : ""));
      } else {
        bits.push("синхронизация ещё не выполнялась");
      }
      meta = '<div class="cab-storage-val cab-storage-meta">' + escapeHtml(bits.join(" · ")) + "</div>";
      if (st.error) {
        meta += '<div class="cab-storage-val cab-storage-err">' + escapeHtml(st.error) + "</div>";
      }
      syncBtn = '<button type="button" class="cab-storage-act primary" data-products-sync="1"' +
        (st.running ? " disabled" : "") + ">Обновить каталог из файла</button>";
    } else if (isStockRoot) {
      const bits = [];
      bits.push(row.stock_file_exists ? "файл ОСТАТКИ.xlsx найден" : "файл ОСТАТКИ.xlsx не найден");
      if (row.mtime) bits.push("изменён " + cabStorageWhen(row.mtime));
      if (row.size) bits.push(cabStorageSize(row.size));
      meta = '<div class="cab-storage-val cab-storage-meta">' + escapeHtml(bits.join(" · ")) + "</div>";
      if (row.stock_file) {
        meta += '<div class="cab-storage-val cab-storage-meta" title="' + escapeHtml(row.stock_file) + '">' +
          escapeHtml(row.stock_file) + "</div>";
      }
    }
    h += '<div class="cab-storage-row">' +
      '<div class="cab-storage-main">' +
        '<div class="cab-storage-title">' + escapeHtml(row.title) + " " +
          (isDisk ? "" : cabStorageStatus(isStockRoot ? !!row.stock_file_exists : row.exists, isFile)) + "</div>" +
        '<div class="cab-storage-val" title="' + escapeHtml(row.value) + '">' +
          escapeHtml(row.value) + "</div>" +
        meta +
      "</div>" +
      '<div class="cab-storage-actions">' +
        syncBtn +
        '<button type="button" class="cab-storage-act" data-storage-edit="' + escapeHtml(key) +
          '">Изменить</button>' +
        open +
        (row.custom
          ? '<button type="button" class="cab-storage-act danger" data-storage-reset="' +
            escapeHtml(key) + '" title="Вернуть значение по умолчанию">Сбросить</button>'
          : "") +
      "</div></div>";
  }
  rootsBox.innerHTML = h;

  // Папки фирм внутри корня аналитики.
  const companies = data.companies || [];
  h = "";
  for (const c of companies) {
    if (edit.kind === "company" && edit.id === c.id) {
      h += '<div class="cab-storage-row editing">' +
        '<div class="cab-storage-main">' +
          '<div class="cab-storage-title">' + escapeHtml(c.name) + "</div>" +
          '<input class="cab-storage-input" id="cabStorageCompanyInput" value="' +
            escapeHtml(c.analytics_dir || "") +
            '" placeholder="ООО ФИРМА\\AGENT MARKET\\АНАЛИТИКА" spellcheck="false">' +
        "</div>" +
        '<div class="cab-storage-actions">' +
          '<button type="button" class="cab-storage-act primary" data-company-save="' +
            c.id + '">Сохранить</button>' +
          '<button type="button" class="cab-storage-act" data-company-cancel="1">Отмена</button>' +
        "</div></div>";
      continue;
    }
    const path = c.path || "";
    h += '<div class="cab-storage-row">' +
      '<div class="cab-storage-main">' +
        '<div class="cab-storage-title">' + escapeHtml(c.name) + " " +
          (path ? cabStorageStatus(c.exists) : "") + "</div>" +
        '<div class="cab-storage-val' + (path ? "" : " muted") + '">' +
          escapeHtml(path || "папка не настроена") + "</div>" +
      "</div>" +
      '<div class="cab-storage-actions">' +
        '<button type="button" class="cab-storage-act" data-company-edit="' + c.id +
          '">Изменить</button>' +
        (c.exists
          ? '<button type="button" class="cab-storage-act" data-storage-open="' +
            escapeHtml(path) + '">Открыть</button>'
          : "") +
      "</div></div>";
  }
  if (h) h = '<div class="cab-storage-sub">Папки фирм</div>' + h;
  compBox.innerHTML = h;

  // Ссылки: встроенные (GitHub, приложение, облака) и свои.
  const links = data.links || [];
  h = "";
  for (const l of links) {
    if (edit.kind === "link" && edit.id === l.id) {
      h += '<div class="cab-storage-row editing">' +
        '<div class="cab-storage-main">' +
          '<input class="cab-storage-input" id="cabStorageLinkTitle" value="' +
            escapeHtml(l.title) + '" placeholder="Название" spellcheck="false">' +
          '<input class="cab-storage-input" id="cabStorageLinkUrl" value="' +
            escapeHtml(l.url) + '" placeholder="https://…" spellcheck="false">' +
        "</div>" +
        '<div class="cab-storage-actions">' +
          '<button type="button" class="cab-storage-act primary" data-link-save="' +
            escapeHtml(l.id) + '">Сохранить</button>' +
          '<button type="button" class="cab-storage-act" data-link-cancel="1">Отмена</button>' +
        "</div></div>";
      continue;
    }
    h += '<div class="cab-storage-row">' +
      '<div class="cab-storage-main">' +
        '<a class="cab-storage-link" href="' + escapeHtml(l.url) +
          '" target="_blank" rel="noopener noreferrer">' + escapeHtml(l.title) + "</a>" +
        '<div class="cab-storage-val cab-storage-url">' + escapeHtml(l.url) + "</div>" +
      "</div>" +
      '<div class="cab-storage-actions">' +
        '<button type="button" class="cab-storage-act" data-link-edit="' +
          escapeHtml(l.id) + '">Изменить</button>' +
        '<button type="button" class="cab-storage-act danger" data-link-del="' +
          escapeHtml(l.id) + '">Удалить</button>' +
      "</div></div>";
  }
  if (edit.kind === "link" && !edit.id) {
    h += '<div class="cab-storage-row editing">' +
      '<div class="cab-storage-main">' +
        '<input class="cab-storage-input" id="cabStorageLinkTitle" value="" ' +
          'placeholder="Название" spellcheck="false">' +
        '<input class="cab-storage-input" id="cabStorageLinkUrl" value="" ' +
          'placeholder="https://…" spellcheck="false">' +
      "</div>" +
      '<div class="cab-storage-actions">' +
        '<button type="button" class="cab-storage-act primary" data-link-save="">Добавить</button>' +
        '<button type="button" class="cab-storage-act" data-link-cancel="1">Отмена</button>' +
      "</div></div>";
  }
  linksBox.innerHTML = h;
}

function cabStorageEditLink(links, id, title, url) {
  const out = (links || []).map((l) => ({ ...l }));
  if (!id) {
    out.push({ title, url });
    return out;
  }
  const found = out.find((l) => l.id === id);
  if (found) {
    found.title = title;
    found.url = url;
  }
  return out;
}

async function saveStorageLink(id) {
  const titleEl = $("#cabStorageLinkTitle");
  const urlEl = $("#cabStorageLinkUrl");
  const title = titleEl ? titleEl.value.trim() : "";
  const url = urlEl ? urlEl.value.trim() : "";
  if (!title || !url) throw new Error("Укажите название и адрес ссылки");
  const links = cabStorageEditLink((cabStorageData && cabStorageData.links) || [], id, title, url);
  await storagePut({ links });
  cabStorageMsg(id ? "Ссылка сохранена" : "Ссылка добавлена");
}

function initCabStorage() {
  const box = $("#cabStorage");
  if (!box) return;
  box.addEventListener("click", (e) => {
    const find = (attr) => e.target.closest("[" + attr + "]");
    const editRoot = find("data-storage-edit");
    if (editRoot) {
      cabStorageEdit = { kind: "root", id: editRoot.dataset.storageEdit };
      renderStorageSettings();
      return;
    }
    const companyEdit = find("data-company-edit");
    if (companyEdit) {
      cabStorageEdit = { kind: "company", id: Number(companyEdit.dataset.companyEdit) };
      renderStorageSettings();
      return;
    }
    const linkEdit = find("data-link-edit");
    if (linkEdit) {
      cabStorageEdit = { kind: "link", id: linkEdit.dataset.linkEdit };
      renderStorageSettings();
      return;
    }
    if (find("data-storage-cancel") || find("data-company-cancel") || find("data-link-cancel")) {
      cabStorageEdit = null;
      renderStorageSettings();
      return;
    }
    const saveRoot = find("data-storage-save");
    if (saveRoot) {
      const key = saveRoot.dataset.storageSave;
      const inp = $("#cabStorageRootInput");
      cabStorageRun(async () => {
        await storagePut({ [key]: inp ? inp.value.trim() : "" });
        cabStorageMsg("Сохранено");
      });
      return;
    }
    const saveCompany = find("data-company-save");
    if (saveCompany) {
      const id = Number(saveCompany.dataset.companySave);
      const inp = $("#cabStorageCompanyInput");
      cabStorageRun(async () => {
        const d = await apiPut("/settings/storage/company/" + id,
          { analytics_dir: inp ? inp.value.trim() : "" });
        cabStorageData = d;
        cabStorageEdit = null;
        renderStorageSettings();
        cabStorageMsg("Папка фирмы сохранена");
      });
      return;
    }
    const saveLink = find("data-link-save");
    if (saveLink) {
      cabStorageRun(() => saveStorageLink(saveLink.dataset.linkSave || ""));
      return;
    }
    const syncProducts = find("data-products-sync");
    if (syncProducts) {
      cabStorageRun(async () => {
        syncProducts.disabled = true;
        cabStorageMsg("Читаю products.xlsx и обновляю каталог…");
        const d = await apiPost("/settings/storage/products-sync", {});
        cabStorageData = d;
        renderStorageSettings();
        const st = (d && d.products_sync) || {};
        if (st.error) {
          cabStorageMsg("Ошибка: " + st.error, true);
        } else {
          cabStorageMsg("Каталог обновлён: строк " + fmt(st.rows || 0) +
            ", записано " + fmt(st.updated || 0) + ".");
        }
      });
      return;
    }
    const reset = find("data-storage-reset");
    if (reset) {
      const key = reset.dataset.storageReset;
      cabStorageRun(async () => {
        cabStorageData = await storageDelete("/settings/storage/" + encodeURIComponent(key));
        cabStorageEdit = null;
        renderStorageSettings();
        cabStorageMsg("Значение сброшено");
      });
      return;
    }
    const del = find("data-link-del");
    if (del) {
      const id = del.dataset.linkDel;
      cabStorageRun(async () => {
        const links = ((cabStorageData && cabStorageData.links) || [])
          .filter((l) => l.id !== id);
        await storagePut({ links });
        cabStorageMsg("Ссылка удалена");
      });
      return;
    }
    const open = find("data-storage-open");
    if (open) {
      cabStorageRun(async () => {
        await apiPost("/system/reveal", { path: open.dataset.storageOpen });
      });
    }
  });
  box.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.closest("input")) return;
    const row = e.target.closest(".cab-storage-row");
    const btn = row && row.querySelector("button.primary");
    if (btn) {
      e.preventDefault();
      btn.click();
    }
  });
  const refresh = $("#cabStorageRefresh");
  if (refresh) refresh.addEventListener("click", () => loadStorageSettings(true));
  // Ленивая загрузка: первый разворот «селектора» тянет настройки с сервера.
  box.addEventListener("toggle", () => {
    if (box.open && !cabStorageData) loadStorageSettings(false);
  });
  const add = $("#cabLinkAdd");
  if (add) add.addEventListener("click", () => {
    cabStorageEdit = { kind: "link", id: "" };
    renderStorageSettings();
    const inp = $("#cabStorageLinkTitle");
    if (inp) inp.focus();
  });
}

async function selectCabinet(id) {
  try {
    await apiPost("/cabinet/select", { id });
    document.cookie = CABINET_COOKIE + "=" + id +
      "; path=/; max-age=31536000; samesite=lax";
    closeCabinets();
    await loadCabinets();
    pullsCache = null;
    if (cabSyncPricingOn()) {
      const newId = cabState.current && cabState.current.id;
      if (newId != null) {
        delete _pricingSettingsByCab[newId];
        await ensurePricingSettings();
      }
    }
    const mp = cabState.current && cabState.current.marketplace;
    const wbPage = mp && mp !== "wb" && currentTab.indexOf("wb-") === 0;
    const ozPage = mp && mp !== "ozon" && currentTab.indexOf("oz-") === 0;
    loadTab((wbPage || ozPage) ? "dashboard" : currentTab);
  } catch (err) {
    alert("Не удалось переключить кабинет: " + err.message);
  }
}

// ---- Настройки связки (ключи API и параметры) --------------------------
let cabEditorId = null;
let cabEditorData = null;

function cabEditorMpName(mp) {
  return mp ? (MP_SHORT[mp] || MP_LABELS[mp] || mp) : "";
}

async function openCabEditor(id) {
  const box = $("#cabEditor");
  if (!box) return;
  cabEditorId = id;
  const info = findCabLink(id);
  const title = $("#cabEditorTitle");
  if (title) {
    const mp = cabEditorMpName(info && info.marketplace);
    title.textContent = "Настройки: " +
      (info ? (info.owner || info.name) : ("связка #" + id)) + (mp ? " \u00B7 " + mp : "");
  }
  $("#cabEditorMsg").textContent = "Загрузка…";
  $("#cabEditorFields").innerHTML = "";
  box.classList.remove("hidden");
  box.scrollIntoView({ block: "nearest" });
  try {
    renderCabEditor(await api("/cabinet/" + id + "/settings"));
  } catch (err) {
    $("#cabEditorMsg").textContent = "Ошибка: " + err.message;
  }
}

function closeCabEditor() {
  cabEditorId = null;
  cabEditorData = null;
  const box = $("#cabEditor");
  if (box) box.classList.add("hidden");
}

function renderCabEditor(data) {
  cabEditorData = data || {};
  const host = $("#cabEditorFields");
  if (!host) return;
  const mp = cabEditorData.marketplace || "";
  let h = '<div class="cab-editor-meta">Маркетплейс: <b>' +
    escapeHtml(MP_LABELS[mp] || mp || "?") + "</b>" +
    (cabEditorData.oid ? ' &nbsp; oid&nbsp;' + escapeHtml(String(cabEditorData.oid)) : "") +
    "</div>" +
    '<label class="cab-editor-chk"><input type="checkbox" id="cabEditorEnabled"' +
    (cabEditorData.enabled ? " checked" : "") + "> Связка включена (участвует в «Обновить всё»)</label>";
  const fields = cabEditorData.fields || [];
  if (!fields.length) {
    h += '<div class="cab-editor-note">Для маркетплейса «' +
      escapeHtml(mp || "?") + '» поля ключей не заданы.</div>';
  }
  for (const f of fields) {
    const ph = f.set
      ? ("задано: " + (f.masked || "•••") + " — пусто = не менять")
      : "не задано";
    h += '<label class="cab-editor-field">' +
      '<span class="cab-editor-label">' + escapeHtml(f.label) +
      (f.oid ? ' <em>oid ' + escapeHtml(String(f.oid)) + "</em>" : "") + "</span>" +
      '<span class="cab-editor-inputwrap">' +
      '<input type="' + (f.secret ? "password" : "text") +
        '" data-cred="' + escapeHtml(f.key) + '" placeholder="' + escapeHtml(ph) +
        '" autocomplete="off" spellcheck="false">' +
      (f.set ? '<button type="button" class="cab-editor-clear" data-clear="' +
        escapeHtml(f.key) + '" title="Удалить ключ">\u00D7</button>' : "") +
      "</span></label>";
  }
  host.innerHTML = h;
  $("#cabEditorMsg").textContent = "";
}

async function saveCabEditor() {
  if (cabEditorId == null) return;
  const host = $("#cabEditorFields");
  const creds = {};
  host.querySelectorAll("input[data-cred]").forEach((inp) => {
    const key = inp.dataset.cred;
    const val = (inp.value || "").trim();
    if (inp.dataset.cleared === "1") creds[key] = "";
    else if (val) creds[key] = val;
  });
  const enabledBox = $("#cabEditorEnabled");
  const payload = { creds }; 
  if (enabledBox) payload.enabled = enabledBox.checked;
  const btn = $("#cabEditorSave");
  if (btn) btn.disabled = true;
  $("#cabEditorMsg").textContent = "Сохранение…";
  try {
    renderCabEditor(await apiPut("/cabinet/" + cabEditorId + "/settings", payload));
    $("#cabEditorMsg").textContent = "Сохранено";
    await loadCabinets();
  } catch (err) {
    $("#cabEditorMsg").textContent = "Ошибка: " + err.message;
  } finally {
    if (btn) btn.disabled = false;
  }
}

function findCabLink(id) {
  for (const comp of (cabState.companies || [])) {
    const lk = (comp.links || []).find((x) => x.id === id);
    if (lk) return lk;
  }
  return null;
}

function refreshCabinetById(id) {
  const c = findCabLink(id);
  if (!c) return;
  refreshCabId = id;
  openRefresh(c.marketplace ? [c.marketplace] : []);
  $("#refreshTitle").textContent = "Обновление: " + (c.owner || c.name);
}

async function refreshAllCabinets() {
  refreshAllMode = true;
  openRefresh([]);
  $("#refreshTitle").textContent = "Обновить всё (все кабинеты)";
  await startRefreshAll();
}

async function startRefreshAll() {
  const startBtn = $("#refreshStart");
  startBtn.disabled = true;
  const retryBtn = $("#refreshRetry");
  if (retryBtn) retryBtn.disabled = true;
  $("#refreshSummary").textContent = "Запуск…";
  refreshJobs = [];
  const detail = $("#refreshDetail");
  try {
    const data = await apiPost("/refresh-all", { include_detail: detail.checked });
    const ids = ((data.jobs || []).map((j) => j.job_id)).filter(Boolean);
    for (const id of ids) refreshJobs.push({ api: "", jobId: id, state: null });
    renderRefresh();
    if (!ids.length) {
      $("#refreshSummary").textContent = "Нечего обновлять";
      startBtn.disabled = false;
      return;
    }
    detail.disabled = true;
    pollRefresh();
  } catch (err) {
    refreshJobs.push({ api: "", rejected: true, msg: err.message });
    renderRefresh();
    startBtn.disabled = false;
  }
}

// «Дозагрузить недокачанное»: сервер по последнему запуску каждой связки сам
// определяет упавшие виды выгрузки и перезапускает только их (идемпотентно).
function showBatchRetryIfNeeded() {
  const actions = $("#refreshStart") && $("#refreshStart").closest(".modal-actions");
  if (actions) actions.style.display = "flex";
  const start = $("#refreshStart");
  if (start) start.style.display = "none";
  const btn = $("#refreshRetry");
  if (!btn) return;
  const j = refreshJobs && refreshJobs[0];
  const st = j && j.state;
  const failed = st && (st.failed || (st.steps || []).filter(s => s.status === "failed").length);
  const finished = st && st.finished_at;
  const show = !!(batchMode && j && j.batch && finished && failed > 0);
  btn.style.display = show ? "" : "none";
  btn.disabled = !show;
  if (show) {
    btn.textContent = "Догрузить неуспешные (" + failed + ")";
    btn.title = "Запустить заново только упавшие шаги этого прогона (успешные не трогаются). Для автоподгрузки — только упавшие виды.";
  } else {
    btn.textContent = "Догрузить неуспешные";
    btn.style.display = batchMode ? "none" : "";
  }
}

async function retryFailedRefresh() {
  const btn = $("#refreshRetry");
  if (btn) btn.disabled = true;

  // Режим массовых действий: догружаем только упавшие шаги этого batch-прогона.
  if (batchMode && refreshJobs[0] && refreshJobs[0].batch) {
    const jobId = refreshJobs[0].jobId;
    $("#refreshSummary").textContent = "Догрузка неуспешных шагов:";
    try {
      let data;
      try {
        data = await apiPost("/batch/" + jobId + "/retry-failed", { confirmed: false });
      } catch (err) {
        // needs_confirm (apply) — спрашиваем подтверждение и повторяем
        const msg = (err && err.message) || String(err);
        if (msg.includes("подтверждения") || msg.includes("409")) {
          const ok = confirm("Догрузка включает применение цен. Подтвердить догрузку (применить цены только для упавших шагов)?");
          if (!ok) { showBatchRetryIfNeeded(); return; }
          data = await apiPost("/batch/" + jobId + "/retry-failed", { confirmed: true });
        } else {
          throw err;
        }
      }
      const newId = data.job_id;
      if (!newId) {
        $("#refreshSummary").textContent = "Догружать нечего";
        showBatchRetryIfNeeded();
        return;
      }
      batchViewOnly = true;
      refreshJobs = [{ api: "", jobId: newId, state: null, done: false, batch: true,
                       label: "Массовые действия (догрузка)", url: "/batch/" + newId }];
      $("#refreshTitle").textContent = "Массовые действия — догрузка";
      $("#refreshList").innerHTML = "";
      renderRefresh();
      pollRefresh();
    } catch (err) {
      $("#refreshSummary").textContent = "Ошибка догрузки: " + apiErrorMessage(err);
      showBatchRetryIfNeeded();
    }
    return;
  }

  $("#refreshSummary").textContent = "Догрузка:";
  const body = {};
  if (!refreshAllMode && refreshCabId) body.cab_id = refreshCabId;
  try {
    const data = await apiPost("/refresh/retry-failed", body);
    const jobs = data.jobs || [];
    if (!jobs.length) {
      $("#refreshSummary").textContent = "Догружать нечего";
      if (btn) btn.disabled = false;
      return;
    }
    refreshAllMode = true;
    refreshJobs = [];
    for (const j of jobs) refreshJobs.push({ api: "", jobId: j.job_id, state: null });
    renderRefresh();
    pollRefresh();
  } catch (err) {
    setStatus("Ошибка догрузки: " + err.message, { error: true });
    if (btn) btn.disabled = false;
  }
}
// Период массовых действий: по умолчанию — даты из шапки (там «Последний
// месяц»), либо пресет, выбранный в самом меню. Меню показывает точные даты,
// чтобы перед запуском было видно, за какой период пойдут действия.
function batchPeriodRange() {
  const sel = $("#batchPeriod");
  const days = sel ? parseInt(sel.value, 10) || 0 : 0;
  if (days) {
    const r = presetRange(days);
    return { date_from: r.date_from, date_to: r.date_to, from_preset: true };
  }
  const r = paneDates();
  return { date_from: r.date_from, date_to: r.date_to, from_preset: false };
}

function batchPeriodLabel(r) {
  if (!r.date_from || !r.date_to) return "не задан";
  const d = (s) => String(s).split("-").reverse().join(".");
  return d(r.date_from) + " — " + d(r.date_to);
}

// ------------------------------------------------ массовые действия по связкам
// Кнопка «Массовые действия» у связки в шапке: один прогон — обновление,
// акции WB, пересчёт автопилота, отправка коррекции цен и шаблон мин. цены
// автоакций по выбранным связкам. Разрушающее действие (коррекция цен)
// подтверждается предпросмотром с числом изменений по каждой связке.
function batchActions() {
  const ids = ["refresh", "promotions", "recalc", "apply", "minpromo", "analytics", "detail_check", "packing"];
  const map = { refresh: "batchRefresh", promotions: "batchPromotions", recalc: "batchRecalc", apply: "batchApply",
                minpromo: "batchMinpromo", analytics: "batchAnalytics",
                detail_check: "batchDetailCheck", packing: "batchPacking" };
  return ids.filter((id) => { const el = $("#" + map[id]); return el && el.checked; });
}

function initBatchMenu() {
  // Чекбоксы не запоминаем: при каждой загрузке apply/minpromo выключены.
  for (const id of ["batchRefresh", "batchPromotions", "batchRecalc", "batchApply", "batchMinpromo", "batchAnalytics", "batchDetailCheck", "batchPacking"]) {
    const el = $("#" + id);
    if (el) el.addEventListener("change", updateBatchHint);
  }
  const scope = $("#batchScope");
  if (scope) scope.addEventListener("change", updateBatchHint);
  const period = $("#batchPeriod");
  if (period) period.addEventListener("change", updateBatchHint);
  const menuBtn = $("#batchMenuBtn");
  if (menuBtn) menuBtn.addEventListener("click", () => { updateBatchHint(); loadBatchLast(); });
  const go = $("#batchGo");
  if (go) go.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); startBatch(); });
  const menu = $("#batchMenu");
  if (menu) menu.addEventListener("click", (e) => e.stopPropagation());
  const last = $("#batchLast");
  if (last) {
    last.addEventListener("click", () => {
      const id = last.dataset.jobId;
      if (id) openBatchRun(Number(id));
    });
    last.addEventListener("keydown", (e) => {
      if ((e.key === "Enter" || e.key === " ") && last.dataset.jobId) {
        e.preventDefault();
        last.click();
      }
    });
  }
  updateBatchHint();
  loadBatchLast();
}

// «Последняя загрузка» в меню: сводка по последнему прогону «Массовых действий».
// Данные — GET /api/batch/history (public.batch_runs), поэтому видны и после
// перезапуска сервера. Клик по строке открывает подробности прогона.
function batchLastWhen(run) {
  const raw = run.finished_at || run.started_at;
  if (!raw) return "";
  const t = new Date(String(raw).replace(" ", "T"));
  if (isNaN(t.getTime())) return String(raw);
  return t.toLocaleString("ru-RU", {
    day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

async function loadBatchLast() {
  const box = $("#batchLast");
  const val = $("#batchLastVal");
  if (!box || !val) return;
  let run = null;
  try {
    const data = await api("/batch/history?limit=1");
    run = (data.runs || [])[0] || null;
  } catch (err) {
    box.classList.remove("is-ok", "is-fail");
    box.classList.add("is-empty");
    delete box.dataset.jobId;
    val.textContent = "не удалось получить";
    return;
  }
  box.classList.remove("is-ok", "is-fail", "is-empty");
  if (!run) {
    box.classList.add("is-empty");
    delete box.dataset.jobId;
    val.textContent = "пока не запускалось";
    box.title = "Здесь появится сводка последнего прогона «Массовых действий»";
    return;
  }
  box.dataset.jobId = String(run.id);
  const when = batchLastWhen(run);
  const total = Number(run.total || 0);
  const failed = Number(run.failed || 0);
  let tail;
  let bad = false;
  if (run.status === "running") {
    tail = "идёт сейчас";
  } else if (run.status === "interrupted") {
    tail = "прерван: сервер перезапускался";
    bad = true;
  } else if (failed) {
    tail = "ошибок: " + failed + " из " + total;
    bad = true;
  } else if (total) {
    tail = "все шаги ок (" + Number(run.ok || 0) + "/" + total + ")";
  } else {
    tail = "без шагов";
  }
  const text = (when ? when + " · " : "") + tail;
  val.textContent = text;
  box.classList.add(bad ? "is-fail" : "is-ok");
  box.title = "Последняя загрузка: " + text
    + ". Нажмите, чтобы открыть подробности (шаги по связкам, что не загрузилось)";
}

function updateBatchHint() {
  const hint = $("#batchHint");
  if (!hint) return;
  const per = batchPeriodRange();
  const period = "Период: " + batchPeriodLabel(per)
    + (per.from_preset ? " (выбран здесь). " : " (из шапки). ");
  const go = $("#batchGo");
  if (go) {
    go.title = "Запустить выбранные действия по выбранным связкам за период "
      + batchPeriodLabel(per) + (per.from_preset ? " (выбран в меню)" : " (из шапки)")
      + ". Порядок: обновление → акции WB → пересчёт → коррекция цен → шаблон минцены"
      + " → аналитика → детализации → упаковочный лист";
  }
  const acts = batchActions();
  if (!acts.length) { hint.textContent = (period + "Выберите хотя бы одно действие").trim(); return; }
  if (acts.includes("apply")) { hint.textContent = (period + "Коррекция цен изменит цены в кабинетах").trim(); return; }
  if (acts.includes("promotions")) {
    hint.textContent = (period + "Акции WB обновятся из календаря акций и номенклатуры (потолок скидки)").trim();
    return;
  }
  if (acts.includes("analytics")) {
    hint.textContent = (period + "Файлы аналитики будут перезаписаны в папки Dropbox").trim();
    return;
  }
  if (acts.includes("detail_check")) {
    hint.textContent = (period + "Проверка детализаций сверяется с WB (finance-API); "
      + "пропущенные отчёты догрузятся — это может занять несколько минут").trim();
    return;
  }
  if (acts.includes("packing")) {
    hint.textContent = (period + "Упаковочный лист будет записан на Google Drive в ОБЩИЕ/АНАЛИТИКА "
      + "по каждой WB-связке").trim();
    return;
  }
  hint.textContent = period.trim();
}

async function startBatch() {
  const hint = $("#batchHint");
  const acts = batchActions();
  if (!acts.length) { if (hint) hint.textContent = "Выберите хотя бы одно действие"; return; }
  const scope = ($("#batchScope") && $("#batchScope").value) || "all";
  const includeDetail = !!($("#batchDetail") && $("#batchDetail").checked);
  const per = batchPeriodRange();
  const dd = $("#batchDropdown");
  if (dd) dd.classList.remove("open");

  let confirmed = false;
  if (acts.includes("apply")) {
    if (hint) hint.textContent = "Предпросмотр…";
    let prev;
    try {
      prev = await apiPost("/batch/preview", { actions: acts, scope });
    } catch (err) {
      if (hint) hint.textContent = "Ошибка предпросмотра: " + apiErrorMessage(err);
      return;
    }
    const lines = (prev.cabs || []).map((c) => {
      const n = (c.counts && c.counts.apply != null) ? c.counts.apply : "?";
      const mp = MP_LABELS[c.marketplace] || c.marketplace || "";
      return "• " + (c.owner || c.name || ("#" + c.id)) + " (" + mp + "): " + n;
    });
    const msg = "Отправить коррекцию цен?\nПериод: " + batchPeriodLabel(per)
      + "\nИзменений к отправке (по витринным ценам):\n\n"
      + lines.join("\n") + "\n\nЭто изменит цены в кабинетах маркетплейса.";
    if (!window.confirm(msg)) { if (hint) hint.textContent = "Отменено"; return; }
    confirmed = true;
  }

  let res;
  try {
    res = await apiPost("/batch/run", {
      actions: acts, scope, include_detail: includeDetail, confirmed,
      date_from: per.date_from, date_to: per.date_to,
    });
  } catch (err) {
    if (hint) hint.textContent = "Ошибка запуска: " + apiErrorMessage(err);
    return;
  }
  if (!res.job_id) { if (hint) hint.textContent = res.rejected || "не запущено"; return; }
  if (hint) hint.textContent = "";
  openBatchModal(res.job_id);
}

function openBatchModal(jobId) {
  batchMode = true;
  batchViewOnly = false;
  refreshCabId = null;
  refreshAllMode = false;
  const modal = $("#refreshModal");
  modal.classList.remove("hidden");
  if (refreshPoll) { clearInterval(refreshPoll); refreshPoll = null; }
  refreshApis = [];
  refreshJobs = [{ api: "", jobId, state: null, done: false, batch: true,
                   label: "Массовые действия", url: "/batch/" + jobId }];
  $("#refreshTitle").textContent = "Массовые действия";
  const actions = $("#refreshStart") && $("#refreshStart").closest(".modal-actions");
  if (actions) actions.style.display = "none";
  const detail = $("#refreshDetail");
  if (detail) detail.parentElement.style.display = "none";
  $("#refreshSummary").textContent = "Запуск…";
  $("#refreshList").innerHTML = "";
  setRefreshBadge(true);
  setRefreshHistoryVisible(true);
  renderRefresh();
  loadRefreshHistory();
  pollRefresh();
}

// Блок «Последние запуски» (история refresh) в модалке: в подробностях
// прогона «Массовых действий» он не нужен — там свои шаги.
function setRefreshHistoryVisible(show) {
  const hist = $("#refreshHistory");
  if (!hist) return;
  const body = hist.closest(".modal-body");
  if (body) body.classList.toggle("hidden", !show);
  const head = body && body.previousElementSibling;
  if (head && head.classList && head.classList.contains("modal-head")) {
    head.classList.toggle("hidden", !show);
  }
}

// Подробности уже завершённого прогона (или прерванного): тот же список шагов,
// что в модалке запуска, но без опроса и без кнопок «Запустить»/«Дозагрузить».
async function openBatchRun(jobId) {
  batchMode = true;
  batchViewOnly = true;
  refreshCabId = null;
  refreshAllMode = false;
  const dd = $("#batchDropdown");
  if (dd) dd.classList.remove("open");
  const modal = $("#refreshModal");
  modal.classList.remove("hidden");
  if (refreshPoll) { clearInterval(refreshPoll); refreshPoll = null; }
  refreshApis = [];
  refreshJobs = [{ api: "", jobId, state: null, done: true, batch: true,
                   label: "Массовые действия", url: "/batch/" + jobId }];
  $("#refreshTitle").textContent = "Массовые действия — подробно";
  const detail = $("#refreshDetail");
  if (detail) detail.parentElement.style.display = "none";
  setRefreshBadge(false);
  setRefreshHistoryVisible(false);
  $("#refreshSummary").textContent = "Загрузка:";
  $("#refreshList").innerHTML = "";
  try {
    refreshJobs[0].state = await api("/batch/" + jobId);
  } catch (err) {
    $("#refreshSummary").textContent =
      "Не удалось загрузить прогон: " + apiErrorMessage(err);
    return;
  }
  renderRefresh();
  showBatchRetryIfNeeded();
  const st = refreshJobs[0].state || {};
  const steps = st.steps || [];
  const ok = steps.filter((s) => s.status === "ok").length;
  const failed = steps.filter((s) => s.status === "failed").length;
  const when = batchLastWhen(st);
  const parts = [];
  if (when) parts.push("Прогон от " + when);
  if (st.status === "interrupted") parts.push("прерван: сервер перезапускался");
  else if (failed) parts.push("ошибки: " + failed + " из " + steps.length);
  else parts.push("все шаги ок (" + ok + "/" + steps.length + ")");
  $("#refreshSummary").textContent = parts.join(" · ");
}

let refreshApis = [];

// Фоновое автообновление при старте: без всплывающей модалки, но с кликабельной
// плашкой «Идёт обновление…» в шапке (прогресс пишет renderRefresh).
function setRefreshBadge(on) {
  const el = $("#refreshBadge");
  if (el) el.classList.toggle("hidden", !on);
}

function showRefreshModal() {
  batchViewOnly = false;
  $("#refreshModal").classList.remove("hidden");
  const title = $("#refreshTitle");
  if (title) title.textContent = "Обновление (все кабинеты)";
  // Подробности прогона «Массовых действий» прячут кнопки и чекбокс детализации —
  // при возврате к обычному обновлению их надо вернуть.
  const actions = $("#refreshStart") && $("#refreshStart").closest(".modal-actions");
  if (actions) actions.style.display = "";
  const retry = $("#refreshRetry");
  if (retry) { retry.style.display = ""; retry.textContent = "Догрузить неуспешные"; }
  const start = $("#refreshStart");
  if (start) start.style.display = "";
  const detail = $("#refreshDetail");
  if (detail) {
    // Пустой список API — обычный режим «все кабинеты»: чекбокс показываем.
    const hide = refreshApis.length > 0
      && !refreshApis.includes("wb") && !refreshApis.includes("ozon");
    detail.parentElement.style.display = hide ? "none" : "";
  }
  setRefreshHistoryVisible(true);
  renderRefresh();
  loadRefreshHistory();
}

async function autoRefreshAtStart() {
  refreshAllMode = true;
  refreshJobs = [];
  setRefreshBadge(true);
  try {
    const data = await apiPost("/refresh-all", { include_detail: false });
    const ids = ((data.jobs || []).map((j) => j.job_id)).filter(Boolean);
    if (!ids.length) {
      setRefreshBadge(false);
      setStatus("Автообновление: нечего обновлять");
      return;
    }
    for (const id of ids) refreshJobs.push({ api: "", jobId: id, state: null });
    renderRefresh();
    pollRefresh();
  } catch (err) {
    setRefreshBadge(false);
    setStatus("Автообновление: " + err.message, { error: true });
  }
}

function stepText(s) {
  if (s.status === "ok") {
    return "ок · строк: " + fmt(s.rows) + (s.db_rows ? " · в базу: " + fmt(s.db_rows) : "");
  }
  return STEP_STATUS[s.status] || s.status;
}

function jobRefreshLabel(j) {
  if (j.label) return j.label;
  const st = j.state || {};
  const mp = MP_LABELS[st.api || j.api] || (j.api && MP_LABELS[j.api]) || "";
  const cab = st.cab_name || "";
  return [cab, mp].filter(Boolean).join(" \u00b7 ") || "Задание #" + j.jobId;
}

// Свод прогресса заданий одной строкой для зелёной строки состояния в шапке —
// видно, даже когда модалка «Обновление» закрыта. Короче HEADER_MSG_MAX не
// обязательно: обрезка с тултипом — общая для всех писателей.
function refreshHeaderText() {
  const parts = [];
  let error = false;
  for (const j of refreshJobs) {
    const lbl = jobRefreshLabel(j);
    if (j.rejected) { error = true; parts.push(lbl + ": " + j.msg); continue; }
    if (!j.state) { parts.push(lbl + ": ожидание…"); continue; }
    const total = j.state.steps.length;
    const ok = j.state.steps.filter((s) => s.status === "ok").length;
    const run = j.state.steps.find((s) => s.status === "running");
    const failed = j.state.steps.filter((s) => s.status === "failed").length;
    let line = lbl + ": " + ok + "/" + total;
    if (run) line += " · " + run.label + "…";
    if (failed) { line += " · ошибок: " + failed; error = true; }
    parts.push(line);
  }
  return { text: parts.join(" · "), error };
}

// Один шаг задания (действие батча или этап обычного обновления) + под-этапы.
// Для шага «Обновить данные» в батче под ним рисуются живые под-этапы вложенного
// обновления (Карточки товара / Остатки / Цены / Воронка …) с их статусом.
function stepHtml(j, s) {
  let extra = "";
  if (j.batch && s.action === "minpromo" && s.status === "ok" && s.cab_id) {
    extra = ' <a class="rs-link" href="/api/batch/' + j.jobId
      + "/minpromo/" + s.cab_id + '">скачать</a>';
  }
  let h = '<div class="refresh-step ' + s.status + '">' +
    '<span class="rs-name">' + escapeHtml(s.label) + "</span>" +
    '<span class="rs-status">' + escapeHtml(stepText(s)) + "</span>" + extra + "</div>";
  if (s.note) h += '<div class="refresh-step-note">' + escapeHtml(s.note) + "</div>";
  if (s.error) h += '<div class="refresh-step-error">' + escapeHtml(s.error) + "</div>";
  if (s.substeps && s.substeps.length) {
    h += '<div class="refresh-sub">';
    for (const sub of s.substeps) {
      h += '<div class="refresh-step sub ' + sub.status + '">' +
        '<span class="rs-name">' + escapeHtml(sub.label) + "</span>" +
        '<span class="rs-status">' + escapeHtml(stepText(sub)) + "</span></div>";
      if (sub.note) h += '<div class="refresh-step-note sub">' + escapeHtml(sub.note) + "</div>";
      if (sub.error) h += '<div class="refresh-step-error sub">' + escapeHtml(sub.error) + "</div>";
    }
    h += "</div>";
  }
  if (s.action === "detail_check" && s.details && s.details.length) {
    h += '<div class="refresh-sub">';
    for (const d of s.details) {
      const mark = d.downloaded ? "✓ догружен" : "пропущен";
      const period = (d.date_from || "?") + " — " + (d.date_to || "?");
      h += '<div class="refresh-step sub ' + (d.downloaded ? "ok" : "pending") + '">' +
        '<span class="rs-name">Отчёт ' + escapeHtml(String(d.report_id || "—"))
        + " · " + escapeHtml(period) + "</span>" +
        '<span class="rs-status">' + mark + "</span></div>";
    }
    h += "</div>";
  }
  return h;
}

function renderRefresh() {
  let h = "";
  let summary = "";
  let total = 0;
  let done = 0;
  for (const j of refreshJobs) {
    const lbl = jobRefreshLabel(j);
    h += '<div class="refresh-api">' + escapeHtml(lbl) + "</div>";
    if (j.rejected) {
      h += '<div class="refresh-step failed"><span class="rs-name">Отклонено</span><span class="rs-status">' + escapeHtml(j.msg) + "</span></div>";
      summary += (summary ? "; " : "") + lbl + ": " + j.msg;
      continue;
    }
    if (!j.state) {
      h += '<div class="refresh-step pending"><span class="rs-name">—</span><span class="rs-status">ожидание…</span></div>';
      continue;
    }
    if (j.batch && j.state.cabs && j.state.cabs.length) {
      for (const cab of j.state.cabs) {
        const cs = CAB_STATUS[cab.status] || "";
        h += '<div class="batch-cab">' +
          '<span class="bc-name">' + escapeHtml(cab.owner || cab.name || ("#" + cab.id)) + "</span>" +
          (cab.marketplace ? '<span class="bc-mp">' + escapeHtml(MP_LABELS[cab.marketplace] || cab.marketplace) + "</span>" : "") +
          (cs ? '<span class="bc-state ' + escapeHtml(cab.status) + '">' + escapeHtml(cs) + "</span>" : "") +
          "</div>";
        for (const s of cab.steps) {
          h += stepHtml(j, s);
          total += 1;
          if (s.status === "ok" || s.status === "failed" || s.status === "skipped") done += 1;
        }
        if (cab.error) h += '<div class="refresh-step-error">' + escapeHtml(cab.error) + "</div>";
      }
    } else {
      for (const s of j.state.steps) {
        h += stepHtml(j, s);
        total += 1;
        if (s.status === "ok" || s.status === "failed" || s.status === "skipped") done += 1;
      }
    }
    const ok = j.state.steps.filter((s) => s.status === "ok").length;
    const run = j.state.steps.find((s) => s.status === "running");
    let line = lbl + ": " + ok + "/" + j.state.steps.length;
    if (run) line += " · " + run.label + "…";
    summary += (summary ? "; " : "") + line;
  }
  $("#refreshList").innerHTML = h;
  if (summary) $("#refreshSummary").textContent = summary;
  renderRefreshBar(done, total);
  if (batchMode) showBatchRetryIfNeeded();
  if (!batchViewOnly) {
    const hdr = refreshHeaderText();
    if (hdr.text) setStatus(hdr.text, { error: hdr.error });
  }
}

// Полоса общего прогресса под сводкой: доля завершённых шагов (ок/ошибка/пропуск).
function renderRefreshBar(done, total) {
  const bar = $("#refreshBar");
  if (!bar) return;
  const fill = $("#refreshBarFill");
  if (!total) { bar.classList.add("hidden"); return; }
  bar.classList.remove("hidden");
  const pct = Math.round((done / total) * 100);
  if (fill) fill.style.width = pct + "%";
  bar.classList.toggle("full", done >= total);
}

async function loadRefreshHistory() {
  try {
    const data = await api("/refresh/history?limit=5");
    if (!data.runs.length) {
      $("#refreshHistory").innerHTML = '<div class="empty">Запусков ещё не было</div>';
      return;
    }
    let h = "";
    for (const r of data.runs) {
      const failed = r.results.filter((x) => x.status === "failed");
      h += '<div class="refresh-run ' + r.status + '">' +
        "<span>" + escapeHtml(MP_LABELS[r.api] || r.api) + "</span>" +
        "<span>" + escapeHtml(r.finished_at || r.started_at || "") + "</span>" +
        "<span>" + escapeHtml(r.status) +
        (failed.length ? " (" + failed.length + " с ошибкой)" : "") + "</span></div>";
    }
    $("#refreshHistory").innerHTML = h;
  } catch (err) {
    $("#refreshHistory").innerHTML = '<div class="empty">Не удалось загрузить историю</div>';
  }
}

async function openRefresh(apis) {
  refreshCabId = null;
  refreshAllMode = false;
  batchMode = false;
  batchViewOnly = false;
  const modal = $("#refreshModal");
  modal.classList.remove("hidden");
  const actions = $("#refreshStart") && $("#refreshStart").closest(".modal-actions");
  if (actions) actions.style.display = "";
  const retry = $("#refreshRetry");
  if (retry) {
    retry.style.display = "";
    retry.textContent = "Догрузить неуспешные";
    retry.disabled = false;
  }
  const start = $("#refreshStart");
  if (start) start.style.display = "";
  if (refreshPoll) { clearInterval(refreshPoll); refreshPoll = null; }
  refreshApis = Array.isArray(apis) ? apis : [apis];
  refreshJobs = [];
  $("#refreshTitle").textContent =
    "Обновление " + refreshApis.map((a) => MP_LABELS[a] || a).join(" + ");
  const detail = $("#refreshDetail");
  // Ozon: детализация нужна автопилоту цен, поэтому по умолчанию отмечена.
  detail.checked = refreshApis.includes("ozon");
  detail.disabled = false;
  detail.parentElement.style.display =
    (refreshApis.includes("wb") || refreshApis.includes("ozon")) ? "" : "none";
  $("#refreshStart").disabled = false;
  $("#refreshSummary").textContent = "";
  $("#refreshList").innerHTML = "";
  setRefreshHistoryVisible(true);
  loadRefreshHistory();
}

async function startRefreshJob() {
  const apis = refreshApis;
  const startBtn = $("#refreshStart");
  startBtn.disabled = true;
  const retryBtn = $("#refreshRetry");
  if (retryBtn) retryBtn.disabled = true;
  $("#refreshSummary").textContent = "Запуск…";
  const detail = $("#refreshDetail");
  refreshJobs = [];
  const started = [];
  for (const api of apis) {
    const params = { api };
    if (detail.checked) params.detail = 1;
    if (refreshCabId) params.cab_id = refreshCabId;
    else if (cabState.current) params.cab_id = cabState.current.id;
    if ($("#fFrom").value) params.date_from = $("#fFrom").value;
    if ($("#fTo").value) params.date_to = $("#fTo").value;
    try {
      const resp = await fetch("/api/refresh" + qs(params), { method: "POST" });
      const data = await resp.json();
      if (!resp.ok) {
        refreshJobs.push({ api, rejected: true, msg: data.detail || resp.status });
        continue;
      }
      if (!data.job_id) {
        refreshJobs.push({ api, rejected: true, msg: data.rejected || "задание уже в очереди" });
        continue;
      }
      refreshJobs.push({ api, jobId: data.job_id, state: null });
      started.push(data.job_id);
    } catch (err) {
      refreshJobs.push({ api, rejected: true, msg: err.message });
    }
  }
  renderRefresh();
  if (!started.length) {
    startBtn.disabled = false;
    return;
  }
  detail.disabled = true;
  pollRefresh();
}

function pollRefresh() {
  if (refreshPoll) clearInterval(refreshPoll);
  refreshPoll = setInterval(async () => {
    for (const j of refreshJobs) {
      if (j.rejected || j.done) continue;
      try {
        j.state = await api(j.url || ("/refresh/" + j.jobId));
      } catch (err) {
        j.state = {
          status: "done",
          steps: [{ status: "failed", label: "ошибка опроса", error: err.message }],
        };
      }
      if (j.state.status === "done") j.done = true;
    }
    renderRefresh();
    if (refreshJobs.every((j) => j.rejected || j.done)) {
      clearInterval(refreshPoll);
      refreshPoll = null;
      pullsCache = null;
      updateLastPull(currentTab);
      loadRefreshHistory();
      loadBatchLast();
      setRefreshBadge(false);
      $("#refreshStart").disabled = false;
      $("#refreshDetail").disabled = false;
      const rb = $("#refreshRetry");
      if (rb) rb.disabled = false;
      if (batchMode) showBatchRetryIfNeeded();
    }
  }, 1500);
}

function updateCrumb(name) {
  const el = document.getElementById("crumb");
  if (!el) return;
  const link = document.querySelector('.nav-link[data-tab="' + name + '"]');
  if (!link) { el.textContent = name === "dashboard" ? "Обзор" : ""; return; }
  const dd = link.closest(".dropdown");
  let group = "";
  if (dd && dd.querySelector(".dropbtn")) {
    group = dd.querySelector(".dropbtn").textContent.replace(/\s*\u25BE\s*/g, "").trim();
  }
  el.textContent = (group ? group + " \u2192 " : "") + link.textContent.trim();
}

function syncHeaderForTab(name) {
  const mp = document.getElementById("fMarketplaceWrap");
  const presetWrap = document.getElementById("fPresetWrap");
  const fromWrap = document.getElementById("fFromWrap");
  const toWrap = document.getElementById("fToWrap");
  const applyBtn = document.getElementById("btnApply");
  const upd = document.getElementById("btnUpdateWbDetail");
  const gaps = document.getElementById("wbGapsCheck");
  const isApi = !!name && (name.startsWith("wb-") || name.startsWith("oz-") || name === "products");
  const isAuto = !!name && name.startsWith("automation");
  if (mp) mp.classList.toggle("hidden", isApi || isAuto);
  if (presetWrap) presetWrap.classList.toggle("hidden", isAuto);
  if (fromWrap) fromWrap.classList.toggle("hidden", isAuto);
  if (toWrap) toWrap.classList.toggle("hidden", isAuto);
  if (applyBtn) applyBtn.classList.toggle("hidden", isAuto);
  if (upd) upd.classList.toggle("hidden", !isApi);
  if (gaps) gaps.classList.toggle("hidden", name !== "wb-detail");
  const tip = document.getElementById("hintTip");
  const tipText = document.getElementById("hintTipText");
  if (tip && tipText) {
    tipText.textContent = TAB_HINTS[name] || "";
    tip.classList.toggle("hidden", !TAB_HINTS[name]);
  }
}

function openTab(name, linkEl) {
  document.querySelectorAll(".dropdown").forEach((d) => d.classList.remove("open"));
  document.querySelectorAll(".nav-link").forEach((l) => l.classList.remove("active"));
  if (linkEl) linkEl.classList.add("active");
  document.querySelectorAll(".pane").forEach((p) => p.classList.remove("active"));
  const pane = document.getElementById("tab-" + name);
  if (pane) pane.classList.add("active");
  currentTab = name;
  syncHeaderForTab(name);
  updateCrumb(name);
  loadTab(currentTab);
  updateLastPull(name);
}

const TAB_HINTS = {};
function initHelp() {
  document.querySelectorAll(".pane .hint").forEach((p) => {
    const pane = p.closest(".pane");
    if (pane) {
      const name = pane.id.replace(/^tab-/, "");
      const txt = p.textContent.replace(/\s+/g, " ").trim();
      if (txt) TAB_HINTS[name] = txt;
    }
    const parent = p.parentNode;
    p.remove();
    if (parent.classList.contains("toolbar") && !parent.textContent.trim()) parent.remove();
  });
}

// ------------------------------------------------------------- автопилот цен WB
let pricingDefaults = null;
// T-81: фильтр «только товары без себестоимости в каталоге» (кнопка в
// предупреждении над таблицей). Живёт до перезагрузки страницы.
let pricingCostOnly = false;

const PRICING_LABELS = {
  window_days: "Окно расчёта скорости продаж, дн",
  target_doc: "Целевой запас в днях продаж (DOC), дн",
  doc_low: "DOC дефицита ≤, дн",
  doc_high: "DOC перезапаса ≥, дн",
  floor_margin_pct: "Минимальная маржа, %",
  max_discount_pct: "Максимальная скидка от базовой цены, %",
  max_raise_pct: "Максимальный рост цены за шаг, %",
  max_drop_pct: "Максимальное снижение цены за шаг, %",
  lower_soften: "Мягкость снижения цены, ×",
  min_delta_pp: "Мин. изменение скидки, п.п.",
  cooldown_days: "Кулдаун между изменениями цены, дн",
  season_adj: "Экстраполяция тренда продаж (сезонность)",
  season_damp: "Ослабление экстраполяции тренда, 0..1",
  min_days_with_sales: "Мин. дней с продажами для учёта тренда",
  hot_conv_pct: "Конверсия горячего спроса ≥, %",
  hot_backlog_factor: "Горячий спрос: в корзине/заказов ≥, ×",
  return_penalty: "Порог доли возвратов/отмен, 0..1",
  dead_stock_days: "Дней без продаж → мёртвый запас, ≥",
  dead_max_discount_pct: "Потолок скидки для мёртвого запаса, %",
  estimate_missing_cost: "Себестоимость по соседям, если не задана",
  estimate_cost_min_peers: "Мин. соседей для оценки себестоимости, шт",
  econ_lookback_days: "Средние связки: окно расчёта, дн",
  no_econ_floor: "R14: пол без unit-экономики (себестоимость + расходы)",
  no_econ_comm_pct: "R14: комиссия МП по умолчанию, %",
  no_econ_logistics: "R14: логистика по умолчанию, ₽/шт",
  no_econ_storage: "R14: хранение по умолчанию, ₽/шт",
  no_econ_services: "R14: услуги МП по умолчанию, ₽/шт",
  low_conv_pct: "Низкая конверсия витрины <, %",
  min_rating_reviews: "Рейтинг по отзывам ≥, балл (ценный товар)",
  fallback_window_days: "Окно расчёта unit-экономики по факт., дн",
  raise_pct_replenishable: "Рост цены для докупаемых, %",
  min_rating_for_raise: "Мин. рейтинг по отзывам для роста цены, балл",
  min_conv_buyout_for_raise: "Мин. конв. выкупа для роста цены, %",
  max_cancel_ratio_for_raise: "Макс. доля отмен для роста, 0..1",
  max_return_rate_for_raise: "Макс. возвраты для роста цены, %",
  strong_rating: "Сильные сигналы: рейтинг по отзывам ≥, балл",
  strong_buyout_conv: "Сильный сигнал: конв. выкупа ≥, %",
  strong_return_rate: "Сильный сигнал: возвраты ≤, %",
  strong_margin_pct: "Сильный сигнал: факт. маржа ≥, %",
  raise_boost_pct: "Uplift роста при ≥2 сильных сигналах, %",
  dead_min_discount: "Мин. скидка мёртвого (стоп деления), %",
  prefer_raise: "Противовес: предпочитать подъём цены",
  prefer_raise_bias: "Противовес: сдвиг порогов DOC",
  cash_flow_bias: "Режим кассы: срочность продаж, коэф.",
  use_inventory: "Остаток: дефицит или перезапас на складе",
  use_sales: "Продажи: скорость и динамика реализации",
  use_orders: "Заказы и конверсия (витринная воронка)",
  use_margin: "Прибыль/убыток: фактическая маржа",
  use_replenishable: "Докупаемость: регулярность поставок",
  use_season: "Сезонность: тренд и экстраполяция продаж",
  use_quality: "Качество: рейтинг, выкупы, отмены, возвраты",
  use_reviews: "Рейтинг по отзывам (ценность товара)",
  use_returns: "Возвраты/отмены: защита от мыльного спроса",
  promo_enabled: "Учитывать акции WB (добор + потолок)",
  promo_push_pct: "Шаг скидки при разгрузке, п.п.",
  promo_max_beyond_floor_pp: "Скидка ниже пола при разгрузке, ≤ п.п.",
  promo_max_rows: "Товаров за проход, ≤ шт",
  promo_min_stale_days: "Порог «залежалось», дн",
  promo_protect_velocity: "Защита живых, шт/дн",
  promo_keep_enabled: "Сохранять выгодные акции при повышении",
  promo_keep_gap_pct: "Запас под порогом акции, %",
  promo_keep_min_margin_pct: "Мин. маржа для сохранения акции, %",
  promo_keep_warn_days: "Пороги: напоминать с возраста, дн",
  promo_keep_expire_days: "Пороги: срок действия, дн",
  follow_main: "T-33: следовать за главной связкой",
  main_influence_pct: "T-33: доля влияния главной, %",
  demand_raise: "R12: поднимать цену при подтверждённом спросе",
  demand_min_buyouts: "R12: сигнал «выкупы» ≥, шт",
  demand_min_backlog: "R12: сигнал «в корзине» ≥, шт",
  demand_min_rating: "R12: сигнал «рейтинг» ≥, балл",
  demand_min_conv_pct: "R12: сигнал «конверсия» ≥, %",
  demand_min_signals: "R12: сигналов из 4 для роста, ≥",
  demand_raise_pct: "R12: рост цены при спросе (база), %",
  demand_raise_pct_max: "R12: рост цены при сильном спросе (потолок), %",
  demand_conv_low_pct: "R12: конверсия — старт шкалы, %",
  demand_conv_high_pct: "R12: конверсия — максимум шкалы, %",
  demand_cart_low_pct: "R12: «в корзине»/просмотры — старт, %",
  demand_cart_high_pct: "R12: «в корзине»/просмотры — максимум, %",
  demand_boost_min_orders: "R12: мин. заказов для полной шкалы, шт",
  demand_raise_max_doc: "R12: не поднимать при DOC выше, дн",
  velocity_basis: "R13: база скорости из воронки",
  orders_buyout_prior: "R13: ожидаемая доля выкупа от заказов, 0..1",
  orders_buyout_prior_min_orders: "R13: заказов для оценки доли выкупа, ≥",
  new_item_grace_days: "R23: грейс-период новинки, дн",
  demand_hold_min_orders: "R25: спрос — заказов без отмен, ≥",
  demand_hold_min_backlog: "R25: спрос — «в корзине», ≥",
  demand_hold_min_views: "R25: спрос — просмотров для сигнала конверсии, ≥",
  demand_hold_max_doc: "R25: при DOC выше спрос не держит цену, дн",
  protect_inflight_orders: "R24: не снижать, пока заказы ждут выкупа",
  inflight_max_days: "R24: свежесть среза воронки для защиты, дн",
  min_delta_pct: "Ozon: мин. изменение цены, %",
  oz_price_step: "Ozon: шаг цены, руб",
  ozon_auto_action_guard: "Ozon: учитывать автоакции при расчёте пола",
  ozon_uniform_price: "Ozon: единая цена для всех размеров",
  ozon_uniform_max_spread_pct: "Ozon: макс. разброс цен размеров для унификации, %",
  ozon_sales_max_age_days: "Ozon: свежесть продаж для снижения цены, дн",
  ozon_block_lower_on_stale_sales: "Ozon: блокировать снижение на устаревших продажах",
  ozon_prices_max_age_hours: "Ozon: свежесть снимка цен, ч",
  deposit_annual_pct: "T-95: ориентир годовой доходности, %",
  overprice_ratio_gate: "T-95: порог дороговизны, × полной себестоимости",
  overprice_target_margin_pct: "T-95: целевая маржа для дорогого/слабого товара, %",
  promo_plan_allow_below_unprofitable: "T-95: разрешать скидку ниже плана WB (риск акции)",
  promo_plan_below_max_pp: "T-95: лимит ниже плана WB, п.п.",
};

const PRICING_HINTS = {
  window_days: "Скользящее окно (дней), за которое считаются скорость продаж (v = продажи за окно / окно) и DOC.",
  target_doc: "Желаемый запас в днях продаж (DOC). Если DOC выше цели — товар перезапасён, цена снижается.",
  doc_low: "Граница дефицита: если DOC меньше этого значения, запас считается дефицитным (повод поднять цену).",
  doc_high: "Граница перезапаса: если DOC больше этого значения, товар считается перезапасённым (повод снизить цену).",
  floor_margin_pct: "Запас маржи над точкой безубыточности: пол цены = себестоимость+логистика+комиссия+хранение, увеличенные на эту маржу. Цену ниже пола автопилот не опускает.",
  max_discount_pct: "Потолок скидки для любого товара, % от базовой цены. Дальше скидка не снижается ни при каком решении.",
  max_raise_pct: "Максимальное повышение витринной цены за один шаг, % (росту разрешён только при реальных продажах).",
  max_drop_pct: "Максимальное снижение витринной цены за один шаг, % (до смягчения lower_soften).",
  lower_soften: "Во сколько раз делить расчётное снижение цены: 1 — как считает движок, 4 — снижение в 4 раза мягче. Повышения цены и минимальный шаг (min_delta_pp) от этого не зависят.",
  min_delta_pp: "Минимальное изменение скидки, п.п. Если расчётная дельта меньше — товар не трогаем (защита от «флапа» цен).",
  cooldown_days: "Кулдаун: сколько дней после применения товар не меняется повторно, даже если правила снова что-то рекомендуют.",
  season_adj: "Учитывать тренд продаж (рост/падение как сезонность). Выкл. → скорость продаж берётся как есть, без экстраполяции.",
  season_damp: "Насколько ослабляем экстраполяцию тренда: 0 = полностью игнорировать, 1 = переносить тренд без смягчения. 0.5 — компромисс. Обычно не требует изменения.",
  min_days_with_sales: "Минимум дней с ненулевыми продажами в окне, чтобы вообще применять поправку тренда. Меньше — зашумленную динамику прогнозировать нельзя.",
  hot_conv_pct: "Конверсия (покупки/просмотры) выше этого %, % — признак «горячего» спроса: товару можно поднимать цену даже при дефиците.",
  hot_backlog_factor: "Признак горячего спроса: число покупателей «в корзине» больше числа заказов в это число раз.",
  return_penalty: "Если доля возвратов/отмен больше этой величины (0..1), продажи считаются «шумными» и товар не трогаем.",
  dead_stock_days: "Если продаж не было столько дней подряд → мёртвый запас, цену снижаем.",
  dead_max_discount_pct: "Потолок скидки для мёртвого запаса (продаж нет ≥ «Дней без продаж → мёртвый запас»): разрешает уходить глубже общего «Максимальная скидка от базовой цены», но не ниже пола безубыточности и не глубже этого значения. Нужен потому, что витринная скидка WB (автоакция) может быть уже выше общего потолка — тогда общий потолок запрещал снижение и автопилот поднимал цену на 1 п.п. Шаг за проход по-прежнему ограничен «Максимальное снижение цены за шаг».",
  estimate_missing_cost: "T-81: если себестоимость товара не заведена в каталоге (0 ₽), автопилот оценивает её по средней у соседей — по первой ступени, где хватает данных: группа товаров (JZA → JZ) → наименование → префикс артикула до первого дефиса. Оценка живёт только в расчёте: в каталог не пишется. Сначала проверьте «Каталог себестоимости» в «Личные кабинеты → Ссылки и хранилища» — если артикул есть в products.xlsx, себестоимость придёт оттуда и оценка не понадобится.",
  estimate_cost_min_peers: "T-81: сколько соседей с известной себестоимостью нужно, чтобы средняя считалась надёжной. Меньше — ступень пропускается, берётся следующая (наименование, затем префикс артикула). По умолчанию 3.",
  econ_lookback_days: "T-82: за сколько дней считать средние комиссию, логистику, хранение и услуги по связке — для товаров, у которых нет собственных продаж в окне расчёта. Медианы берутся по артикулам с продажами за это окно. 14 дней обычно дают слишком мало артикулов (на кабинете 5 — 29), 90 дней — устойчивые цифры (64 артикула).",
  no_econ_floor: "R14: если unit-экономики строки нет (нет продаж/доходов за окно), но остаток и себестоимость есть — пол всё равно считается, но расходы берутся из средних по связке: пол = (себестоимость + логистика + хранение + услуги) ÷ (1 − комиссия% − «Минимальная маржа»%). Источник по порядку: своя unit-экономика → средние связки за «Средние связки: окно» → значения по умолчанию ниже. Такой пол — настоящий безубыток, поэтому он уходит и в «Мин. цена автоакций», и в «Минимальные цены». Выключено — прежнее поведение «пропустить (нет unit-экономики)». Себестоимость 0 → товар всё равно пропускается.",
  no_econ_comm_pct: "T-82: комиссия маркетплейса, % от цены — используется только если в связке вообще нет продаж и средние посчитать не из чего. По умолчанию 20%.",
  no_econ_logistics: "T-82: логистика, ₽ на единицу — только для связки без продаж (когда средние посчитать не из чего). По умолчанию 120 ₽/шт.",
  no_econ_storage: "T-82: хранение, ₽ на единицу — только для связки без продаж. По умолчанию 0 (у большинства товаров хранение не начисляется).",
  no_econ_services: "T-82: прочие услуги маркетплейса (эквайринг, обработка, штрафы), ₽ на единицу — только для связки без продаж. По умолчанию 20 ₽/шт.",
  low_conv_pct: "Много «в корзине», но конверсия ниже этого %, % — интерес без покупок; товар пропускаем.",
  min_rating_reviews: "Рейтинг по отзывам из воронки продаж (1..5): чем выше — тем меньше скидка при снижении, ведь товар ценный. При рейтинге ≥ этого порога снижение ограничивается, а при 5,0 скидка не увеличивается вовсе. 0 = нет данных — ограничений нет.",
  value_ratio_low: "Нижний порог отношения «ценность/себестоимость» (value из каталога ÷ себестоимость). Пока отношение ≤ этого значения — ограничения по ценности нет, скидка снижается как обычно. По умолчанию 1,0: при ценности ≤ себестоимости скидку не тормозим.",
  value_ratio_high: "Верхний порог отношения «ценность/себестоимость»: при нём и выше автопилот вовсе не увеличивает скидку — товар слишком ценный, дёшево отдавать невыгодно. Между нижним и верхним порогами ограничение растёт линейно. По умолчанию 4,0.",
  demand_raise: "R12: если по товару набрано достаточно сигналов спроса (выкупы, корзина, рейтинг, конверсия) — автопилот ПОДНИМАЕТ цену, даже когда товар в норме или в перезапасе по DOC. В дефиците работает обычная логика с гейтами качества. Это противовес ситуации «хорошо продаётся, а цена падает из-за остатка».",
  demand_min_buyouts: "R12: сигнал «выкупы» — сколько покупок (выкупов) в свежем срезе воронки считать подтверждением спроса. 0 = сигнал выключен.",
  demand_min_backlog: "R12: сигнал «в корзине» — корзина (добавления минус заказы) не меньше этого числа. 0 = сигнал выключен.",
  demand_min_rating: "R12: сигнал «рейтинг отзывов» — средний рейтинг не ниже этого балла (1..5). 0 = сигнал выключен; рейтинг 0/нет данных сигналом не считается.",
  demand_min_conv_pct: "R12: сигнал «конверсия» — заказы/просмотры не ниже этого %. 0 = сигнал выключен.",
  demand_min_signals: "R12: сколько сигналов из четырёх (выкупы, корзина, рейтинг, конверсия) нужно набрать, чтобы поднимать цену. По умолчанию 2. При рейтинге уже 5,0 воронка почти всегда даёт 2 сигнала.",
  demand_raise_pct: "R12: БАЗОВЫЙ рост витринной цены при подтверждённом спросе, % (по умолчанию 15). Фактический подъём зависит от «силы спроса» (заказы + «в корзине»): при слабом спросе — эта база, при очень сильном — «Потолок». Этот путь обходит «половинный кап»: скидка может уменьшиться больше чем вдвое за шаг. Верхний предел — DOC ≤ «Спрос: не поднимать при DOC >».",
  demand_raise_pct_max: "R12: потолок роста цены при ОЧЕНЬ сильном спросе, %. Подъём растёт линейно от «рост при спросе (база)» (спрос едва подтверждён) до этого значения (сила спроса 1). Если ≤ базы — шкала отключена и всегда берётся база.",
  demand_conv_low_pct: "R12: нижний порог шкалы по конверсии заказов (заказы ÷ просмотры, %). Ниже него вклад заказов в «силу спроса» = 0.",
  demand_conv_high_pct: "R12: верхний порог шкалы по конверсии заказов (%). На нём и выше вклад заказов = 1 (максимум). Между порогами — линейно.",
  demand_cart_low_pct: "R12: нижний порог шкалы по «в корзине» (backlog = добавления − заказы, ÷ просмотры, %). Ниже него вклад корзины = 0.",
  demand_cart_high_pct: "R12: верхний порог шкалы по «в корзине» (%). На нём и выше вклад корзины = 1. Вклад заказов весит 0.65, корзины — 0.35 (сделка весомее интереса).",
  demand_boost_min_orders: "R12: объёмный предохранитель. Если заказов меньше этого числа, «сила спроса» умножается на (заказы ÷ порог) — малая выборка не разгоняет цену. 0 — предохранитель выключен.",
  demand_raise_max_doc: "R12: при DOC выше этого значения спрос НЕ поднимает цену (глубокий перезапас — товар всё равно плохо уходит, сначала разгрузка). По умолчанию 120 дней.",
  velocity_from_funnel: "R13: если за окно нет строк продаж, но в свежем срезе воронки есть активность (выкупы/заказы) — скорость продаж берётся из воронки, и товар НЕ объявляется «мёртвым запасом». Выключено — как раньше: нет строк продаж → мёртвый запас.",
  velocity_basis: "R13/T-85: из чего считать скорость, когда своих продаж нет. «Заказы − отмены × доля выкупа» (по умолчанию) — заказы считаются ожидаемыми выкупами, поэтому новинка без выкупов не выглядит мёртвой. «Заказы × доля выкупа» — как есть, без учёта отмен. «Только выкупы» — прежнее поведение (осторожно: завышает DOC). «Старое: поле воронки / всё окно» — совсем прежняя формула, без поправки на дни в продаже.",
  orders_buyout_prior: "R13/T-85: какую долю неотменённых заказов в среднем выкупают. Используется, когда по связке ещё нельзя оценить долю по факту (мало заказов). На кабинете 5 факт ≈ 53 %, поэтому 0.5 — осторожная оценка. 0.5 значит «из 4 заказов выкупят ~2».",
  orders_buyout_prior_min_orders: "R13/T-85: со скольких неотменённых заказов в свежем срезе связки доля выкупа считается по факту (выкупы ÷ заказы без отмен), а не по значению выше. По умолчанию 10 — на меньшей выборке доля слишком шумная.",
  new_item_grace_days: "T-85 (R23): грейс-период новинки. Пока товар в продаже меньше этого числа дней (от первого остатка на складе), автопилот цену не двигает: ни вниз, ни вверх — статистики мало, а снижение сразу съедает маржу, которую товар ещё может принести. Исключение — подъём, если витрина уже ниже пола безубытка. 0 — защита выключена.",
  demand_hold_min_orders: "T-85 (R25): сколько заказов без отмен за свежий срез останавливает снижение цены. Товар покупают по текущей цене — снижать её значит отдавать маржу бесплатно. По умолчанию 2. 0 — сигнал выключен.",
  demand_hold_min_backlog: "T-85 (R25): сколько покупателей «в корзине» (добавления минус заказы) останавливает снижение цены. По умолчанию 5. 0 — сигнал выключен.",
  demand_hold_min_views: "T-85 (R25): минимальные просмотры, при которых конверсия считается сигналом спроса (вместе с «Конверсия горячего спроса ≥»). Нужно, чтобы 1 заказ на 2 просмотра не выглядел спросом. По умолчанию 20. 0 — сигнал выключен.",
  demand_hold_max_doc: "T-85 (R25): предохранитель от «вечного удержания». Если DOC выше этого значения, товар лежит мёртвым грузом и снижение цены всё же разрешается, несмотря на заказы/корзину. По умолчанию 365 дней. 0 — предохранитель выключен.",
  protect_inflight_orders: "T-85 (R24): не снижать цену, пока есть заказы «в пути» — заказано, но ещё не выкуплено и не отменено. Покупатель уже оформил по текущей цене: снижение обесценивает его покупку и срезает маржу. Защита работает, пока срез воронки свежий («Свежесть среза»).",
  inflight_max_days: "T-85 (R24): насколько свежим должен быть срез воронки, чтобы заказы «в пути» ещё считались неразрешёнными. Срез старше этого числа дней — заказы уже выкупились или отменились, защита не действует. По умолчанию 14 дней.",
  funnel_velocity_field: "R13: какое поле воронки использовать как прокси скорости: buyouts (выкупы, по умолчанию) или orders (заказы). Работает только при «Старое: поле воронки / всё окно».",
  stock_value_weight: "R15: учитывать остаток по деньгам (штуки × себестоимость), а не по штукам — 100 шт × 1000 ₽ важнее 100 шт × 100 ₽. Влияет на приоритет разгрузки через акции WB. В саму формулу DOC остаток входит по-прежнему в штуках.",
  fallback_window_days: "Окно (дней), за которое берутся фактические продажи для расчёта unit-экономики: реальная цена, комиссия, маржа, возвраты.",
  raise_pct_replenishable: "Потолок повышения цены для докупаемых товаров, % — их поднимаем аккуратно, чтобы не потерять выкупы.",
  min_rating_for_raise: "Повышение цены блокируется, если рейтинг по отзывам из воронки (1..5) ниже этого значения (сигналы с 0 трактуются как «нет данных» и не блокируют).",
  min_conv_buyout_for_raise: "Повышение блокируется, если конверсия выкупа ниже этого %, % — низкая выкупаемость = цена на пределе.",
  max_cancel_ratio_for_raise: "Повышение блокируется, если отмены/заказы выше этой доли (0..1) — спрос «мыльный».",
  max_return_rate_for_raise: "Повышение блокируется, если возвраты из детализации выше этого %, % — брак/неликвид.",
  strong_rating: "Сигнал «качества» для смелого повышения: рейтинг по отзывам (1..5) ≥ этого значения.",
  strong_buyout_conv: "Сигнал «качества»: конверсия выкупа ≥ этого значения, %.",
  strong_return_rate: "Сигнал «качества»: возвраты из детализации ≤ этого значения, %.",
  strong_margin_pct: "Сигнал «качества»: фактическая маржа из детализации ≥ этого значения, %.",
  raise_boost_pct: "Если ≥2 сильных сигналов одновременно — рост цены за шаг увеличивается на эту долю, %. Умеренный uplift, потолок цен не ломает.",
  dead_min_discount: "Порог остановки деления скидки пополам у мёртвых товаров (по умолчанию 1%): скидка 50→25→12→6→3→1 дольше не делится. Цена потихоньку «выздоравливает» и возвращается к базовой.",
  prefer_raise: "Противостояние автоскидкам WB: при прочих равных поднимать цену, а не опускать. Расширяет зону «дефицит→рост» и ужесточает зону «перезапас→снижение». Включено по умолчанию.",
  prefer_raise_bias: "Насколько сдвинуть границы DOC (доля от порогов): 0 = симметричные правила, 0.15 = дефицит ≤ 16 вместо 14, перезапас ≥ 69 вместо 60, шаг снижения ~ ×0.85.",
  cash_flow_bias: "Один коэффициент со знаком для «кассового режима» автопилота. Положительный (например +1) — срочно нужны деньги при кассовом разрыве: автопилот охотнее и глубже снижает цены, а рост цены придерживает, чтобы товар быстрее уходил. Отрицательный (например −1) — деньги есть, продажи можно притормозить: автопилот охотнее поднимает цены, снижение мягче (усиливает противовес автоскидкам). 0 — нейтрально. Влияет на границы зон DOC, глубину снижения и шаг роста цены; одинаково для WB и Ozon, применяется и в массовых действиях.",
  use_inventory: "Остаток превращается в дни запаса (DOC): DOC выше целевого → перезапас (цена вниз), DOC ниже порога дефицита → товар уходит по «горячей» схеме (цена вверх). Выключено — остаток полностью не влияет на решение.",
  use_sales: "Скорость и динамика продаж за окно: нулевые продажи N дней → «мёртвый запас» (скидка делится пополам до минимума), ускорение/замедление корректирует глубину снижения. Выключено — продажи не влияют на решение.",
  use_orders: "Витринная воронка (заказы, просмотры, корзины): много «в корзине» при высокой конверсии → «горячий» спрос (можно поднимать цену даже в дефиците), интерес без покупок → товар пропускаем. Выключено — воронка не влияет на решение.",
  use_margin: "Фактическая выручка и маржа: из детализации считается точка безубыточности и «пол цены» (себестоимость+логистика+комиссия+хранение+запас маржи). Ниже пола цена не уходит. Выключено — нехватка финансовых данных не блокирует решение, но цена может уйти в убыток.",
  use_replenishable: "Пополняемый ли товар (Windows «докупаемость»): регулярные поставки → поднимаем умеренно и плавно, последние единицы → можно смелее реагировать на дефицит. Выключено — различие докупаемых/последних единиц игнорируется.",
  use_season: "Сезонность/тренд продаж: скорость экстраполируется по динамике (рост/падение → будущая скорость), глубина снижения корректируется. Играет роль в «мёртвый»/«перезапас» расчётах. Выключено — тренд не учитывается вовсе.",
  use_quality: "Качество спроса: рейтинг магазина, конверсия выкупа, доля отмен и возвратов из детализации. Плохие показатели блокируют повышение цены; ≥2 сильных сигналов — «качество» добавляет uplift к росту. Выключено — качество не ограничивает повышение (по умолчанию выкл.).",
  use_returns: "Защита от «мыльного» спроса: когда доля возвратов/отмен превышает порог, продажи считаются шумными и товар не трогаем (повышение/снижение замораживается). Выключено — эта защита не действует (по умолчанию выкл.).",
  use_reviews: "Рейтинг по отзывам из воронки продаж (1..5): высокий рейтинг = ценный товар, скидку при снижении не раздаём (см. «Спрос и воронка» → «Рейтинг по отзывам ≥»). Выключено — рейтинг не ограничивает скидку.",
  promo_enabled: "Учитывать акции WB в автопилоте. Два эффекта. (1) Добор участия: если скидка не дотягивает до следующего ranging-тира лучшей акции, несколько товаров (наименее рентабельные → больший остаток → медленнее оборот) получают +«Шаг скидки» п.п. WB отбирает товары в автоакции сам, поэтому это НЕ попытка набрать участие — лишь локальный добор. (2) Потолок (R19): автопилот не опускает скидку глубже, чем рекомендует акция WB (planDiscount из «номенклатуры акции» — доступно только для обычных акций, у автоакций WB этих данных не отдаёт). Без галки акции лишь показываются инфо, скидка не трогается.",
  promo_push_pct: "На сколько п.п. поднять скидку отобранному товару (по умолчанию 2). Суммарное падение скидки за проход при этом всё равно ограничено общим лимитом «Максимальное снижение, %».",
  promo_max_beyond_floor_pp: "Сколько п.п. целевой скидке разрешено опуститься ниже порога безубыточности ради разгрузки (по умолчанию 5). Потолок «Максимальная скидка» при этом сохраняется — глубже него разгрузка не идёт.",
  promo_max_rows: "Сколько товаров максимум разгружать за один проход (по умолчанию 30). Если подходящих товаров больше — берутся самые «жертвенные» по оценке.",
  promo_min_stale_days: "Товары с продажами недавле этого срока разгрузкой не трогаются (по умолчанию 30 дн.). Увеличьте, если хотите разгружать только совсем остывшие позиции.",
  promo_protect_velocity: "Защита живых товаров: если сбыт быстрее этого значения (шт/дн), разгрузка товар не трогает (по умолчанию 0.5). Поставьте 0, чтобы отключить защиту и резать всё, что прошло порог залежалось.",
  promo_keep_enabled: "T-76: при повышении цены не выбивать товар из выгодных акций WB. Акция держит товар, пока витринная цена ≤ порога «до N ₽» (плановая цена). Автопилот не поднимает цену выше порога самой низкой сохраняемой акции с запасом «Запас под порогом». Выключено — ограничение повышения не действует, колонки-подсказки остаются.",
  promo_keep_gap_pct: "Запас под порогом акции, % (по умолчанию 5). Цена останавливается не на самом пороге, а на 5% ниже — чтобы округления и скачки витрины не выбили товар из акции. 0 — держаться ровно на пороге.",
  promo_keep_min_margin_pct: "Если сохранение акции делает цену убыточной (маржа при целевой цене ниже этого значения, %), акция не сохраняется — повышение идёт как решил автопилот. 0 — сохранять акцию, пока цена не убыточна.",
  promo_keep_warn_days: "С какого возраста загруженных порогов автопилот напоминает обновить Excel из ЛК (дней, по умолчанию 7). Само правило продолжает работать до «Срок действия порогов».",
  promo_keep_expire_days: "Сколько дней действуют загруженные пороги (по умолчанию 30 — столько же живёт дата загрузки в ЛК). Старше — пороги не применяются, пока не загрузите свежий Excel.",
  deposit_annual_pct: "T-95: минимально приемлемая годовая доходность капитала, %. Ориентир — банковский депозит (~20%). Товар с доходностью ниже ориентира помечается как неинтересный; средняя по фирме ниже ориентира — сигнал обратить внимание.",
  overprice_ratio_gate: "T-95: порог «дорогой товар», как отношение текущей цены к полной себестоимости. Полная себестоимость = закупка + комиссия МП + логистика + хранение + прочие удержания/штрафы. Если цена ≥ порога и спрос слабый/продаж нет, автопилот не залипает на защите ценности и разрешает аккуратное снижение до приемлемой маржи.",
  overprice_target_margin_pct: "T-95: целевая маржа для дорогого/слабого товара, %. По умолчанию ~2× депозитного ориентира (40%). Автопилот снижает не в ноль и не ниже пола, а до уровня, где товар снова может продаваться при приемлемой марже.",
  promo_plan_allow_below_unprofitable: "T-95: опционально разрешить углубить скидку ниже плана WB для дорогого/слабого товара. По умолчанию выключено: участие в акции WB обычно важнее. Включайте только осознанно — есть риск потери участия в акции.",
  promo_plan_below_max_pp: "T-95: максимальный допуск ниже плана WB, п.п., если опция выше включена. Ограничивает риск: скидку можно углубить только немного (например на 2 п.п.), а не демпинговать.",
};

const PRICING_ACTION = {
  RAISE: { txt: "поднять цену", cls: "p-raise" },
  LOWER: { txt: "снизить цену", cls: "p-lower" },
  HALVE: { txt: "скидка ÷2", cls: "p-halve" },
  HOLD: { txt: "держать", cls: "p-hold" },
  SKIP: { txt: "пропустить", cls: "p-skip" },
  MIN: { txt: "минимальная цена", cls: "p-min" },
  MINPRICE: { txt: "шаблон мин. цены автоакций", cls: "p-min" },
};

function actionCell(v) {
  const a = PRICING_ACTION[v];
  return a ? `<span class="tag p-tag ${a.cls}">${a.txt}</span>` : (v || "—");
}

// Подсветка целевой скидки: дельта к текущей. Скидка падает (d<0) → цена вверх (▲, зелёный),
// растёт (d>0) → скидка больше, цена вниз (▼, красный); мелкая дельта (<0.5 п.п.) — жёлтая (→).
function targetDiscCell(v, r) {
  if (v == null) return "—";
  const cur = Number(r && r.current_discount);
  const d = isNaN(cur) ? 0 : Number(v) - cur;
  const mag = Math.abs(d);
  let arrow = "", cls = "";
  if (d !== 0) {
    if (mag < 0.5) { arrow = "→ "; cls = "warn"; }
    else if (d < 0) { arrow = "▲ "; cls = "pos"; }
    else { arrow = "▼ "; cls = "neg"; }
  }
  return arrow ? `<span class="${cls}">${arrow}${fmt(v)}%</span>` : fmt(v) + "%";
}
// Подсветка целевой цены: дельта к текущей цене. Дороже (d>0) → ▲ зелёный, дешевле (d<0) → ▼ красный,
// дельта <0.5% от текущей цены — жёлтая (→).
function targetVisCell(v, r) {
  if (v == null) return "—";
  const base = Number(r && r.current_vis);
  const d = isNaN(base) || base === 0 ? 0 : Number(v) - base;
  const mag = d === 0 ? 0 : Math.abs(d) / Math.abs(base);
  let arrow = "", cls = "";
  if (d !== 0) {
    if (mag < 0.005) { arrow = "→ "; cls = "warn"; }
    else if (d > 0) { arrow = "▲ "; cls = "pos"; }
    else { arrow = "▼ "; cls = "neg"; }
  }
  return arrow ? `<span class="${cls}">${arrow}${fmtMoney(v)}</span>` : fmtMoney(v);
}

// Подсветка дельты скидки (целевая − текущая): скидка растёт (d>0) → цена вниз (▼, красный),
// падает (d<0) → цена вверх (▲, зелёный); мелкая дельта (<0.5 п.п.) — жёлтая (→).
function deltaDiscCell(v, r) {
  if (v == null) return "—";
  const d = Number(v);
  const mag = Math.abs(d);
  let arrow = "", cls = "";
  if (d !== 0) {
    if (mag < 0.5) { arrow = "→ "; cls = "warn"; }
    else if (d < 0) { arrow = "▲ "; cls = "pos"; }
    else { arrow = "▼ "; cls = "neg"; }
  }
  const s = (d > 0 ? "+" : "") + fmtFloat(d, 1) + "%";
  return arrow ? `<span class="${cls}">${arrow}${s}</span>` : s;
}

// Вклад акции WB в целевую скидку, п.п. Ноль у подавляющего большинства строк —
// показываем тире, чтобы колонка не пестрела «0.0». Знак цвета как у дельты скидки:
// скидка растёт → цена вниз (красный), падает → цена вверх (зелёный).
function promoDeltaCell(v) {
  if (v == null) return "—";
  const d = Number(v);
  if (!isFinite(d) || Math.abs(d) < 0.05) return "—";
  const s = (d > 0 ? "+" : "") + fmtFloat(d, 1) + " п.п.";
  return d > 0 ? `<span class="neg">${s}</span>` : `<span class="pos">${s}</span>`;
}

// Полнота оценки жертвенности: WB не отдаёт данные по участию конкретного
// артикула, а часть сигналов (остаток своего склада, история продаж) у нас
// есть не по всем товарам. Показываем это явно, чтобы «решение» не читалось
// как точный расчёт.
function promoConfidenceCell(v) {
  if (v == null) return "—";
  return v === "full" ? "<span class='pos'>полная</span>"
    : "<span style='color:#b8860b'>по фолбэку</span>";
}

// T-81: себестоимость строки автопилота. «~» перед суммой = в каталоге не
// задана, взята средняя по соседям (группа → наименование → префикс артикула).
// В тултипе — откуда цифра и по скольким товарам усреднили.
const COST_SOURCE_LABELS = {
  group: "группа",
  name: "наименование",
  prefix: "префикс артикула",
};
function costCell(v, r) {
  const est = !!(r && r.net_cost_est);
  const n = Number(v);
  if (!est && !(n > 0)) return "—";
  if (!est) return fmtMoney(n);
  const src = COST_SOURCE_LABELS[r.cost_source] || "соседи";
  const tip = "В каталоге себестоимость не указана. Оценка — средняя по " +
    fmt(r.cost_peers || 0) + " товарам: " + src + " «" + (r.cost_basis || "—") +
    "». В каталог не пишется, пол от неё в минимальные цены WB не уходит.";
  return '<span class="est" title="' + escapeHtml(tip) + '">~' + fmtMoney(n) + "</span>";
}

// Прибыль по товару: маржа с единицы (руб) + рентабельность от выручки (%).
// v = margin_per_one (руб/шт), r.margin_pct — процент от выручки.
function profitCell(v, r) {
  if (v == null) return "—";
  const n = Number(v);
  if (!isFinite(n) || !n) return "—";
  const p = Number(r && r.margin_pct);
  return fmtMoney(n) + (isFinite(p) && p ? " <span style='opacity:.65'>· " + fmt(p) + "%</span>" : "");
}

// Исключение строки из отправки в WB. Обычная колонка таблицы: стоит сразу
// после «Артикул WB» и участвует в «Виде таблицы» (скрытие/перетаскивание).
// Подпись нужна панели колонок и Excel-словарю; в шапке таблицы вместо текста
// рисуется чекбокс «все» — через head.
const pricingExcludeHeader = {
  k: "_excl", label: "Не применять в WB", noSort: true, noFilter: true, pinned: true, tdCls: "pricing-exclude-col",
  head: '<input type="checkbox" class="pricing-exclude-all" aria-label="Не применять в WB все отфильтрованные строки" title="Не применять в WB все отфильтрованные строки">',
  render: (v, r) => {
    const k = pricingExcludedKey(r);
    if (!k) return "";
    return '<input type="checkbox" class="pricing-exclude-row" data-excl-key="' +
      escapeHtml(k) + '" aria-label="Не применять ' + escapeHtml(k) + ' в WB"' +
      (pricingIsExcluded(r) ? " checked" : "") +
      ' title="Если отмечено, строка не отправляется в WB при применении цен">';
  },
  tip: "Галочка = не отправлять артикул в WB. Действует на основное «Применить», минимальные цены и шаблон автоакций. Состояние сохраняется при фильтрации и пересчёте.",
};

// Ручной сдвиг «Дельты скидки» перед отправкой в WB. Значение хранится по
// артикулу в localStorage, поэтому переживает фильтрацию, сортировку и
// пересчёт рекомендаций. Число без суффикса — ± п.п.; число с «%» —
// относительное изменение дельты (50% → дельта ×1.5: 3 → 4.5).
// WB принимает только целые проценты — дробная часть отбрасывается при
// отправке (это общее поведение автопилота, а не только ручного сдвига).
const pricingShiftHeader = {
  k: "_shift", label: "Дельта сдвиг", noSort: true, noFilter: true, tdCls: "pricing-shift-col",
  head: '<div class="pricing-shift-head">' +
    '<input type="text" class="pricing-shift-all" placeholder="всем" ' +
      'aria-label="Сдвиг дельты для всех отфильтрованных строк" ' +
      'title="Ввести число = ±п.п. или 50% = ×1.5 дельты. Enter применит сдвиг ко всем отфильтрованным строкам.">' +
    '<button type="button" class="btn btn-sm pricing-shift-clear" ' +
      'title="Сбросить сдвиг у всех текущих отфильтрованных строк">×</button></div>',
  render: (v, r) => {
    const k = pricingExcludedKey(r);
    if (!k) return "";
    const empty = r.target_discount == null;
    return '<input type="text" class="pricing-shift-inp" data-shift-key="' +
      escapeHtml(k) + '" value="' + escapeHtml(pricingShiftRaw(r)) +
      '" placeholder="±п.п. / %" title="' +
      (empty
        ? 'Нет решения автопилота — сдвиг от текущей скидки: 2 → +2 п.п.; 50% → скидка ×1,5. Строка станет активной для применения.'
        : 'Число = ±п.п. к дельте; 50% = увеличить дельту на 50% (3 → 4,5); -50% = уменьшить вдвое.') +
      ' Enter или перевод фокуса сохраняет значение.">';
  },
  tip: "Ручная корректировка «Дельты скидки» перед применением: число = ±п.п. (2 → дельта 3% станет 5%), число с % = относительно (50% → дельта 3% станет 4,5%). У строк без решения («держать», пропуск) базой служит текущая скидка: 2 → +2 п.п. к ней, 50% → скидка ×1,5; такие строки становятся активными для «Применить в WB». Поле в шапке применяет сдвиг ко всем отфильтрованным строкам, «×» — сбрасывает его. Значения сохраняются по артикулу при фильтрации и пересчёте. WB принимает целые проценты 0..99.",
};

const pricingHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text , pinned: true, tip: "Артикул каталога в верхнем регистре. В расчёт попадают только товары с карточкой WB (есть nmID) и с хоть каким-то сигналом жизни."},
  { k: "nm_id", label: "Артикул WB", render: cellFmts.text , pinned: true, tip: "Код номенклатуры WB. Именно по нему автопилот меняет скидку через WB API; базовая цена не трогается."},
  pricingExcludeHeader,
  { k: "target_discount", label: "Целевая скидка, %", num: true, render: targetDiscCell , tip: "Рекомендуемая скидка по правилам R1-R10: зависит от покрытия остатка (DOC), спроса, конверсии, рейтинга и рентабельности. Ограничена ценой безубыточности и потолком скидки."},
  { k: "current_discount", label: "Скидка сейчас, %", num: true, render: (v) => v == null ? "—" : fmt(v) + "%" , tip: "Текущая скидка в карточке WB (поле discount из прайса). Если скидка не задана, берётся из расчёта цены со скидкой."},
  { k: "delta_discount", label: "Дельта скидки", num: true, render: deltaDiscCell , tip: "Целевая минус текущая, п.п.: плюс = увеличить скидку (снизить цену), минус = поднять цену. С учётом ручного сдвига; у строк без решения («держать») он появляется после ввода сдвига."},
  pricingShiftHeader,
  { k: "main_delta_pct", label: "Влияние главной, %", num: true, render: (v) => v == null || v === "" ? "—" : Number(v).toFixed(1) + "%" , tip: "T-33: насколько главная связка подняла витринную цену этого товара (Δ%). Локальная цена поднимается как минимум на половину от этого значения (main_influence_pct), никогда не снижается против главной. Пусто — товар главной не поднимался."},
  { k: "target_vis", label: "Целевая цена, руб", num: true, render: targetVisCell , tip: "Цена для покупателя при целевой скидке = базовая цена × (1 − скидка/100). Ниже точки безубыточности автопилот не опускает."},
  { k: "margin_per_one", label: "Прибыль/шт, руб", num: true, render: profitCell , tip: "Фактическая прибыль с единицы по детализации продаж WB за окно: прибыль ÷ проданные штуки. Рядом в скобках — рентабельность от выручки."},
  { k: "margin_gross", label: "Маржа, до себестоимости, руб", num: true, render: cellFmts.moneyZero , tip: "T-86: сумма за выбранный период из детализации продаж WB — к перечислению минус логистика, хранение и услуги, но БЕЗ вычета себестоимости. Те же цифры, что в колонке «Маржа, до себестоимости» вкладки «Детализация продаж WB». Пусто, если детализация за период не загружена."},
  { k: "margin", label: "Прибыль, руб", num: true, render: cellFmts.moneyZero , tip: "T-86: сумма за выбранный период из детализации продаж WB — маржи до себестоимости минус себестоимость проданных штук. Те же цифры, что в колонке «Прибыль» вкладки «Детализация продаж WB». Пусто, если детализация за период не загружена."},
  { k: "current_vis", label: "Цена сейчас, руб", num: true, render: cellFmts.money , tip: "Действующая цена покупателя = базовая цена WB × (1 − текущая скидка/100). Сравните с целевой ценой, чтобы увидеть эффект решения."},
  { k: "net_cost", label: "Себестоимость", num: true, render: costCell , tip: "Себестоимость единицы из каталога. «~» = в каталоге не задана, взята средняя по соседям (группа → наименование → префикс артикула) — наведите на сумму, чтобы увидеть источник и число товаров. Оценка не пишется в каталог и не уходит в минимальные цены WB."},
  { k: "value", label: "Ценность", num: true, render: cellFmts.moneyZero , tip: "Ценность единицы (pure_value) из каталога товаров. Отношение ценность/себестоимость тормозит снижение цены: чем ценнее товар относительно себестоимости, тем меньше автопилот увеличивает скидку (при value ≥ value_ratio_high × себестоимости — не увеличивает вовсе)."},
  { k: "supplier", label: "Поставщик", render: cellFmts.text , tip: "Поставщик товара из каталога (колонка «Поставщик» файла products.xlsx)."},
  { k: "avg_price", label: "Ср. цена факт, руб", num: true, render: cellFmts.money , tip: "Средняя цена заказа из воронки продаж WB за срез. Если воронки нет, в расчётах она заменяется витринной ценой, и защита «цена ниже себестоимости» ослабевает."},
  { k: "stock", label: "Остаток", num: true, render: cellFmts.int , tip: "Остаток WB на складе по последнему срезу стоков (без «в пути»). Нет данных об остатках = автопилот пропускает товар (SKIP)."},
  { k: "in_way", label: "В пути", num: true, render: cellFmts.int , tip: "Товар «в пути» на склад WB (inWayToClient + inWayFromClient) по последнему срезу стоков. В остаток и в ценность остатка не входит."},
  { k: "stock_value", label: "Остаток, себест.", num: true, render: cellFmts.moneyZero , tip: "Ценность остатка = остаток × себестоимость. R15: при разгрузке акциями приоритет отдаётся товарам с большей замороженной суммой, а не с большим числом штук."},
  { k: "views", label: "Просмотры", num: true, render: cellFmts.int , tip: "Просмотры карточки за срез воронки (openCount)." },
  { k: "adds", label: "Добавления в корзину", num: true, render: cellFmts.int , tip: "Добавления в корзину за срез воронки (cartCount), шт." },
  { k: "orders", label: "Заказы", num: true, render: cellFmts.int , tip: "Заказы за срез воронки (orderCount), шт." },
  { k: "cancelled", label: "Отмены", num: true, render: cellFmts.int , tip: "Отменённые заказы за срез воронки (cancelCount), шт." },
  { k: "days_in_sale", label: "В продаже, дн.", num: true, render: cellFmts.int , tip: "T-85: сколько дней товар в продаже — от первого остатка на складе. Пока товар новее «Грейс-периода новинки», автопилот цену не двигает: статистики мало." },
  { k: "orders_net", label: "Заказов без отмен", num: true, render: cellFmts.int , tip: "T-85: заказы минус отмены за срез воронки. Отменённые заказы спросом не считаются, поэтому из них считается скорость и защита от снижения цены." },
  { k: "inflight", label: "Ждут выкупа", num: true, render: cellFmts.int , tip: "T-85: заказано, но ещё не выкуплено и не отменено. Пока такие заказы есть, цену не снижаем: покупатель уже оформил по текущей цене." },
  { k: "buyouts", label: "Выкупы, шт", num: true, render: cellFmts.int , tip: "Выкупы за срез воронки продаж: заказы, которые покупатель забрал. Отличаются от заказов из-за отмен и невыкупов."},
  { k: "backlog", label: "В корзине", num: true, render: cellFmts.int , tip: "Добавления в корзину минус заказы, не меньше нуля: спрос есть, а сделки нет. Используется как сигнал «много в корзинах, но не покупают»."},
  { k: "conv_pct", label: "Конверсия, %", num: true, render: cellFmts.pct , tip: "Заказы ÷ просмотры × 100 по воронке. Ниже 0,7% автопилот не увеличивает скидку, при большом «в корзине» — пропускает товар."},
  { k: "demand_strength", label: "Сила спроса", num: true, render: (v) => v == null ? "—" : Number(v).toFixed(2) , tip: "T-46: насколько силён подтверждённый спрос, 0…1. Складывается из конверсии заказов (заказы ÷ просмотры, вес 0.65) и доли «в корзине» относительно просмотров (вес 0.35). Масштабирует подъём цены в правиле R12: 0 — базовый demand_raise_pct, 1 — потолок demand_raise_pct_max."},
  { k: "conv_to_cart_percent", label: "Просмотр→Корзина, %", num: true, render: cellFmts.pct , tip: "Конверсия просмотр → корзина по воронке WB." },
  { k: "conv_cart_to_order_percent", label: "Корзина→Заказ, %", num: true, render: cellFmts.pct , tip: "Конверсия корзина → заказ по воронке WB." },
  { k: "avg_orders_per_day", label: "Заказов в день", num: true, render: cellFmts.num , tip: "Среднее число заказов в день по воронке WB." },
  { k: "margin_pct", label: "Маржа факт, % от выручки", num: true, render: cellFmts.pct , tip: "Рентабельность за окно по детализации: прибыль ÷ выручка × 100. Проверяйте согласованность с полем прибыли на единицу."},
  { k: "feedback_rating", label: "Рейтинг по отзывам", num: true, render: (v) => v == null ? "—" : Number(v).toFixed(2) , tip: "Средняя оценка по отзывам покупателей 1..5 из воронки (product.feedbackRating). Ключевой сигнал качества: ниже порога автопилот не поднимает цену, высокому «ценному» товару не увеличивает скидку."},
  { k: "action", label: "Решение", render: actionCell , tip: "Итоговое действие: RAISE — снизить скидку (поднять цену), LOWER — увеличить скидку, HALVE — пополам для мёртвых товаров, HOLD — не менять, SKIP — пропустить (нет данных, кулдаун, отказы по качеству)."},
  { k: "reason", label: "Причина", render: cellFmts.reasonShort , tip: "Краткое объяснение решения (до 100 символов); полный текст с «расчётом» — при наведении на ячейку: правило, пол и его источник (unit-экономика / средние связки / каталог / оценка соседей), витрина и скидка, потолок, остаток/скорость/DOC, цель, дельта и маржа."},
  { k: "name", label: "Наименование", render: cellFmts.text , tip: "Наименование товара из каталога products."},
  { k: "stock_wb", label: "Остаток WB", num: true, render: cellFmts.int , tip: "Остаток WB из воронки продаж (product.stocks.wb) — снимок на дату среза. Может отличаться от колонки «Остаток», взятой из последнего среза стоков."},
  { k: "doc", label: "DOC, дн", num: true, render: (v) => v == null ? "—" : fmt(v) , tip: "Покрытие остатка продажами: остаток ÷ скорость (шт/дн). Ниже нижней границы — дефицит, выше верхней — перезапас, вокруг целевого — шаг в любую сторону."},
  { k: "velocity", label: "v, шт/дн", num: true, render: (v) => v == null ? "—" : Number(v).toFixed(1) , tip: "Скорость продаж за окно: (продажи − возвраты) ÷ число дней окна. Ноль = продаж нет, автопилот считает товар мёртвым."},
  { k: "trend", label: "Тренд", num: true, render: (v) => v == null ? "—" : (v && v > 1 ? "<span class='pos'>▲ " : v && v < 1 ? "<span class='neg'>▼ " : "<span>") + (v || 0).toFixed(2) + "</span>" , tip: "Скорость текущего окна ÷ скорость предыдущего. Больше 1 — рост, меньше 1 — спад. Используется в сезонной поправке прогноза скорости."},
  { k: "conv_buyout_percent", label: "Конв. выкупа, %", num: true, render: cellFmts.pct , tip: "Конверсия выкупа из воронки WB: доля выкупов среди заказов. Ниже 40% автопилот не поднимает цену — спрос ненадёжный."},
  { k: "cancel_sum", label: "Отмены, руб", num: true, render: cellFmts.money , tip: "Сумма отменённых заказов из воронки, ₽. Рост вместе с заказами — сигнал мыльного спроса."},
  { k: "add_to_wishlist", label: "В избранное", num: true, render: cellFmts.int , tip: "Добавления в избранное и закладки за срез воронки. Интерес без заказа — повод не давать лишнюю скидку."},
  { k: "return_rate", label: "Возвраты, %", num: true, render: cellFmts.pct , tip: "Доля возвратов по детализации: возвраты ÷ (продажи + возвраты) × 100. Выше порога автопилот блокирует повышение цены как брак/неликвид."},
  { k: "margin_pct_at_target", label: "Маржа при цели, %", num: true, render: cellFmts.pct , tip: "Прогноз прибыли с единицы при целевой цене, %: (цена × (1 − комиссия) − логистика − хранение − услуги − себестоимость) ÷ цена. Пусто, если нет unit-экономики."},
  { k: "annual_yield_pct", label: "Доходн./год, %", num: true, render: (v) => {
      if (v == null || v === "") return "—";
      const n = Number(v);
      const cls = n < 0 ? "neg" : (n < 20 ? "warn" : "pos");
      const title = "Оценка годовой доходности капитала: прибыль/шт × оборот×365 / полная себестоимость. Ориентир депозита ~20% годовых.";
      return `<span class="${cls}" title="${title}">${fmt(n)}%</span>`;
    }, tip: "T-95: оценка годовой доходности капитала. Прибыль/шт × оборот в год / полная себестоимость (закупка+комиссия+логистика+хранение+прочие удержания/штрафы). Ниже 20% — слабее банковского депозита; такой товар требует внимания." },
  { k: "promo_count", label: "Акций WB", num: true, render: (v) => v == null || !v ? "—" : fmt(v) , tip: "Сколько действующих акций WB (Календарь акций) открыто на этот период. Если 0 — промо-инфо пустое, разгрузка не срабатывает."},
  { k: "promo_names", label: "Акции WB", render: cellFmts.text , tip: "Названия активных акций (до трёх, дальше — многоточие). Справочно: какие акции берутся в расчёт при разгрузке."},
  { k: "promo_part_pct", label: "Участие в акции, %", num: true, render: (v) => v == null || !v ? "—" : fmt(v) + "%" , tip: "Доля НАШИХ товаров в акции — так это считает WB (в_promo ÷ (в_promo + не_в_промо)). Это НЕ процент скидки и не показатель конкретного артикула."},
  { k: "promo_tier_pct", label: "Доля для след. буста, %", num: true, render: (v) => v == null ? "—" : fmt(v) + "%" , tip: "ParticipationRate следующей ступени акции: доля наших товаров, которую WB хочет видеть в акции, чтобы дать буст. Не порог скидки и не цель правила — повлиять на неё выбором товаров нельзя, WB отбирает товары сам."},
  { k: "promo_tier_boost", label: "Буст след. ступени", num: true, render: (v) => v == null ? "—" : "×" + (Number(v) % 1 === 0 ? Number(v) : Number(v).toFixed(1)) , tip: "Буст, который даст следующая ступень акции. Достаётся ВСЕМ участникам акции, а не отдельному товару — поэтому своей «ступени» у строки нет."},
  { k: "promo_need_rows", label: "Надо в акцию, шт", num: true, render: (v) => v == null ? "—" : fmt(v) , tip: "Сколько наших товаров WB не хватает до следующего буста: нужная доля × ПУЛ WB (в_промо + не_в_промо) − уже в промо. Справочная цифра: раньше считалось от числа всех наших товаров, что завышало оценку в разы."},
  { k: "promo_cap_pct", label: "Бустинг WB, %", num: true, render: (v) => v == null ? "—" : fmt(v) + "%" , tip: "Бустинг скидки самой акции из описания WB («промо-скидка не более N%»). Справочно; автопилот свой потолок считает от безубытка."},
  { k: "promo_push_applied", label: "Разгружен", render: (v) => v ? "<span class='pos'>да</span>" : "—" , tip: "Правило разгрузки выбрало этот товар: скидка увеличена на шаг promo_push_pct ради продажи залежалого."},
  { k: "promo_delta_discount", label: "Вклад разгрузки, п.п.", num: true, render: promoDeltaCell , tip: "На сколько п.п. разгрузка подняла целевую скидку сверх решения остальных правил. Общая «Дельта скидки» остаётся суммой всех правил."},
  { k: "promo_score", label: "Оценка", num: true, render: (v) => v == null ? "—" : Number(v).toFixed(2) , tip: "Оценка жертвенности 0…2.6: дольше без продаж (до 1.0) + дешевле резать по себестоимости (до 0.6) + больше лежит на складе (до 1.0). Больше = товар лучше подходит под разгрузку."},
  { k: "promo_score_confidence", label: "Полнота оценки", render: promoConfidenceCell , tip: "«Полная» — все сигналы взяты точными значениями. «По фолбэку» — часть данных отсутствовала (например, свой склад не заведён, продаж не было вовсе), оценка приблизительная."},
  { k: "promo_plan_pct", label: "WB просит скидку, %", num: true, render: (v) => v == null ? "—" : fmt(v) + "%" , tip: "Рекомендованная WB скидка (planDiscount из «номенклатуры акции»): максимальная по активным обычным акциям, в которых этот товар есть — как участник или как подходящий кандидат. У автоакций WB этих данных не отдаёт. При включённом «учитывать акции» автопилот не опускает скидку глубже этой цифры (правило R19)."},
  { k: "promo_cap_applied", label: "Ограничено акцией", render: (v) => v ? "<span class='neg'>да</span>" : "—" , tip: "Правило R19 сработало: автопилот хотел скидку глубже, чем рекомендует акция WB, и остановился на плане WB. Товар, уже сидящий глубже рекомендации, не поднимается — потолок только предотвращает углубление."},
  { k: "promo_limit_count", label: "Акций по порогам, шт", num: true, tip: "T-76: в скольких акциях WB товар участвует сейчас — по загруженным порогам «до N ₽» (плановая цена). Акция держит товар, пока витринная цена ≤ порога. Источник — Excel из ЛК (автоакции) и API обычных акций."},
  { k: "promo_limit_keep", label: "Сохраняется акций, шт", num: true, tip: "T-76: сколько акций останется при целевой цене автопилота. Повышение ограничивается порогом самой низкой сохраняемой акции с запасом promo_keep_gap_pct (5%). Выход — только из наименее выгодных акций."},
  { k: "promo_limit_total", label: "Порогов загружено, шт", num: true, tip: "T-76: сколько всего порогов «до N ₽» загружено для этого товара (разные акции могут иметь разные пороги)."},
  { k: "promo_limit_price", label: "Порог акции, руб", num: true, render: cellFmts.moneyZero, tip: "T-76: плановая цена WB (порог «до N ₽»), которую удерживает автопилот: выше неё товар выпал бы из акции. Выбирается самый низкий порог, проходящий с запасом promo_keep_gap_pct."},
  { k: "promo_limit_applied", label: "Цена из-за акции", render: (v) => v ? "<span class='neg'>да</span>" : "—" , tip: "T-76: правило R20 сработало — повышение цены ограничено порогом акции WB. Если цель поднялась бы выше порога, цена остановлена на нём (акции сохранены)."},
  { k: "promo_limit_age_days", label: "Порогам, дн", num: true, tip: "T-76: возраст загруженных порогов, дней. В ЛК дата загрузки живёт 30 дней; старше promo_keep_expire_days не применяются. Старше promo_keep_warn_days — автопилот напоминает обновить Excel."},
  { k: "promo_limit_source", label: "Источник порогов", render: (v) => v === "excel" ? "Excel ЛК" : v === "api" ? "API" : v === "excel+api" ? "Excel+API" : "—", tip: "T-76: откуда порог: Excel ЛК (единственный источник для автоакций) или API обычных акций (planPrice участников inAction=true)."},
  { k: "last_sale_days_ago", label: "Дней без продаж", num: true, render: (v) => v == null ? "—" : (Number(v) >= 9999 ? "никогда" : fmt(v)) , tip: "Дней с последней продажи товара. Основной сигнал разгрузки: чем больше, тем сильнее товар просится на распродажу. «никогда» = продаж не было вовсе (или новинка без данных)."},
  { k: "revenue_per_one", label: "Ср. чек, руб", num: true, render: cellFmts.money , tip: "Фактическая цена продажи по детализации WB: выручка ÷ проданные штуки, ₽."},
  { k: "income_per_one", label: "К переч./шт, руб", num: true, render: cellFmts.money , tip: "К перечислению на единицу по детализации WB: сколько денег за одну проданную штуку получает продавец."},
  { k: "commission_per_one", label: "Комиссия/шт, руб", num: true, render: cellFmts.money , tip: "Комиссия КВВ на единицу по детализации WB. Учтена в расчёте пола безубыточности через долю комиссии в выручке."},
  { k: "logistics_per_one", label: "Логистика/шт, руб", num: true, render: cellFmts.money , tip: "Логистика (туда и обратно) на единицу по детализации WB. Входит в формулу минимальной цены."},
  { k: "storage_per_one", label: "Хранение/шт, руб", num: true, render: cellFmts.money , tip: "Хранение на единицу по детализации WB, включая оценку безартикульных плат. Тоже входит в формулу минимальной цены."},
  { k: "price", label: "Цена базовая, руб", num: true, render: cellFmts.money , tip: "Базовая цена карточки WB (price из прайса), от неё считается витринная цена со скидкой."},
  { k: "floor_price", label: "Пол (break-even), руб", num: true, render: (v, r) => {
    if (v == null) return "—";
    const src = r && r.floor_source;
    const est = !!src && src !== "unit_econ";
    const label = { cabinet: "средние по связке", settings: "значения по умолчанию",
      est_cost: "оценка себестоимости", net_cost: "себестоимость без расходов" }[src] || src || "";
    const mark = est
      ? ' <span class="est" title="Пол посчитан по источнику «' + escapeHtml(label) +
        '», а не по собственной unit-экономике строки">~</span>'
      : "";
    return cellFmts.money(v) + mark;
  }, tip: "Минимальная цена безубыточности: (себестоимость + логистика + хранение + услуги) ÷ (1 − комиссия% − «Минимальная маржа»%), ₽/шт. Источник цифр: собственная unit-экономика строки → средние по связке за окно «Средние за, дн» → значения по умолчанию. «~» = пол не по собственной unit-экономике; он тоже уходит в «Минимальные цены», а число таких строк показывается в подтверждении отправки."},
  { k: "minpromo_price", label: "Мин. цена автоакций, руб", num: true, render: (v, r) => {
    if (v == null) return "—";
    const mark = r.minpromo_bound ? ' <span class="mp-warn" title="Значение упёрлось в границу ' + (r.minpromo_bound === "min" ? "мин. " : "макс. ") + 'от текущей цены (minpromo_min/max_pct)">⚠</span>' : "";
    return cellFmts.money(v) + mark;
  }, tip: "ГРАНИЦА для автоакций WB: ниже неё маркетплейс не должен опускать цену. Это НЕ фактическая цена и НЕ пол безубыточности автопилота — формулой и запасом управляет отдельный селектор «Мин. цена автоакций ▾». По умолчанию = пол безубыточности + запас, округление вверх. Значение зажимается в границы minpromo_min_pct..maxpromo_max_pct от текущей цены; ⚠ = упёрлось в границу. Загружается в WB файлом (шаблон «Минимальные цены и блокировки для автоакций»), потому что метода API у WB нет; действует 30 дней с даты загрузки."},
  { k: "eff", label: "База расчёта, руб", num: true, render: cellFmts.money , tip: "Цена, от которой считается целевая скидка: витринная или ср. цена факт (если воронки нет)."},
  { k: "max_discount_item", label: "Макс. скидка, %", num: true, render: (v) => v == null ? "—" : fmt(v) + "%" , tip: "Потолок скидки для этого товара, % — ограничение правила, ниже которого цена не опускается."},
  { k: "status", label: "Статус", render: cellFmts.text , tip: "Статус товара в расчёте цен — те же значения, что в служебной колонке решений."},
  { k: "replenishable", label: "Докупаемый", render: (v) => v ? "да" : "нет" , tip: "Флаг каталога «докупаемый»: дефицитный товар автопилот не спешит удорожать."},
  { k: "detail_sells", label: "Продано в детализации, шт", num: true, render: cellFmts.int , tip: "Продано по детализации продаж WB за окно, шт."},
  { k: "detail_returns_qty", label: "Возвращено в детализации, шт", num: true, render: cellFmts.int , tip: "Возвраты по детализации продаж WB за окно, шт."},
];

// Автопилот цен Ozon (price-based, по базовому артикулу). Подписи совпадают с
// columns.json (таб oz-pricing); здесь — только отрисовка ячеек и подсказки.
const ozPricingHeaders = [
  { k: "article", label: "Артикул", render: cellFmts.text, tip: "Базовый артикул (base_article) — единица расчёта автопилота Ozon." },
  { k: "name", label: "Наименование", render: cellFmts.text, tip: "Наименование товара из каталога products." },
  { k: "offers_count", label: "Офферов", num: true, render: cellFmts.int, tip: "Сколько офферов Ozon (размеров) входит в базовый артикул." },
  { k: "nm_id", label: "Товар Ozon (ID)", render: cellFmts.text, tip: "product_id Ozon (nm_id) представителя базового артикула." },
  { k: "price", label: "Цена витрины, руб", num: true, render: cellFmts.money, tip: "Текущая цена витрины Ozon (price). Меняется напрямую через /v1/product/import/prices." },
  { k: "old_price", label: "Цена до скидки, руб", num: true, render: cellFmts.money, tip: "Цена до скидки Ozon (old_price), если задана. Автопилот её поднимает только если новая цена выше." },
  { k: "price_min", label: "Мин. цена размера, руб", num: true, render: cellFmts.money, tip: "Самая дешёвая цена среди офферов базового артикула." },
  { k: "price_max", label: "Макс. цена размера, руб", num: true, render: cellFmts.money, tip: "Самая дорогая цена среди офферов базового артикула (представитель)." },
  { k: "price_spread_pct", label: "Разброс цен размеров, %", num: true, render: cellFmts.pct, tip: "Насколько цены размеров расходятся. Выше порога унификации — строка пропускается, чтобы не поднимать дешёвый размер скачком." },
  { k: "ozon_discount_pct", label: "Скидка Ozon, %", num: true, render: cellFmts.pct, tip: "Скидка Ozon, вычисленная из old_price и price, %." },
  { k: "target_price", label: "Целевая цена, руб", num: true, render: cellFmts.money, tip: "Рекомендуемая цена витрины Ozon. Не опускается ниже пола." },
  { k: "delta_price", label: "Δ цены, руб", num: true, render: cellFmts.moneyCls, tip: "Целевая минус текущая цена, руб. Плюс = поднять, минус = снизить." },
  { k: "delta_pct", label: "Δ цены, %", num: true, render: cellFmts.signedPct, tip: "Изменение цены к текущей, %." },
  { k: "net_cost", label: "Себестоимость", num: true, render: cellFmts.moneyZero, tip: "Себестоимость единицы из каталога." },
  { k: "floor_price", label: "Пол (break-even), руб", num: true, render: cellFmts.money, tip: "Минимальная цена безубыточности Ozon: себестоимость + комиссия + логистика + хранение + услуги." },
  { k: "floor_source", label: "Источник пола", render: cellFmts.text, tip: "detail — своя детализация; cabinet — средняя экономика связки; settings — константы настроек; no_cost — нет себестоимости; no_price — нет цены." },
  { k: "margin_pct", label: "Маржа факт, %", num: true, render: cellFmts.pct, tip: "Рентабельность за окно по детализации Ozon: прибыль ÷ выручка × 100." },
  { k: "margin_pct_at_target", label: "Маржа при цели, %", num: true, render: cellFmts.pct, tip: "Прогноз рентабельности при целевой цене, %." },
  { k: "annual_yield_pct", label: "Доходн./год, %", num: true, render: (v) => {
      if (v == null || v === "") return "—";
      const n = Number(v);
      const cls = n < 0 ? "neg" : (n < 20 ? "warn" : "pos");
      const title = "Оценка годовой доходности капитала: прибыль/шт × оборот×365 / полная себестоимость. Ориентир депозита ~20% годовых.";
      return `<span class="${cls}" title="${title}">${fmt(n)}%</span>`;
    }, tip: "T-95: оценка годовой доходности капитала. Прибыль/шт × оборот в год / полная себестоимость (закупка+комиссия+логистика+хранение+прочие удержания/штрафы). Ниже 20% — слабее банковского депозита." },
  { k: "stock", label: "Остаток", num: true, render: cellFmts.int, tip: "Остаток Ozon на складе по последнему срезу стоков (без «в пути»). Нет данных = SKIP." },
  { k: "in_way", label: "В пути", num: true, render: cellFmts.int, tip: "«В пути» Ozon по последнему срезу стоков (promised_amount). В остаток не входит." },
  { k: "velocity", label: "v, шт/дн", num: true, render: (v) => v == null ? "—" : Number(v).toFixed(1), tip: "Скорость продаж Ozon за окно, шт/дн." },
  { k: "v_proj", label: "v прогноз, шт/дн", num: true, render: (v) => v == null ? "—" : Number(v).toFixed(1), tip: "Прогноз скорости с учётом тренда и сезонности." },
  { k: "trend", label: "Тренд", num: true, render: (v) => v == null ? "—" : (v && v > 1 ? "<span class='pos'>▲ " : v && v < 1 ? "<span class='neg'>▼ " : "<span>") + (v || 0).toFixed(2) + "</span>", tip: "Скорость текущего окна ÷ предыдущего." },
  { k: "doc", label: "DOC, дн", num: true, render: (v) => v == null ? "—" : fmt(v), tip: "Покрытие остатка продажами: остаток ÷ скорость, дней." },
  { k: "stock_value", label: "Остаток, себест.", num: true, render: cellFmts.moneyZero, tip: "Остаток × себестоимость, ₽." },
  { k: "commission_per_one", label: "Комиссия/шт, руб", num: true, render: cellFmts.money, tip: "Комиссия Ozon на единицу по детализации." },
  { k: "services_per_one", label: "Услуги/шт, руб", num: true, render: cellFmts.money, tip: "Услуги Ozon на единицу по детализации." },
  { k: "storage_per_one", label: "Хранение/шт, руб", num: true, render: cellFmts.money, tip: "Хранение Ozon на единицу." },
  { k: "return_rate", label: "Возвраты, %", num: true, render: cellFmts.pct, tip: "Доля возвратов по детализации Ozon, %." },
  { k: "last_sale_days_ago", label: "Дней без продаж", num: true, render: (v) => v == null ? "—" : (Number(v) >= 9999 ? "никогда" : fmt(v)), tip: "Дней с последней продажи Ozon. Сигнал разгрузки." },
  { k: "replenishable", label: "Докупаемый", render: (v) => v ? "да" : "нет", tip: "Флаг каталога «докупаемый»." },
  { k: "action", label: "Решение", render: actionCell, tip: "RAISE/LOWER/HOLD/SKIP — итоговое действие автопилота Ozon." },
  { k: "status", label: "Статус", render: cellFmts.text, tip: "Служебный статус решения." },
  { k: "reason", label: "Причина", render: cellFmts.text, tip: "Текстовое объяснение решения." },
  { k: "influenced_by_main", label: "Влияние главной", render: (v) => v ? "да" : "—", tip: "Если главная связка — Ozon, отметка, что цена поднята под влиянием главной." },
  { k: "main_delta_pct", label: "Влияние главной, %", num: true, render: (v) => v == null || v === "" ? "—" : Number(v).toFixed(1) + "%", tip: "Насколько главная связка подняла цену этого товара, %." },
];

// ----------------------------------------------------- Регистрация «Вида таблицы» по разделам
// «Отправки»: три режима одной вкладки. `mode()` читает тулбар, поэтому
// «Вид таблицы» автоматически показывает набор колонок текущего режима,
// а настройки видимости хранятся отдельно на каждый режим (whShipmentCols_<mode>).
registerColView("wh-shipment", {
  storageKey: "whShipmentCols", pinnable: true,
  mode: () => whShipMode(),
  sets: {
    docs: { headers: whDocBaseHeaders },
    items: { headers: whShipItemHeaders },
    sku: { headers: whShipSkuHeaders },
    article: { headers: whShipArticleHeaders },
  },
});
// «Приходы»: один режим — документы. Связка и папка доступны в панели, но по
// умолчанию скрыты (columns.json: def=false): у Excel- и Диск-приходов их нет.
registerColView("wh-receipt", {
  storageKey: "whReceiptCols", pinnable: true,
  headers: whDocBaseHeaders,
});
registerColView("wh-packing", {
  storageKey: "whPackingCols", pinnable: true,
  headers: packingHeaders,
  dynTitle: "Распределение по связкам",
});
registerColView("wb-detail", {
  storageKey: "wbDetailCols", pinnable: true,
  mode: () => { const rawEl = document.getElementById("wbDetailRaw"); return rawEl && rawEl.checked ? "rows" : "summary"; },
  sets: {
    rows: { headers: wbDetailRowHeaders },
    summary: { headers: wbDetailSummaryHeaders },
  },
});
registerColView("oz-detail", {
  storageKey: "ozDetailCols", pinnable: true,
  mode: () => { const rawEl = document.getElementById("ozDetailRaw"); return rawEl && rawEl.checked ? "rows" : "summary"; },
  sets: {
    rows: { headers: ozDetailRowHeaders },
    summary: { headers: ozDetailSummaryHeaders },
  },
});
registerColView("wb-cards", { storageKey: "wbCardsCols", pinnable: true, headers: cardsHeaders });
registerColView("wb-stock", {
  storageKey: "wbStockCols", pinnable: true,
  mode: () => { const agg = document.getElementById("wbStockAgg"); return agg && agg.checked ? "agg" : "base"; },
  sets: {
    base: { headers: wbStockHeaders },
    agg: { headers: wbStockAggHeaders },
  },
});
registerColView("wb-funnel", {
  storageKey: "wbFunnelCols", pinnable: true,
  mode: () => { const exp = document.getElementById("wbFunnelExpanded"); return exp && exp.checked ? "expanded" : "compact"; },
  sets: {
    compact: { headers: wbFunnelCompact },
    expanded: { headers: wbFunnelHeaders },
  },
});
registerColView("wb-sales", { storageKey: "wbSalesCols", pinnable: true, headers: salesHeaders });
registerColView("wb-prices", {
  storageKey: "wbPricesCols", pinnable: true,
  mode: () => { const agg = document.getElementById("wbPriceAgg"); return agg && agg.checked ? "agg" : "base"; },
  sets: {
    base: { headers: wbPricesHeaders },
    agg: { headers: wbPricesAggHeaders },
  },
});
registerColView("wb-storage", { storageKey: "wbStorageCols", pinnable: true, headers: wbStorageHeaders });
registerColView("oz-cards", { storageKey: "ozCardsCols", pinnable: true, headers: cardsHeaders });
registerColView("oz-stock", {
  storageKey: "ozStockCols", pinnable: true,
  mode: () => { const agg = document.getElementById("ozStockAgg"); return agg && agg.checked ? "agg" : "base"; },
  sets: {
    base: { headers: wbStockHeaders },
    agg: { headers: wbStockAggHeaders },
  },
});
registerColView("oz-prices", {
  storageKey: "ozPricesCols", pinnable: true,
  mode: () => { const agg = document.getElementById("ozPriceAgg"); return agg && agg.checked ? "agg" : "base"; },
  sets: {
    base: { headers: wbPricesHeaders },
    agg: { headers: wbPricesAggHeaders },
  },
});
registerColView("oz-realization", { storageKey: "ozRealCols", pinnable: true, headers: salesHeaders });
registerColView("oz-cashflow", { storageKey: "ozCashflowCols", pinnable: true, headers: ozCashflowHeaders });
registerColView("oz-accrual", { storageKey: "ozAccrualCols", pinnable: true, headers: ozAccrualHeaders });
registerColView("oz-placement", {
  storageKey: "ozPlacementCols", pinnable: true,
  mode: () => { const rawEl = document.getElementById("ozPlacementRaw"); return rawEl && rawEl.checked ? "rows" : "summary"; },
  sets: {
    rows: { headers: ozPlacementRowHeaders },
    summary: { headers: ozPlacementSummaryHeaders },
  },
});
registerColView("products", {
  storageKey: "productsCols", pinnable: true,
  mode: () => { const s = document.getElementById("productsSizes"); return s && s.checked ? "sizes" : "agg"; },
  sets: {
    agg: { headers: productsBaseHeaders },
    sizes: { headers: productsSizeHeaders },
  },
});
registerColView("dash-profit", { storageKey: "dashProfitCols", pinnable: true, reloadTab: "dashboard", headers: dashHeaders.tops });
registerColView("dash-loss", { storageKey: "dashLossCols", pinnable: true, reloadTab: "dashboard", headers: dashHeaders.tops });
registerColView("dash-price", { storageKey: "dashPriceCols", pinnable: true, reloadTab: "dashboard", headers: dashHeaders.price });
registerColView("dash-prefix", { storageKey: "dashPrefixCols", pinnable: true, reloadTab: "dashboard", headers: dashHeaders.prefix });
registerColView("margin-funnel", {
  storageKey: "marginFunnelCols", pinnable: true,
  headers: funnelHeaders,
});
registerColView("margin-detail", {
  storageKey: "marginDetailCols", pinnable: true,
  headers: marginHeaders,
});
registerColView("margin-ozon-detail", {
  storageKey: "marginOzonDetailCols", pinnable: true,
  mode: () => (ozBySize("margin-ozon-detail") ? "size" : "base"),
  sets: {
    base: { headers: ozonMarginHeaders },
    size: { headers: ozonMarginHeaders },
  },
});
registerColView("replenish", {
  storageKey: "replenishCols", pinnable: true,
  mode: replenishView,
  sets: {
    article: { headers: replenishHeaders },
    sizes: { headers: replenishSizeHeaders },
  },
});
registerColView("pricing", {
  storageKey: "pricingCols", pinnable: true,
  mode: () => (pricingMpCurrent() === "oz" ? "oz" : "default"),
  sets: {
    default: { headers: pricingHeaders },
    oz: { headers: ozPricingHeaders },
  },
});

// Текущий маркетплейс вкладки «Автопилот цен»: "wb" (по умолчанию) или "oz".
// Значение выставляет loadCabinets() по маркетплейсу активной связки; кнопки
// WB/Ozon могут переопределить его вручную.
function pricingMpCurrent() {
  return localStorage.getItem("pricing-mp") === "oz" ? "oz" : "wb";
}
function setPricingMp(mp) {
  localStorage.setItem("pricing-mp", mp === "oz" ? "oz" : "wb");
}
// Активный набор колонок панели «Автопилот цен» по маркетплейсу.
function pricingActiveHeaders() {
  return pricingMpCurrent() === "oz" ? ozPricingHeaders : pricingHeaders;
}

function syncPricingMpUi() {
  const oz = pricingMpCurrent() === "oz";
  const wbBtn = $("#pricingMpWb"), ozBtn = $("#pricingMpOz");
  if (wbBtn) wbBtn.classList.toggle("active", !oz);
  if (ozBtn) ozBtn.classList.toggle("active", oz);
  // Т-48: блок «Мин. цена автоакций» показывается только в WB-режиме.
  // В Ozon смысл другой (нет автоакций как у WB) — скрываем.
  const minpromo = $("#pricingMinpromoMenu");
  if (minpromo) minpromo.style.display = oz ? "none" : "";
  const applyBtn = $("#pricingApply");
  if (applyBtn) applyBtn.textContent = oz ? "Применить в Ozon" : "Применить в WB";
  const modeMenu = $("#pricingModeMenu");
  if (modeMenu) modeMenu.classList.toggle("hidden", oz);
  const promo = $("#pricingPromoRefresh");
  if (promo) promo.classList.toggle("hidden", oz);
  const limits = $("#pricingLimitsMenu");
  if (limits) limits.style.display = oz ? "none" : "";
  const priceBtn = $("#pricingPriceRefresh");
  if (priceBtn) priceBtn.textContent = oz ? "Обновить цены Ozon" : "Обновить цены WB";
  const minBtn = $("#pricingMinPrices");
  if (minBtn) minBtn.title = oz
    ? "Минимальные (безубыточные) цены Ozon.\nБерёт видимые строки, где витрина ниже пола безубытка, и поднимает витринную цену до пола.\nПол (break-even) = (логистика/шт + хранение/шт + услуги/шт + себестоимость) ÷ (1 − комиссия% − мин.маржа%/100), при знаменателе > 0,05.\nПишется решение MIN; в кулдауне автопилота не участвует."
    : "Минимальные (безубыточные) цены WB.\nБерёт видимые строки, где витрина ниже пола (витрина < пол), и ставит базовую цену = пол, скидку 0%.\nПол (break-even) = (логистика/шт + хранение/шт + услуги/шт + себестоимость) ÷ (1 − комиссия% − мин.маржа%/100), при знаменателе > 0,05.\nИтог = max(пол; минимум WB), округление вверх до целого рубля.\nПишется решение MIN; в кулдауне автопилота не участвует.";
}

// Числовой фильтр колонок таблиц: диапазон «10..50», оператор «>100», «<5»,
// «>=3», «=200» или точное число. Используется общим фильтром pagedTable.
function numMatch(v, raw) {
  if (v == null || v === "") return false;
  const n = Number(v);
  if (!isFinite(n)) return true;
  const s = String(raw).trim().replace(/\s+/g, "").replace(/,/g, ".");
  if (s === "") return true;
  const parts = s.split("..");
  if (parts.length === 2) {
    if (parts[0] !== "" && n < Number(parts[0])) return false;
    if (parts[1] !== "" && n > Number(parts[1])) return false;
    return true;
  }
  const m = s.match(/^(<=|>=|<|>|=)?([-+]?\d+(?:\.\d+)?)$/);
  if (!m) return true;
  const num = Number(m[2]);
  switch (m[1] || "=") {
    case "<": return n < num;
    case "<=": return n <= num;
    case ">": return n > num;
    case ">=": return n >= num;
    default: return Number(n) === num;
  }
}

// ── Синхронизация автопилота цен: настройки на каждый кабинет (на сервере) ──
// Галка «Синхронизация автопилота цен» в панели кабинетов. Включена — настройки
// читаются/пишутся по активной связке (GET/PUT /api/cabinet/pricing-settings) и
// копируются во все связки кнопкой; выключена — как раньше, localStorage.
function cabSyncPricingOn() {
  return localStorage.getItem("cab-sync-pricing") === "1";
}

let _pricingSettingsByCab = {};
let _pricingSaveTimer = null;

function _cabId() {
  return (cabState && cabState.current) ? cabState.current.id : null;
}

function _localPricingSettings() {
  try { return JSON.parse(localStorage.getItem("pricing_settings") || "{}"); }
  catch (e) { return {}; }
}

async function loadPricingSettingsFor(cabId) {
  if (cabId == null) return {};
  try {
    const data = await api("/cabinet/pricing-settings");
    const s = (data && data.settings) || {};
    _pricingSettingsByCab[cabId] = s;
    return s;
  } catch (err) {
    _pricingSettingsByCab[cabId] = {};
    return {};
  }
}

async function ensurePricingSettings() {
  if (!cabSyncPricingOn()) return;
  const id = _cabId();
  if (id == null || _pricingSettingsByCab[id] !== undefined) return;
  await loadPricingSettingsFor(id);
}

function updateCabPricingControls() {
  const btn = $("#cabCopyPricing");
  if (btn) btn.classList.toggle("hidden", !(cabSyncPricingOn() && _cabId() != null));
}

async function setCabSyncPricingOn(on) {
  localStorage.setItem("cab-sync-pricing", on ? "1" : "0");
  updateCabPricingControls();
  if (!on) {
    if (currentTab === "pricing") loadTab("pricing");
    return;
  }
  const id = _cabId();
  if (id == null) return;
  const server = await loadPricingSettingsFor(id);
  const local = _localPricingSettings();
  if ((!server || !Object.keys(server).length) && local && Object.keys(local).length) {
    // Первое включение: сервер пуст — забираем текущие локальные настройки.
    _pricingSettingsByCab[id] = local;
    try { await apiPost("/cabinet/pricing-settings", { settings: local }); } catch (e) { /* ignore */ }
  }
  if (currentTab === "pricing") loadTab("pricing");
}

async function copyPricingSettingsAll() {
  const btn = $("#cabCopyPricing");
  if (_cabId() == null) return;
  let settings = null;
  try { settings = collectPricingSettings(); } catch (e) { /* ignore */ }
  if (btn) btn.disabled = true;
  try {
    // Сначала фиксируем текущие настройки источника (обгоняем debounce),
    // затем копируем их во все связки.
    if (settings) await apiPost("/cabinet/pricing-settings", { settings });
    const data = await apiPost("/cabinet/pricing-settings/copy", {});
    setStatus("Настройки автопилота скопированы в связки: " + ((data && data.copied) || 0));
  } catch (err) {
    setStatus("Не удалось скопировать настройки: " + err.message, { error: true });
  } finally {
    if (btn) btn.disabled = false;
  }
}

function loadPricingSettings() {
  if (cabSyncPricingOn()) {
    const id = _cabId();
    return (id != null && _pricingSettingsByCab[id]) || {};
  }
  return _localPricingSettings();
}

function savePricingSettings(s) {
  // localStorage держим зеркалом всегда: при выключении синхронизации
  // последние настройки остаются на месте.
  localStorage.setItem("pricing_settings", JSON.stringify(s));
  if (!cabSyncPricingOn()) return;
  const id = _cabId();
  if (id == null) return;
  _pricingSettingsByCab[id] = s;
  if (_pricingSaveTimer) clearTimeout(_pricingSaveTimer);
  _pricingSaveTimer = setTimeout(() => {
    apiPost("/cabinet/pricing-settings", { settings: s }).catch(() => {});
  }, 500);
}

let _pricingModeInited = false;

function initPricingModeMenu(saved) {
  const btn = $("#btnpricingMode");
  const menu = $("#pricingModeMenu");
  const panel = $("#pricingModePanel");
  if (!btn || !menu || !panel) return;
  if (pricingModeCurrent === null) {
    pricingModeCurrent = (saved && (saved.mode === "old" || saved.mode === "new"))
      ? saved.mode
      : (pricingDefaults && pricingDefaults.mode === "old" ? "old" : "new");
  }
  const labels = { old: "Старая (не рекомендуется)", new: "Новая (рекомендуется)" };
  const refresh = () => {
    btn.textContent = "Версия \u25BE";
    btn.title = "Версия расчёта: " + (labels[pricingModeCurrent] || "Новая (рекомендуется)");
  };
  if (!_pricingModeInited) {
    _pricingModeInited = true;
    panel.innerHTML = "";
    for (const v of ["new", "old"]) {
      const row = document.createElement("div");
      row.className = "colview-row";
      const lbl = document.createElement("label");
      lbl.className = "chk";
      const rb = document.createElement("input");
      rb.type = "radio";
      rb.name = "pricingMode";
      rb.value = v;
      rb.checked = v === pricingModeCurrent;
      lbl.appendChild(rb);
      lbl.appendChild(document.createTextNode(
        v === "new"
          ? " Новая (рекомендуется) — правила R1-R10"
          : " Старая (не рекомендуется) — эвристика из finance"));
      row.appendChild(lbl);
      rb.addEventListener("change", () => {
        pricingModeCurrent = v;
        refresh();
        panel.classList.add("hidden");
        if (currentTab === "pricing") renderPricing(false);
      });
      panel.appendChild(row);
    }
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      panel.classList.toggle("hidden");
    });
    menu.addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", () => panel.classList.add("hidden"));
  }
  refresh();
}

// «Пожелание» свёрнуто в меню-селектор, как «PDF ▾»: кнопка показывает, задан
// ли ручной объём (и его величину), а поля «штук» и «шаг» живут в панели.
function syncReplenishWishBtn() {
  const btn = $("#btnReplenishWish");
  if (!btn) return;
  const n = replenishWishValue();
  const step = ($("#replenishWishStep") || {}).value || "2";
  const lim = replenishPlanLimit();
  const rehab = replenishRehabUnits();
  const notes = [];
  if (n > 0) notes.push("Пожелание: " + fmt(n) + " шт · шаг " + step);
  if (lim > 0) notes.push("Лимит/размер: " + fmt(lim));
  if (rehab > 0) notes.push("Реабилитация: " + fmt(rehab));
  btn.textContent = (notes.length ? notes.join(" · ") : "Пожелание") + " \u25BE";
  btn.classList.toggle("active", n > 0 || lim > 0 || rehab > 0);
}

function initReplenishWishMenu() {
  const btn = $("#btnReplenishWish");
  const menu = $("#replenishWishMenu");
  const panel = $("#replenishWishPanel");
  if (!btn || !menu || !panel) return;
  menu.addEventListener("click", (e) => e.stopPropagation());
  const stepSel = $("#replenishWishStep");
  if (stepSel) initMenuSelect(stepSel);
  const onWishChange = () => syncReplenishWishBtn();
  const wsh = $("#replenishWish");
  if (wsh) wsh.addEventListener("change", onWishChange);
  if (stepSel) stepSel.addEventListener("change", onWishChange);
  const lim = $("#replenishMaxPerSize");
  if (lim) lim.addEventListener("change", onWishChange);
  const rehab = $("#replenishRehabUnits");
  if (rehab) rehab.addEventListener("change", onWishChange);
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const wasHidden = panel.classList.contains("hidden");
    document.querySelectorAll(".view-menu-panel").forEach((p) => {
      if (p !== panel) p.classList.add("hidden");
    });
    document.querySelectorAll(".view-menu.open").forEach((m) => {
      if (m !== menu) m.classList.remove("open");
    });
    if (wasHidden) {
      syncReplenishWishBtn();
      panel.classList.remove("hidden");
      menu.classList.add("open");
    } else {
      panel.classList.add("hidden");
      menu.classList.remove("open");
    }
  });
  document.addEventListener("click", () => {
    panel.classList.add("hidden");
    menu.classList.remove("open");
  });
  syncReplenishWishBtn();
}

function collectPricingSettings() {
  const s = loadPricingSettings();
  _collectPricingInputs(s, $("#pricingSettings"));
  // T-48: селектор «Мин. цена автоакций» живёт отдельно от панелей настроек
  // автопилота (это другая граница и другой сценарий), но хранится в том же
  // объекте настроек связки — копируется вместе с остальными.
  _collectPricingInputs(s, $("#pricingMinpromoPanel"));
  if (pricingModeCurrent === "old" || pricingModeCurrent === "new") s.mode = pricingModeCurrent;
  savePricingSettings(s);
  return s;
}

function _collectPricingInputs(s, root) {
  if (!root) return;
  root.querySelectorAll("input[data-key]").forEach((i) => {
    const key = i.dataset.key;
    // Radio: в настройки попадает только выбранный (остальные — мусор).
    if (i.type === "radio") { if (i.checked) s[key] = i.value; return; }
    if (i.type === "checkbox") { s[key] = i.checked; return; }
    const v = parseFloat(i.value);
    if (!isNaN(v)) s[key] = v;
  });
  // Select (срок блокировки, шаг округления): значение строка, но
  // merge_settings приводит числовые по умолчанию к float сам.
  root.querySelectorAll("select[data-key]").forEach((i) => {
    s[i.dataset.key] = i.value;
  });
}

// ── T-48: минимальная цена автоакций WB ─────────────────────────────────────
// Граница, ниже которой маркетплейс не должен опускать цену в автоакциях.
// WB не даёт API — только Excel-шаблон в ЛК («Цены и скидки» → «Обновить через
// Excel» → «Минимальные цены и блокировки для автоакций»), срок действия
// загруженного значения — 30 дней.
const MINPROMO_MODES = [
  { v: "floor_reserve", t: "Пол безубыточности + запас N%" },
  { v: "floor", t: "Пол безубыточности как есть" },
  { v: "current_minus", t: "От текущей цены −N%" },
  { v: "formula", t: "Своя формула (налог, реклама, маржа)" },
];

function _minpromoTip(hint) {
  const tip = document.createElement("span");
  tip.className = "tip"; tip.tabIndex = 0; tip.setAttribute("role", "tooltip");
  tip.appendChild(document.createTextNode("?"));
  const t = document.createElement("span");
  t.className = "tip-text"; t.textContent = hint;
  tip.appendChild(t);
  return tip;
}

function _minpromoRow(labelText, hint, input) {
  const lbl = document.createElement("label");
  lbl.className = "p-st";
  const head = document.createElement("span");
  head.className = "p-st-head";
  head.appendChild(document.createTextNode(labelText));
  if (hint) head.appendChild(_minpromoTip(hint));
  lbl.appendChild(head);
  lbl.appendChild(input);
  return lbl;
}

function _minpromoNum(key, labelText, hint, cur, step) {
  const input = document.createElement("input");
  input.type = "number"; input.dataset.key = key;
  input.step = String(step); input.value = cur;
  return _minpromoRow(labelText, hint, input);
}

function _minpromoSelect(key, labelText, hint, cur, options) {
  const input = document.createElement("select");
  input.dataset.key = key;
  for (const o of options) {
    const op = document.createElement("option");
    op.value = String(o.v); op.textContent = o.t;
    if (String(o.v) === String(cur)) op.selected = true;
    input.appendChild(op);
  }
  return _minpromoRow(labelText, hint, input);
}

function minpromoStatusText(st) {
  if (!st || !st.last_export_at) {
    return "В WB ещё не выгружалось. Значение действует 30 дней с даты загрузки файла.";
  }
  const head = "Последняя выгрузка: " + st.last_export_at.slice(0, 10) +
    " (" + st.days_ago + " дн. назад). ";
  if (st.expired) return head + "Срок 30 дней истёк — нужна новая выгрузка.";
  return head + "Осталось " + (st.validity_days - st.days_ago) + " дн.";
}

function buildPricingMinpromoPanel() {
  const panel = $("#pricingMinpromoPanel");
  if (!panel) return;
  const s = loadPricingSettings();
  const g = (k, d) => (s[k] !== undefined ? s[k] : d);
  panel.innerHTML = "";

  const st = document.createElement("div");
  st.className = "minpromo-status"; st.id = "minpromoStatus";
  st.textContent = "…";
  panel.appendChild(st);

  const mode = String(g("minpromo_mode", "floor_reserve"));
  const modes = document.createElement("div");
  modes.className = "minpromo-modes";
  for (const m of MINPROMO_MODES) {
    const lbl = document.createElement("label");
    lbl.className = "chk";
    const rb = document.createElement("input");
    rb.type = "radio"; rb.name = "minpromoMode"; rb.value = m.v;
    rb.dataset.key = "minpromo_mode";
    rb.checked = (m.v === mode);
    lbl.appendChild(rb);
    lbl.appendChild(document.createTextNode(" " + m.t));
    modes.appendChild(lbl);
  }
  panel.appendChild(modes);

  panel.appendChild(_minpromoNum("minpromo_reserve_pct", "Запас над полом, %",
    "Насколько поднять минимальную цену автоакций над полом безубыточности. Режим «Пол + запас» (по умолчанию).",
    g("minpromo_reserve_pct", 5), "0.1"));
  panel.appendChild(_minpromoNum("minpromo_drop_pct", "Скидка от текущей цены, %",
    "Минимальная цена = текущая витринная цена минус эта доля процентов. Режим «От текущей цены −N%».",
    g("minpromo_drop_pct", 15), "0.1"));
  panel.appendChild(_minpromoNum("minpromo_buyout", "Коэффициент выкупа, ×",
    "Во сколько раз поделить логистику в формуле: 1 — логистика уже учитывает возврат, 2 — половина товара возвращается. Режим «Своя формула».",
    g("minpromo_buyout", 1), "0.1"));
  panel.appendChild(_minpromoNum("minpromo_tax_pct", "Налог на прибыль, %",
    "Режим «Своя формула». Вычитается из знаменателя вместе с комиссией, как в поле безубыточности.",
    g("minpromo_tax_pct", 0), "0.1"));
  panel.appendChild(_minpromoNum("minpromo_ads_pct", "Доля рекламы в выручке, %",
    "Режим «Своя формула». Рекламные расходы, которые маржа должна покрывать.",
    g("minpromo_ads_pct", 0), "0.1"));
  panel.appendChild(_minpromoNum("minpromo_margin_pct", "Целевая маржа, %",
    "Режим «Своя формула». Запас над точкой безубыточности в этой формуле.",
    g("minpromo_margin_pct", 0), "0.1"));
  panel.appendChild(_minpromoSelect("minpromo_round", "Округление вверх до, ₽",
    "WB принимает только целые цены. 1 — до рубля, 50 — до круглых 50/100/150…",
    g("minpromo_round", 1),
    [{ v: 1, t: "1 ₽" }, { v: 10, t: "10 ₽" }, { v: 50, t: "50 ₽" }, { v: 100, t: "100 ₽" }]));
  panel.appendChild(_minpromoNum("minpromo_min_pct", "Граница снизу, % от текущей цены",
    "Минимальная цена автоакций не опустится ниже этого % от текущей витринной цены. Защита от слишком низкого пола.",
    g("minpromo_min_pct", 20), "0.1"));
  panel.appendChild(_minpromoNum("minpromo_max_pct", "Граница сверху, % от текущей цены",
    "Минимальная цена автоакций не поднимется выше этого % от текущей витринной цены. Защита от ситуации, когда скидка невозможна.",
    g("minpromo_max_pct", 80), "0.1"));

  const bl = document.createElement("label");
  bl.className = "chk minpromo-block";
  const cb = document.createElement("input");
  cb.type = "checkbox"; cb.dataset.key = "minpromo_block";
  cb.checked = !!g("minpromo_block", false);
  bl.appendChild(cb);
  bl.appendChild(document.createTextNode(" Блокировать снижение скидки автоакцией (колонка «Новая блокировка…»)"));
  panel.appendChild(bl);
  panel.appendChild(_minpromoSelect("minpromo_block_days", "Срок блокировки",
    "Как долго WB не должна опускать скидку: 7 дней, 30 дней или бессрочно. Галка выше должна быть включена.",
    g("minpromo_block_days", 30),
    [{ v: 7, t: "7 дней" }, { v: 30, t: "30 дней" }, { v: 0, t: "бессрочно" }]));

  const act = document.createElement("button");
  act.type = "button"; act.className = "menu-item"; act.id = "minpromoDownload";
  act.textContent = "Скачать шаблон WB (.xlsx)";
  act.title = "Файл «Минимальные цены и блокировки для автоакций» для ручной загрузки:\n«Цены и скидки» → «Обновить через Excel» → «Минимальные цены и блокировки для автоакций».";
  panel.appendChild(act);
  const apiBtn = document.createElement("button");
  apiBtn.type = "button"; apiBtn.className = "menu-item"; apiBtn.disabled = true;
  apiBtn.id = "minpromoApplyApi";
  apiBtn.textContent = "Отправить в WB API (метода нет)";
  apiBtn.title = "Wildberries не публикует метод API для минимальной цены автоакций — проверено 2026-10-17 по справочнику (283 метода) и release-notes.\nКогда метод появится, кнопка включится.";
  panel.appendChild(apiBtn);

  act.addEventListener("click", (e) => { e.stopPropagation(); exportMinpromoTemplate(); });
  apiBtn.addEventListener("click", (e) => e.stopPropagation());

  refreshMinpromoStatus();
}

async function refreshMinpromoStatus() {
  const el = $("#minpromoStatus");
  if (!el) return;
  try {
    el.textContent = minpromoStatusText(await api("/pricing/minpromo-status"));
  } catch (e) {
    el.textContent = "Статус выгрузки недоступен: " + e.message;
  }
}

async function exportMinpromoTemplate() {
  const msg = statusEl();
  await buildPricingSettings();
  const s = pricingWithDates(collectPricingSettings());
  const rows = pricingWbRows(_pricingRows).filter((r) => r.minpromo_price != null && Number(r.minpromo_price) > 0 && Number(r.nm_id) > 0);
  if (!rows.length) { msg.textContent = "Нет товаров с рассчитанной минимальной ценой автоакций"; return; }
  const list = rows.slice(0, 5).map((r) => r.article).join(", ") + (rows.length > 5 ? "…" : "");
  const ok = confirm("Скачать шаблон автоакций WB для " + rows.length + " видимых товаров?\n(" + list + ")\n\n" +
    "Файл нужно вручную загрузить: «Цены и скидки» → «Обновить через Excel» → «Минимальные цены и блокировки для автоакций».\n" +
    "Минимальная цена действует 30 дней с даты загрузки.");
  if (!ok) return;
  const btn = $("#btnpricingMinpromo");
  const prev = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Формирую…"; }
  msg.textContent = "Формирую шаблон автоакций WB…";
  try {
    // ui_rows — чтобы файл совпадал с видимой таблицей (как в apply-min).
    const resp = await fetch("/api/pricing/minpromo-export", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({}, s, { ui_rows: rows })),
    });
    if (!resp.ok) {
      const e = await resp.json().catch(() => null);
      throw new Error((e && e.detail) || resp.status + " " + resp.statusText);
    }
    downloadResponse(resp, "minpromo_" + (s.date_from || "") + "_" + (s.date_to || "") + ".xlsx");
    msg.textContent = "Шаблон автоакций WB скачан: строк " + (resp.headers.get("X-Count") || "?") +
      (resp.headers.get("X-Truncated") === "1" ? " (лимит WB — остальные в отдельном файле)" : "");
    refreshMinpromoStatus();
  } catch (e) {
    msg.textContent = "Ошибка шаблона автоакций WB: " + e.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prev; }
  }
}

let _pricingMinpromoInited = false;

function initPricingMinpromoMenu() {
  const btn = $("#btnpricingMinpromo");
  const caret = $("#btnpricingMinpromoCaret");
  const menu = $("#pricingMinpromoMenu");
  const panel = $("#pricingMinpromoPanel");
  if (!btn || !caret || !menu || !panel) return;
  if (_pricingMinpromoInited) return;
  _pricingMinpromoInited = true;
  btn.addEventListener("click", () => exportMinpromoTemplate());
  caret.addEventListener("click", (e) => {
    e.stopPropagation();
    // Панель пересобирается на каждый раскрытие — подтягивает свежие
    // настройки (после смены связки) и статус последней выгрузки.
    buildPricingMinpromoPanel();
    panel.classList.toggle("hidden");
  });
  menu.addEventListener("click", (e) => e.stopPropagation());
  document.addEventListener("click", () => panel.classList.add("hidden"));
  panel.addEventListener("change", () => collectPricingSettings());
}

// T-76: пороги участия в акциях WB — импорт Excel из ЛК и сводка.
let _pricingLimitsInited = false;
let _pricingLimitsFiles = [];

function _limitsFilesOf(list) {
  return Array.from(list || []).filter((f) => /\.(xlsx|xlsm)$/i.test(f.name || ""));
}

function _limitsFilesLabel() {
  if (!_pricingLimitsFiles.length) return "Файл не выбран";
  if (_pricingLimitsFiles.length === 1) return _pricingLimitsFiles[0].name;
  return "Файлов: " + _pricingLimitsFiles.length + ": "
    + _pricingLimitsFiles.map((f) => f.name).join(", ");
}

function _setLimitsFiles(list) {
  _pricingLimitsFiles = _limitsFilesOf(list);
  const nameEl = $("#pricingLimitsFileName");
  if (nameEl) nameEl.textContent = _limitsFilesLabel();
  const act = $("#pricingLimitsImport");
  if (act) {
    act.textContent = _pricingLimitsFiles.length > 1
      ? "Загрузить пороги (" + _pricingLimitsFiles.length + ")"
      : "Загрузить пороги";
  }
}

function _limitsSetMsg(text, isError) {
  const box = $("#pricingLimitsStatus");
  if (!box) return;
  box.textContent = text || "";
  box.style.color = isError ? "#b00020" : "";
}

function _limitsPromoLabel(p) {
  const name = (p && (p.promo_name || p.name)) || "";
  const pid = p && (p.promo_id != null ? p.promo_id : p.id);
  if (!pid) return "Без привязки (по имени файла)";
  return (name || "Акция " + pid) + " (id " + pid + ")";
}

async function refreshPricingLimitsSummary() {
  const box = $("#pricingLimitsSummary");
  if (!box) return;
  let data;
  try {
    data = await api("/promo/limits");
  } catch (e) {
    box.textContent = "Не удалось получить пороги: " + apiErrorMessage(e);
    return;
  }
  box.innerHTML = "";
  const head = document.createElement("div");
  head.className = "hint";
  head.textContent = "Загружено акций: " + (data.promotions || []).length
    + " · товаров: " + (data.total_products || 0)
    + " (в акции сейчас: " + (data.total_in_action || 0) + ")"
    + " · строк: " + (data.total_rows || 0);
  box.appendChild(head);
  if (!(data.promotions || []).length) {
    const empty = document.createElement("div");
    empty.className = "hint";
    empty.textContent = "Порогов пока нет. Загрузите Excel из ЛК.";
    box.appendChild(empty);
    return;
  }
  for (const p of data.promotions) {
    const row = document.createElement("div");
    row.className = "colview-row";
    const txt = document.createElement("span");
    const lo = p.min_plan_price, hi = p.max_plan_price;
    const range = (lo && hi)
      ? (lo === hi ? fmt(lo) : fmt(lo) + "–" + fmt(hi)) + " ₽"
      : "—";
    const when = p.age_days == null ? "дата неизвестна"
      : (p.age_days === 0 ? "сегодня" : p.age_days + " дн. назад");
    const part = p.in_action_products ? ", в акции: " + p.in_action_products : "";
    txt.textContent = _limitsPromoLabel(p) + ": " + p.products + " тов." + part
      + ", пороги " + range + ", " + when
      + (p.file_name ? " (" + p.file_name + ")" : "");
    txt.title = txt.textContent;
    row.appendChild(txt);
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn";
    del.textContent = "Удалить";
    del.addEventListener("click", async () => {
      del.disabled = true;
      try {
        await fetch("/api/promo/limits/" + encodeURIComponent(p.promo_id),
                    { method: "DELETE" });
        await refreshPricingLimitsSummary();
        if (currentTab === "pricing") renderPricing(false);
      } catch (e) {
        _limitsSetMsg("Ошибка удаления: " + apiErrorMessage(e), true);
      } finally {
        del.disabled = false;
      }
    });
    row.appendChild(del);
    box.appendChild(row);
  }
}

async function importPricingLimits(btn) {
  if (!_pricingLimitsFiles.length) {
    _limitsSetMsg("Сначала выберите Excel-файл из ЛК", true);
    return;
  }
  const sel = $("#pricingLimitsPromo");
  const pid = Number((sel && sel.value) || 0);
  const files = _pricingLimitsFiles.slice();
  // Пачкой акции определяются по именам файлов: один выбранный promo_id на всех
  // означал бы, что каждый следующий файл затирает пороги предыдущего.
  const batch = files.length > 1;
  if (btn) btn.disabled = true;
  _limitsSetMsg(batch
    ? "Разбираю " + files.length + " файлов (акции — по именам)…"
    : "Разбираю Excel и сохраняю пороги…");
  let imported = 0, skipped = 0;
  const errors = [];
  const perPromo = {};
  const single = { promo_id: 0, in_action: 0, columns: null };
  try {
    for (let i = 0; i < files.length; i++) {
      if (btn) {
        btn.textContent = files.length > 1
          ? "Загружаю " + (i + 1) + "/" + files.length + "…" : "Загружаю…";
      }
      if (files.length > 1) {
        _limitsSetMsg("Файл " + (i + 1) + " из " + files.length + ": " + files[i].name);
      }
      const fd = new FormData();
      fd.append("file", files[i]);
      let resp, j;
      try {
        resp = await fetch("/api/promo/limits/import?promo_id="
                           + encodeURIComponent(batch ? 0 : pid),
                           { method: "POST", body: fd });
      } catch (e) {
        errors.push(files[i].name + ": " + apiErrorMessage(apiErr(e)));
        continue;
      }
      j = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        errors.push(files[i].name + ": " + (j.detail || resp.status + " " + resp.statusText));
        continue;
      }
      imported += Number(j.imported || 0);
      skipped += Number(j.skipped || 0);
      const k = String(j.promo_id || 0);
      const rec = perPromo[k] || (perPromo[k] = { rows: 0, inAction: 0, files: 0 });
      rec.rows += Number(j.imported || 0);
      rec.inAction += Number(j.in_action || 0);
      rec.files += 1;
      single.promo_id = j.promo_id || 0;
      single.in_action = j.in_action || 0;
      single.columns = j.columns || null;
    }
    const parts = [];
    if (imported) {
      if (batch) {
        parts.push("Импортировано строк: " + imported);
        const keys = Object.keys(perPromo);
        if (keys.length) {
          parts.push("по акциям: " + keys.map((k) => (k === "0" ? "без акции" : k)
            + " — " + perPromo[k].rows
            + " (в акции " + perPromo[k].inAction + ")").join(", "));
        }
      } else {
        const cols = single.columns ? Object.keys(single.columns).join(", ") : "";
        parts.push("Импортировано строк: " + imported
          + " (акция: " + _limitsPromoLabel({ promo_id: single.promo_id }) + ")"
          + (single.in_action ? "; участвует в акции: " + single.in_action : "")
          + (cols ? "; колонки: " + cols : ""));
      }
    }
    const repeated = Object.keys(perPromo)
      .filter((k) => k !== "0" && perPromo[k].files > 1);
    if (repeated.length) {
      parts.push("повторно загружены акции " + repeated.join(", ")
        + " — остались пороги последнего файла");
    }
    if (skipped) parts.push("пропущено: " + skipped);
    if (parts.length) _limitsSetMsg(parts.join("; "));
    if (errors.length) {
      _limitsSetMsg((parts.length ? parts.join("; ") + ". " : "")
        + "Ошибки: " + errors.join("; "), true);
    } else if (!imported) {
      _limitsSetMsg("Ни один файл не импортирован", true);
    }
    await refreshPricingLimitsSummary();
    if (currentTab === "pricing") renderPricing(false);
  } catch (e) {
    _limitsSetMsg("Ошибка импорта: " + apiErrorMessage(e), true);
  } finally {
    if (btn) btn.disabled = false;
    const inpEl = $("#pricingLimitsInput");
    if (inpEl) inpEl.value = "";
    _setLimitsFiles([]);
  }
}

async function buildPricingLimitsPanel() {
  const panel = $("#pricingLimitsPanel");
  if (!panel) return;
  panel.innerHTML = "";

  const hint = document.createElement("div");
  hint.className = "margin-arts-hint";
  hint.textContent = "WB не отдаёт пороги автоакций по API. В ЛК: «Цены и скидки» → "
    + "акция → «Обновить через Excel» — и загрузите файлы сюда (можно несколько "
    + "сразу, акция определяется по имени файла). "
    + "Акция держит товар, пока витрина ≤ «плановой цены» («до N ₽»).";
  panel.appendChild(hint);

  const promoWrap = document.createElement("label");
  promoWrap.className = "p-st";
  const promoHead = document.createElement("span");
  promoHead.className = "p-st-head";
  promoHead.textContent = "Акция";
  promoWrap.appendChild(promoHead);
  const sel = document.createElement("select");
  sel.id = "pricingLimitsPromo";
  const opt0 = document.createElement("option");
  opt0.value = "0";
  opt0.textContent = "Без привязки (определить по имени файла)";
  sel.appendChild(opt0);
  promoWrap.appendChild(sel);
  panel.appendChild(promoWrap);
  api("/promo/list").then((j) => {
    for (const p of (j.promotions || [])) {
      const opt = document.createElement("option");
      opt.value = String(p.id);
      opt.textContent = _limitsPromoLabel(p);
      sel.appendChild(opt);
    }
  }).catch(() => {});

  const dz = document.createElement("div");
  dz.className = "pdf-drop";
  dz.textContent = "Excel из ЛК: перетащите файлы сюда или нажмите";
  dz.title = "Файлы .xlsx с колонками «Артикул WB» и «Плановая цена»; "
    + "можно выбрать несколько — акция определится по имени каждого файла "
    + "(если подписи другие — загрузка покажет найденные колонки)";
  const inp = document.createElement("input");
  inp.type = "file";
  inp.id = "pricingLimitsInput";
  inp.accept = ".xlsx,.xlsm";
  inp.multiple = true;
  inp.className = "hidden";
  dz.addEventListener("click", () => inp.click());
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("over");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("over"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("over");
    _setLimitsFiles(e.dataTransfer && e.dataTransfer.files);
  });
  inp.addEventListener("change", () => _setLimitsFiles(inp.files));
  panel.appendChild(dz);
  panel.appendChild(inp);

  const fileName = document.createElement("div");
  fileName.className = "hint";
  fileName.id = "pricingLimitsFileName";
  fileName.textContent = _limitsFilesLabel();
  panel.appendChild(fileName);

  const act = document.createElement("button");
  act.type = "button";
  act.className = "menu-item";
  act.id = "pricingLimitsImport";
  act.textContent = "Загрузить пороги";
  act.addEventListener("click", () => importPricingLimits(act));
  panel.appendChild(act);

  const msg = document.createElement("div");
  msg.className = "hint";
  msg.id = "pricingLimitsStatus";
  panel.appendChild(msg);

  const sum = document.createElement("div");
  sum.id = "pricingLimitsSummary";
  panel.appendChild(sum);

  const clear = document.createElement("button");
  clear.type = "button";
  clear.className = "menu-item";
  clear.textContent = "Очистить все пороги";
  clear.addEventListener("click", async () => {
    if (!window.confirm("Удалить все загруженные пороги акций?")) return;
    try {
      await fetch("/api/promo/limits", { method: "DELETE" });
      await refreshPricingLimitsSummary();
      _limitsSetMsg("Все пороги удалены");
      if (currentTab === "pricing") renderPricing(false);
    } catch (e) {
      _limitsSetMsg("Ошибка очистки: " + apiErrorMessage(e), true);
    }
  });
  panel.appendChild(clear);

  await refreshPricingLimitsSummary();
}

function initPricingLimitsMenu() {
  const btn = $("#btnpricingLimits");
  const menu = $("#pricingLimitsMenu");
  const panel = $("#pricingLimitsPanel");
  if (!btn || !menu || !panel) return;
  if (_pricingLimitsInited) return;
  _pricingLimitsInited = true;
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (panel.classList.contains("hidden")) {
      buildPricingLimitsPanel();
      panel.classList.remove("hidden");
    } else {
      panel.classList.add("hidden");
    }
  });
  menu.addEventListener("click", (e) => e.stopPropagation());
  document.addEventListener("click", () => panel.classList.add("hidden"));
}

let _pricingShowMenuInited = false;

// Селектор «Показ»: чекбоксы «С нулевыми товарами» и «Скрыть "пропустить"».
function initPricingShowMenu() {
  const btn = $("#btnpricingShow");
  const menu = $("#pricingShowMenu");
  const panel = $("#pricingShowPanel");
  if (!btn || !menu || !panel) return;
  if (_pricingShowMenuInited) return;
  _pricingShowMenuInited = true;

  const mkRow = (text, id, checked) => {
    const row = document.createElement("div");
    row.className = "colview-row";
    const lbl = document.createElement("label");
    lbl.className = "chk";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.id = id;
    cb.checked = checked;
    lbl.appendChild(cb);
    lbl.appendChild(document.createTextNode(" " + text));
    row.appendChild(lbl);
    return { row, cb };
  };

  const zero = mkRow("С нулевыми товарами", "pricingShowZero", loadPricingSettings().show_zero === true);
  panel.appendChild(zero.row);
  zero.cb.addEventListener("change", () => {
    const ss = loadPricingSettings();
    ss.show_zero = zero.cb.checked;
    savePricingSettings(ss);
    panel.classList.add("hidden");
    if (currentTab === "pricing") renderPricing(false);
  });

  const skip = mkRow("Скрыть «держать» и «пропустить»", "pricingHideSkip", localStorage.getItem("pricing_hide_skip") !== "0");
  panel.appendChild(skip.row);
  skip.cb.addEventListener("change", () => {
    localStorage.setItem("pricing_hide_skip", skip.cb.checked ? "1" : "0");
    panel.classList.add("hidden");
    if (currentTab === "pricing") renderPricing(false);
  });

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    panel.classList.toggle("hidden");
  });
  menu.addEventListener("click", (e) => e.stopPropagation());
  document.addEventListener("click", () => panel.classList.add("hidden"));
}

let _pricingSettingsMenuInited = false;
let _pricingSettingsVisible = localStorage.getItem("pricing_settings_visible") === "1";

// Показать/скрыть панели настроек. Вызывается и кнопкой «Настройки», и крестиком в панели.
function setPricingSettingsVisible(v) {
  _pricingSettingsVisible = !!v;
  localStorage.setItem("pricing_settings_visible", _pricingSettingsVisible ? "1" : "0");
  const box = $("#pricingSettings");
  if (box) box.classList.toggle("hidden", !_pricingSettingsVisible);
  const btn = $("#btnpricingSettings");
  if (btn) {
    btn.classList.toggle("active", _pricingSettingsVisible);
    btn.title = _pricingSettingsVisible ? "Свернуть панели настроек" : "Раскрыть панели настроек";
  }
}

// Селектор «Настройки»: сама кнопка раскрывает/сворачивает панели,
// каретка ▾ открывает меню с «Обновить» и «Развернуть всё».
function initPricingSettingsMenu() {
  const btn = $("#btnpricingSettings");
  const caret = $("#btnpricingSettingsCaret");
  const menu = $("#pricingSettingsMenu");
  const panel = $("#pricingSettingsPanel");
  const box = $("#pricingSettings");
  if (!btn || !caret || !menu || !panel || !box) return;
  if (_pricingSettingsMenuInited) return;
  _pricingSettingsMenuInited = true;

  const itemSave = document.createElement("button");
  itemSave.type = "button";
  itemSave.className = "menu-item";
  itemSave.textContent = "Обновить";
  itemSave.title = "Сохранить значения из формы и пересчитать рекомендации с новыми коэффициентами";
  const itemExpand = document.createElement("button");
  itemExpand.type = "button";
  itemExpand.className = "menu-item";
  panel.appendChild(itemSave);
  panel.appendChild(itemExpand);

  const groups = () => Array.from(box.querySelectorAll("details.p-group"));
  const refresh = () => {
    const g = groups();
    itemExpand.textContent = g.length && g.every((d) => d.open) ? "Свернуть всё" : "Развернуть всё";
  };

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    setPricingSettingsVisible(!_pricingSettingsVisible);
  });

  caret.addEventListener("click", (e) => {
    e.stopPropagation();
    refresh();
    panel.classList.toggle("hidden");
  });

  itemSave.addEventListener("click", () => {
    collectPricingSettings();
    panel.classList.add("hidden");
    if (currentTab === "pricing") renderPricing(false);
  });

  itemExpand.addEventListener("click", () => {
    const g = groups();
    const anyClosed = g.some((d) => !d.open);
    g.forEach((d) => { d.open = anyClosed; });
    saveOpenPricingGroups(g);
    refresh();
    panel.classList.add("hidden");
  });

  menu.addEventListener("click", (e) => e.stopPropagation());
  document.addEventListener("click", () => panel.classList.add("hidden"));

  setPricingSettingsVisible(_pricingSettingsVisible);
}

// Порядок и группы настроек: каждый параметр в своей строке,
// группы сворачиваются (состояние запоминается в localStorage).
const PRICING_GROUPS = [
  { title: "Режим кассы (срочность продаж)", col: 1, keys: [
      "cash_flow_bias",
  ] },
  { title: "Какие параметры влияют на цену", col: 2, keys: [
      "use_inventory", "use_sales", "use_orders", "use_margin",
      "use_replenishable", "use_season", "use_reviews", "use_quality",
      "use_returns",
  ] },
  { title: "Разгрузка акциями WB", col: 2, keys: [
      "promo_enabled", "promo_max_rows", "promo_min_stale_days",
      "promo_protect_velocity", "promo_push_pct", "promo_max_beyond_floor_pp",
  ] },
  { title: "Пороги акций WB при повышении", col: 2, keys: [
      "promo_keep_enabled", "promo_keep_gap_pct", "promo_keep_min_margin_pct",
      "promo_keep_warn_days", "promo_keep_expire_days",
  ] },
  { title: "Окно и скорость", col: 1, keys: [
      "window_days", "season_adj", "season_damp", "min_days_with_sales",
      "fallback_window_days",
  ] },
  { title: "DOC и запасы", col: 1, keys: [
      "target_doc", "doc_low", "doc_high", "dead_stock_days",
  ] },
  { title: "Цены и шаги", col: 1, keys: [
      "floor_margin_pct", "max_discount_pct", "dead_max_discount_pct",
      "estimate_missing_cost", "estimate_cost_min_peers",
      "no_econ_floor", "econ_lookback_days", "no_econ_comm_pct",
      "no_econ_logistics", "no_econ_storage", "no_econ_services",
      "max_raise_pct", "max_drop_pct",
      "lower_soften", "min_delta_pp", "raise_pct_replenishable",
      "dead_min_discount",
  ] },
  { title: "Прибыльность и T-95", col: 1, keys: [
      "deposit_annual_pct", "overprice_ratio_gate", "overprice_target_margin_pct",
      "promo_plan_allow_below_unprofitable", "promo_plan_below_max_pp",
  ] },
  { title: "Спрос и воронка", col: 1, keys: [
      "min_rating_reviews", "value_ratio_low", "value_ratio_high",
      "hot_conv_pct", "hot_backlog_factor",
      "low_conv_pct", "return_penalty",
      "demand_raise", "demand_min_signals", "demand_min_buyouts",
      "demand_min_backlog", "demand_min_rating", "demand_min_conv_pct",
      "demand_raise_pct", "demand_raise_pct_max",
      "demand_conv_low_pct", "demand_conv_high_pct",
      "demand_cart_low_pct", "demand_cart_high_pct", "demand_boost_min_orders",
      "demand_raise_max_doc",
  ] },
  { title: "Спрос, новинки и скорость из воронки", col: 1, keys: [
      "velocity_from_funnel", "velocity_basis", "funnel_velocity_field",
      "orders_buyout_prior", "orders_buyout_prior_min_orders",
      "new_item_grace_days",
      "protect_inflight_orders", "inflight_max_days",
      "demand_hold_min_orders", "demand_hold_min_backlog",
      "demand_hold_min_views", "demand_hold_max_doc",
  ] },
  { title: "Качество и рост", col: 1, keys: [
      "min_rating_for_raise", "min_conv_buyout_for_raise",
      "max_cancel_ratio_for_raise", "max_return_rate_for_raise",
      "strong_rating", "strong_buyout_conv", "strong_return_rate",
      "strong_margin_pct", "raise_boost_pct",
  ] },
  { title: "Применение и противовес", col: 1, keys: [
      "cooldown_days", "prefer_raise", "prefer_raise_bias",
      "follow_main", "main_influence_pct",
  ] },
  { title: "Ozon (price-based)", col: 1, keys: [
      "min_delta_pct", "oz_price_step", "ozon_auto_action_guard",
      "ozon_uniform_price", "ozon_uniform_max_spread_pct",
      "ozon_sales_max_age_days", "ozon_block_lower_on_stale_sales",
      "ozon_prices_max_age_hours",
  ] },
];
const PRICING_GROUPS_CLOSED_BY_DEFAULT = new Set(["Качество и рост"]);

function loadOpenPricingGroups() {
  try {
    const saved = JSON.parse(localStorage.getItem("pricing_open_groups") || "null");
    if (Array.isArray(saved)) return new Set(saved);
  } catch (e) { /* первый запуск */ }
  return null;
}

function saveOpenPricingGroups(detailsNodes) {
  const open = [];
  detailsNodes.forEach((d) => { if (d.open) open.push(d.dataset.group); });
  localStorage.setItem("pricing_open_groups", JSON.stringify(open));
}

// T-85: параметры-перечисления в панели настроек (не число и не чекбокс).
const PRICING_SELECTS = {
  velocity_basis: [
    { v: "orders_net", t: "Заказы − отмены × доля выкупа" },
    { v: "orders", t: "Заказы × доля выкупа" },
    { v: "buyouts", t: "Только выкупы" },
    { v: "legacy", t: "Старое: поле воронки / всё окно" },
  ],
};

function pricingParamRow(key, cur) {
  const lbl = document.createElement("label");
  lbl.className = "p-st";
  const head = document.createElement("span");
  head.className = "p-st-head";
  head.appendChild(document.createTextNode(PRICING_LABELS[key] || key));
  const hint = PRICING_HINTS[key];
  if (hint) {
    const tip = document.createElement("span");
    tip.className = "tip";
    tip.tabIndex = 0;
    tip.setAttribute("role", "tooltip");
    tip.appendChild(document.createTextNode("?"));
    const tipText = document.createElement("span");
    tipText.className = "tip-text";
    tipText.textContent = hint;
    tip.appendChild(tipText);
    head.appendChild(tip);
  }
  lbl.appendChild(head);
  const opts = PRICING_SELECTS[key];
  if (opts) {
    const sel = document.createElement("select");
    sel.dataset.key = key;
    for (const o of opts) {
      const op = document.createElement("option");
      op.value = String(o.v);
      op.textContent = o.t;
      if (String(o.v) === String(cur)) op.selected = true;
      sel.appendChild(op);
    }
    lbl.appendChild(sel);
    return lbl;
  }
  const input = document.createElement("input");
  input.dataset.key = key;
  if (typeof cur === "boolean") {
    input.type = "checkbox";
    input.checked = !!cur;
  } else {
    input.type = "number";
    input.step = (key === "return_penalty" || key === "season_damp" || key === "prefer_raise_bias"
      || key === "min_rating_reviews" || key === "promo_push_pct"
      || key === "value_ratio_low" || key === "value_ratio_high"
      || key === "promo_protect_velocity"
      || key === "promo_max_beyond_floor_pp"
      || key === "promo_keep_gap_pct"
      || key === "promo_keep_min_margin_pct"
      || key === "cash_flow_bias"
      || key === "orders_buyout_prior"
      || key === "overprice_ratio_gate"
      || key === "promo_plan_below_max_pp"
      || key === "lower_soften") ? "0.1" : "1";
    input.value = cur;
  }
  lbl.appendChild(input);
  return lbl;
}

async function buildPricingSettings() {
  // Режим («новая/старая версия») — часть настроек связки: пересобираем его
  // из saved при каждом построении панели (в т.ч. после смены кабинета).
  pricingModeCurrent = null;
  const _mp = pricingMpCurrent();
  if (!pricingDefaults || pricingDefaults._mp !== _mp) {
    try {
      const d = await api(_mp === "oz" ? "/pricing-ozon/defaults" : "/pricing/defaults");
      pricingDefaults = Object.assign({}, d.defaults, { _mp: _mp });
    } catch (err) {
      $("#headerMsg").textContent = "Ошибка загрузки настроек: " + err.message;
      return;
    }
  }
  await ensurePricingSettings();
  const saved = loadPricingSettings();
  const box = $("#pricingSettings");
  box.innerHTML = "";
  initPricingModeMenu(saved);
  const openSaved = loadOpenPricingGroups();
  const defaultOpen = new Set(
    PRICING_GROUPS.filter((g) => !PRICING_GROUPS_CLOSED_BY_DEFAULT.has(g.title)).map((g) => g.title)
  );
  const openSet = openSaved || defaultOpen;
  const detailsNodes = [];
  // Две таблицы-блока: параметры (слева, 1/3) | факторы (справа, 2/3).
  // Колонки создаём строго по данным — никаких лишних пустых контейнеров.
  const maxCol = Math.max(...PRICING_GROUPS.map((g) => g.col || 1));
  const cols = [];
  for (let c = 1; c <= maxCol; c++) {
    const col = document.createElement("div");
    col.className = "pricing-col pricing-col-" + c;
    cols.push(col);
  }
  for (const grp of PRICING_GROUPS) {
    const det = document.createElement("details");
    det.className = "p-group";
    det.dataset.group = grp.title;
    if (openSet.has(grp.title)) det.open = true;
    const sum = document.createElement("summary");
    sum.className = "p-group-sum";
    // Выделение названия группы мышью не должно сворачивать <details>.
    sum.addEventListener("click", (e) => { if (textSelected()) e.preventDefault(); });
    sum.appendChild(document.createTextNode(grp.title));
    det.appendChild(sum);
    const body = document.createElement("div");
    body.className = "p-group-body";
    for (const key of grp.keys) {
      if (key === "show_zero") continue;
      const cur = saved[key] !== undefined ? saved[key] : pricingDefaults[key];
      if (cur === undefined) continue;
      if (cur === undefined) continue;
      body.appendChild(pricingParamRow(key, cur));
    }
    det.appendChild(body);
    detailsNodes.push(det);
    cols[Math.min(grp.col || 2, 3) - 1].appendChild(det);
  }
  // Шапка панели: заголовок и крестик «✕» для сворачивания всех панелей.
  const head = document.createElement("div");
  head.className = "p-settings-ctrl";
  const cap = document.createElement("span");
  cap.className = "p-settings-cap";
  cap.textContent = "Настройки и коэффициенты";
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "p-settings-close";
  closeBtn.title = "Свернуть панели настроек";
  closeBtn.textContent = "✕";
  closeBtn.addEventListener("click", () => setPricingSettingsVisible(false));
  head.appendChild(cap);
  head.appendChild(closeBtn);
  box.appendChild(head);
  cols.forEach((col) => box.appendChild(col));
  detailsNodes.forEach((d) =>
    d.addEventListener("toggle", () => saveOpenPricingGroups(detailsNodes))
  );
}

// T-101: «История изменений» — снимки последних применений автопилота
// (одно нажатие «Применить» = один снимок: что было и стало по цене/скидке).
const APPLY_HIST_PAGE = 20;
let _applyRuns = null;
let _applyShown = [APPLY_HIST_PAGE, APPLY_HIST_PAGE];

// Последнее применение автопилота по активной связке: пишется в зелёную строку
// состояния (там же, где сводка расчёта), а не в тулбар — иначе длинный текст
// раздвигает кнопки.
let _pricingLastApply = null;

function fmtLastApplyFull(la) {
  if (!la) return "";
  const mp = MP_LABELS[la.marketplace] || (la.marketplace === "mixed" ? "WB+Ozon" : (la.marketplace || ""));
  // Секунды/микросекунды в строке состояния только съедают место — до минут.
  const t = String(la.applied_at || "").slice(0, 16);
  let s = "Последнее применение" + (mp ? " " + mp : "") + ": " + t;
  s += " · применено: " + la.count;
  const a = la.actions || {};
  const parts = [];
  if (a.RAISE) parts.push("поднять " + a.RAISE);
  if (a.LOWER) parts.push("снизить " + a.LOWER);
  if (a.HALVE) parts.push("÷2 " + a.HALVE);
  if (a.MIN) parts.push("мин. " + a.MIN);
  if (parts.length) s += " (" + parts.join(", ") + ")";
  if (la.avg_before_price != null && la.avg_after_price != null) {
    s += " · витрина ср. " + fmt(la.avg_before_price) + " → " + fmt(la.avg_after_price) + " ₽";
  }
  if (la.avg_before_discount != null && la.avg_after_discount != null) {
    s += " · скидка ср. " + fmt(la.avg_before_discount) + "% → " + fmt(la.avg_after_discount) + "%";
  }
  return s;
}

async function refreshPricingLastApply(mp) {
  try {
    _pricingLastApply = await api("/pricing/last-apply?mp=" + (mp || ""));
  } catch (err) {
    _pricingLastApply = null;
  }
  return _pricingLastApply;
}

// Текст о последнем применении для строки состояния: полный (дата, что и где
// применили), «применений ещё не было» — пока журнал пуст.
function lastApplyStatusText() {
  const la = _pricingLastApply && _pricingLastApply.last_apply;
  return la ? fmtLastApplyFull(la) : "применений ещё не было";
}

function applyHistOnlyOzon(run) {
  const mps = (run && run.marketplaces) || [];
  return mps.length > 0 && mps.every((mp) => mp === "ozon");
}

function applyHistSummary(run, idx) {
  const label = idx === 0 ? "Последнее применение"
    : idx === 1 ? "Предыдущее применение" : "Применение " + (idx + 1);
  const mps = ((run.marketplaces || []).map((mp) => MP_LABELS[mp] || mp)).join("+");
  let s = label + ": " + String(run.applied_at || "").slice(0, 16);
  if (mps) s += " · " + mps;
  s += " · изменений: " + fmt(run.count);
  const a = run.actions || {};
  const parts = [];
  if (a.RAISE) parts.push("поднять " + a.RAISE);
  if (a.LOWER) parts.push("снизить " + a.LOWER);
  if (a.HALVE) parts.push("÷2 " + a.HALVE);
  if (a.MIN) parts.push("мин. " + a.MIN);
  if (parts.length) s += " (" + parts.join(", ") + ")";
  if (run.avg_before_price != null && run.avg_after_price != null) {
    s += " · витрина ср. " + fmt(run.avg_before_price) + " → " +
      fmt(run.avg_after_price) + " ₽";
  }
  if (!applyHistOnlyOzon(run) && run.avg_before_discount != null &&
      run.avg_after_discount != null) {
    s += " · скидка ср. " + fmt(run.avg_before_discount) + "% → " +
      fmt(run.avg_after_discount) + "%";
  }
  if (run.articles_total > run.articles.length) {
    s += " · показаны первые " + fmt(run.articles.length);
  }
  return s;
}

function applyHistHeaders(run) {
  const moneyDelta = (v) => v == null ? "—"
    : '<span class="' + cls(v) + '">' + (Number(v) > 0 ? "+" : "") + fmtMoney(v) + "</span>";
  const heads = [
    { k: "article", label: "Артикул", render: cellFmts.text },
    { k: "name", label: "Наименование", render: cellFmts.text },
    { k: "marketplace", label: "МП", render: (v) => MP_LABELS[v] || v || "—" },
    { k: "action", label: "Решение", render: actionCell },
    { k: "before_price", label: "Цена было, руб", num: true, render: cellFmts.money },
    { k: "after_price", label: "Цена стало, руб", num: true, render: cellFmts.money },
    { k: "_delta_price", label: "Δ цены, руб", num: true, render: moneyDelta },
  ];
  if (!applyHistOnlyOzon(run)) {
    heads.push(
      { k: "before_discount", label: "Скидка было, %", num: true, render: (v) => v == null ? "—" : fmt(v) + "%" },
      { k: "after_discount", label: "Скидка стало, %", num: true, render: (v) => v == null ? "—" : fmt(v) + "%" },
      { k: "_delta_discount", label: "Δ скидки, п.п.", num: true, render: (v) => v == null ? "—"
        : '<span class="' + cls(v) + '">' + (Number(v) > 0 ? "+" : "") + fmt(v) + "</span>" },
    );
  }
  heads.push({ k: "reason", label: "Причина", render: cellFmts.reasonShort });
  return heads;
}

function applyHistRows(rows) {
  return (rows || []).map((r) => Object.assign({}, r, {
    _delta_price: r.after_price == null ? null
      : Number(r.after_price) - Number(r.before_price || 0),
    _delta_discount: r.after_discount == null ? null
      : Number(r.after_discount) - Number(r.before_discount || 0),
  }));
}

function renderApplyHistory() {
  const box = $("#pricingHistory");
  if (!_applyRuns || !_applyRuns.length) {
    box.innerHTML = '<div class="empty">История пуста — снимок появится после первого применения скидок через API</div>';
    return;
  }
  let html = "";
  _applyRuns.forEach((run, idx) => {
    const rows = applyHistRows(run.articles);
    const shown = Math.min(_applyShown[idx] || APPLY_HIST_PAGE, rows.length);
    html += '<div class="pricing-apply-run">';
    html += '<div class="pricing-apply-head">' + escapeHtml(applyHistSummary(run, idx)) + "</div>";
    html += '<div class="table-wrap">' +
      table(applyHistHeaders(run), rows.slice(0, shown)) + "</div>";
    const rest = rows.length - shown;
    if (rest > 0) {
      html += '<div class="pricing-apply-more"><button class="btn small" data-apply-more="' +
        idx + '">Ещё ' + Math.min(rest, APPLY_HIST_PAGE) + " · осталось " + rest +
        "</button></div>";
    }
    html += "</div>";
  });
  box.innerHTML = html;
  box.querySelectorAll("button[data-apply-more]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const i = Number(btn.dataset.applyMore);
      _applyShown[i] = (_applyShown[i] || APPLY_HIST_PAGE) + APPLY_HIST_PAGE;
      renderApplyHistory();
    });
  });
}

async function renderPricingHistory() {
  const box = $("#pricingHistory");
  let data;
  try {
    data = await api("/pricing/apply-history?runs=2");
  } catch (err) {
    box.innerHTML = '<div class="empty">Не удалось загрузить историю изменений</div>';
    return;
  }
  _applyRuns = data.runs || [];
  _applyShown = [APPLY_HIST_PAGE, APPLY_HIST_PAGE];
  renderApplyHistory();
}

function pricingWithDates(s) {
  const f = filters();
  if (f.date_from) s.date_from = f.date_from;
  if (f.date_to) s.date_to = f.date_to;
  return s;
}

let _pricingRows = [];
let _pricingResp = null;
let pricingModeCurrent = null;

// Строка реально уйдёт в API: решение есть (RAISE/LOWER/HALVE) и сервер не
// пропустит её по кулдауну. T-64: раньше кулдаун проверялся только на
// применении — таблица показывала десятки «решений», а отправлялось 0 строк.
function pricingApplyable(r) {
  if ((r.status || "suggested") !== "suggested") return false;
  if (pricingMpCurrent() === "oz") return r.action === "RAISE" || r.action === "LOWER";
  return r.action === "RAISE" || r.action === "LOWER" || r.action === "HALVE";
}

// Чекбоксы исключения из WB-применения. Галочка означает «не отправлять эту
// строку ни в один WB-запрос» (основное применение, минимальные цены, шаблон
// минимальных цен автоакций). Состояние храним по артикулу — оно переживает
// фильтрацию, перестановку колонок и пересчёт рекомендаций; Ozon не затрагиваем.
const PRICING_EXCLUDE_KEY = "pricing-wb-excluded-articles";
let _pricingExcluded = null;
function pricingExcludedSet() {
  if (_pricingExcluded) return _pricingExcluded;
  let raw = [];
  try {
    const v = JSON.parse(localStorage.getItem(PRICING_EXCLUDE_KEY) || "[]");
    if (Array.isArray(v)) raw = v;
  } catch (e) { /* битый localStorage — начинаем с пустого списка */ }
  _pricingExcluded = new Set(raw.map((x) => String(x)).filter(Boolean));
  return _pricingExcluded;
}
function pricingExcludedSave() {
  try {
    localStorage.setItem(PRICING_EXCLUDE_KEY,
      JSON.stringify(Array.from(pricingExcludedSet())));
  } catch (e) { /* приватный режим — состояние живёт до перезагрузки */ }
}
function pricingExcludedKey(r) {
  const v = r && (r.article || r.nm_id);
  return v ? String(v).trim().toUpperCase() : "";
}
function pricingIsExcluded(r) {
  const k = pricingExcludedKey(r);
  return !!k && pricingExcludedSet().has(k);
}
function pricingCanApply(r) {
  if (!pricingApplyable(r)) return false;
  if (pricingMpCurrent() === "oz") return true;
  return !pricingIsExcluded(r);
}
function pricingSetExcluded(r, yes) {
  const k = pricingExcludedKey(r);
  if (!k) return;
  const set = pricingExcludedSet();
  if (yes) set.add(k); else set.delete(k);
  pricingExcludedSave();
}
function pricingSetExcludedAll(rows, yes) {
  for (const r of rows || []) pricingSetExcluded(r, yes);
}
function pricingExcludedCount(rows) {
  return (rows || []).filter((r) => pricingApplyable(r) && pricingIsExcluded(r)).length;
}
function pricingWbRows(rows) {
  return (rows || []).filter((r) => !pricingIsExcluded(r));
}

// Синхронизация чекбоксов после каждой перерисовки таблицы (в том числе при
// фильтрации): галочки берутся из хранилища, а не из текущего набора строк.
function pricingSyncExcludeUi(container, rows) {
  if (!container || pricingMpCurrent() === "oz") return;
  const all = container.querySelector("input.pricing-exclude-all");
  const list = rows || [];
  if (all) {
    const keys = list.map(pricingExcludedKey).filter(Boolean);
    const on = keys.filter((k) => pricingExcludedSet().has(k)).length;
    all.checked = keys.length > 0 && on === keys.length;
    all.indeterminate = on > 0 && on < keys.length;
    all.title = "Не применять в WB все отфильтрованные строки (" + fmt(keys.length) +
      ") — галочка означает исключение из отправки";
  }
  container.querySelectorAll("input.pricing-exclude-row").forEach((box) => {
    box.checked = pricingExcludedSet().has(box.dataset.exclKey || "");
  });
}

// Ручной сдвиг дельты скидки WB. Ключ — тот же артикул (верхний регистр),
// что и у исключений, поэтому значения не зависят от текущего фильтра.
const PRICING_SHIFT_KEY = "pricing-wb-delta-shifts";
let _pricingShifts = null;
function pricingShiftStore() {
  if (_pricingShifts) return _pricingShifts;
  let raw = {};
  try {
    const v = JSON.parse(localStorage.getItem(PRICING_SHIFT_KEY) || "{}");
    if (v && typeof v === "object" && !Array.isArray(v)) raw = v;
  } catch (e) { /* битый localStorage — начинаем с пустого */ }
  _pricingShifts = raw;
  return _pricingShifts;
}
function pricingShiftSave() {
  try { localStorage.setItem(PRICING_SHIFT_KEY, JSON.stringify(pricingShiftStore())); }
  catch (e) { /* приватный режим — живёт до перезагрузки */ }
}
function pricingShiftRaw(r) {
  const k = pricingExcludedKey(r);
  if (!k) return "";
  const v = pricingShiftStore()[k];
  return v == null ? "" : String(v);
}
function pricingShiftSet(r, raw) {
  const k = pricingExcludedKey(r);
  if (!k) return;
  const v = String(raw == null ? "" : raw).trim();
  const st = pricingShiftStore();
  if (v) st[k] = v; else delete st[k];
  pricingShiftSave();
}
function pricingShiftSetAll(rows, raw) {
  for (const r of rows || []) pricingShiftSet(r, raw);
}
// "2" / "+2" / "2 п.п." → +2 п.п. к дельте; "50%" → дельта ×1.5.
function pricingShiftParse(raw) {
  const s = String(raw == null ? "" : raw).trim().replace(",", ".");
  if (!s) return null;
  const pct = /%$/.test(s);
  const num = Number(s.replace(/%$/, "").replace(/\s*п\.п\.?$/i, "").trim());
  if (!isFinite(num)) return null;
  return { pct: pct, value: num };
}
function pricingShiftApply(r) {
  if (!r) return;
  if (!r._shiftBase) {
    r._shiftBase = {
      target: r.target_discount, delta: r.delta_discount,
      vis: r.target_vis, cur: r.current_discount, price: r.price,
      action: r.action, status: r.status, reason: r.reason,
    };
  }
  const b = r._shiftBase;
  // Возвращаем базовую рекомендацию сервера перед каждым пересчётом — иначе
  // сдвиг применялся бы к уже сдвинутому значению.
  r.target_discount = b.target;
  r.delta_discount = b.delta;
  r.target_vis = b.vis;
  r.action = b.action;
  r.status = b.status;
  r.reason = b.reason;
  delete r.delta_shift;
  const raw = pricingShiftRaw(r);
  const sh = pricingShiftParse(raw);
  if (!sh) return;
  const cur = Number(b.cur) || 0;
  let target;
  if (b.target != null && b.delta != null) {
    // Есть решение автопилота: сдвигаем дельту (3% + 2 = 5%; 50% → 4,5%).
    const delta = sh.pct ? Number(b.delta) * (1 + sh.value / 100)
                         : Number(b.delta) + sh.value;
    target = cur + delta;
  } else if (sh.pct) {
    // Нет решения («держать», пропуск): база — текущая скидка. 50% → ×1,5.
    target = cur * (1 + sh.value / 100);
  } else {
    target = cur + sh.value;
  }
  // WB принимает скидку 0..99 — не показываем значение, которое API не примет.
  target = Math.max(0, Math.min(99, target));
  let delta = target - cur;
  r.target_discount = Math.round(target * 10) / 10;
  r.delta_discount = Math.round(delta * 10) / 10;
  const price = Number(b.price);
  r.target_vis = (isFinite(price) && price > 0)
    ? Math.round(price * (1 - r.target_discount / 100) * 100) / 100 : b.vis;
  r.delta_shift = raw;
  // Раньше строки без решения не уходили в WB. Ручной сдвиг превращает их
  // в обычное решение: иначе пользователь видит новую скидку, но «Применить»
  // её игнорирует. Кулдаун и исключения при этом не обходятся.
  if (b.target == null || b.delta == null) {
    if (Math.abs(delta) > 1e-9) {
      r.action = delta > 0 ? "LOWER" : "RAISE";
      r.status = "suggested";
      const prev = String(b.reason || "").trim();
      r.reason = (prev ? prev + " · " : "") + "ручной сдвиг";
    }
  }
}
function pricingShiftApplyAll(rows) {
  for (const r of rows || []) pricingShiftApply(r);
}
function pricingShiftCount(rows) {
  return (rows || []).filter((r) => pricingApplyable(r) && !!pricingShiftParse(pricingShiftRaw(r))).length;
}
// Значения берём из хранилища, а не из DOM: pagedTable пересобирает тело при
// каждом фильтре/сортировке. Шапка показывает счётчик сдвинутых строк.
function pricingShiftSync(container, rows) {
  if (!container) return;
  const list = rows || [];
  const shifted = pricingShiftCount(list);
  container.querySelectorAll("input.pricing-shift-inp").forEach((inp) => {
    const key = inp.dataset.shiftKey || "";
    inp.value = pricingShiftStore()[key] || "";
  });
  const all = container.querySelector("input.pricing-shift-all");
  if (all) {
    all.title = "Сдвиг дельты для всех отфильтрованных строк (" + fmt(list.length) +
      "): число = ±п.п., 50% = ×1,5. Сейчас сдвинуто: " + fmt(shifted);
  }
  const clear = container.querySelector("button.pricing-shift-clear");
  if (clear) {
    // Кнопка всегда активна: disabled даёт курсор wait (.btn:disabled) и
    // выглядит «зависшей», хотя сдвигов просто может не быть.
    clear.disabled = false;
    clear.title = shifted
      ? "Сбросить сдвиг у " + fmt(shifted) + " отфильтрованных строк"
      : "У видимых строк сдвигов нет";
  }
}

function refreshApplyButton() {
  const btn = $("#pricingApply");
  if (!btn) return;
  const oz = pricingMpCurrent() === "oz";
  const actives = _pricingRows.filter(pricingCanApply);
  const inCooldown = _pricingRows.filter((r) => r.status === "skipped_cooldown").length;
  const canApply = actives.length > 0;
  btn.disabled = !canApply;
  if (!canApply && inCooldown) {
    btn.title = "Все рекомендации в кулдауне (" + fmt(inCooldown) +
      ") — повторное изменение цены после его окончания; кулдаун настраивается " +
      "в параметрах автопилота";
    return;
  }
  btn.title = oz
    ? (canApply ? "Применить цены витрины Ozon для видимых строк" : "Нет видимых рекомендаций Ozon для применения")
    : (canApply ? "Применить через WB API только видимые в таблице строки (с учётом фильтров)" : "Нет видимых рекомендаций на изменение — применить больше нечего");
}

// Какая агрегация нужна в строке «Итого» для каждой колонки: sum (сумма) или avg (среднее).
const PRICING_FOOT = {
  stock: "sum", stock_wb: "sum", in_way: "sum", buyouts: "sum", backlog: "sum",
  add_to_wishlist: "sum", cancel_sum: "sum", margin: "sum", margin_gross: "sum",
  delta_discount: "avg", target_discount: "avg", current_discount: "avg", target_vis: "avg", current_vis: "avg",
  avg_price: "avg", net_cost: "avg", margin_pct: "avg", margin_per_one: "avg", feedback_rating: "avg",
  margin_pct_at_target: "avg", conv_buyout_percent: "avg", return_rate: "avg", conv_pct: "avg",
  revenue_per_one: "avg", income_per_one: "avg", commission_per_one: "avg",
  logistics_per_one: "avg", storage_per_one: "avg", doc: "avg", velocity: "avg", trend: "avg",
  promo_count: "sum", promo_part_pct: "avg", promo_tier_pct: "avg", promo_tier_boost: "avg", promo_cap_pct: "avg", promo_plan_pct: "avg",
  promo_limit_count: "sum", promo_limit_keep: "sum", promo_limit_total: "sum", promo_limit_price: "avg",
  promo_delta_discount: "avg", promo_score: "avg",
};
function pricingFooters(rows) {
  const accum = {};
  for (const k of Object.keys(PRICING_FOOT)) {
    let sum = 0, cnt = 0;
    for (const r of rows) {
      const n = Number(r[k]);
      if (r[k] != null && r[k] !== "" && isFinite(n)) { sum += n; cnt++; }
    }
    if (!cnt) continue;
    accum[k] = PRICING_FOOT[k] === "sum" ? sum : { avg: sum / cnt };
  }
  return accum;
}

const PRICES_STALE_HOURS = 12;

function pricingAgeText(hours) {
  if (hours < 1) return Math.max(1, Math.round(hours * 60)) + " мин";
  if (hours < 48) return Math.round(hours) + " ч";
  return Math.round(hours / 24) + " дн";
}

// Плашка актуальности снимка цен: расчёт идёт по базе (мгновенно), а не по
// живому WB API, поэтому показываем, как давно снимок обновляли.
function renderPricingPricesAge(data) {
  const el = $("#pricingPricesAge");
  if (!el) return;
  const stamp = data && data.prices_updated_at;
  if (!stamp) {
    el.textContent = data && data.prices_source === "wb_api"
      ? "цены WB: из API"
      : "";
    el.removeAttribute("data-stale");
    return;
  }
  const t = Date.parse(stamp);
  if (!isFinite(t)) { el.textContent = ""; el.removeAttribute("data-stale"); return; }
  const hours = (Date.now() - t) / 36e5;
  el.textContent = "цены WB: " + pricingAgeText(hours) + " назад";
  el.setAttribute("data-stale", hours > PRICES_STALE_HOURS ? "1" : "0");
}

async function refreshPricingPrices() {
  const oz = pricingMpCurrent() === "oz";
  const msg = statusEl();
  const btn = $("#pricingPriceRefresh");
  const prev = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Обновляю цены…"; }
  const prog = startProgress(msg, oz ? "Загружаю цены Ozon" : "Загружаю цены WB");
  let resp;
  try {
    resp = await fetch(oz ? "/api/ozon/prices" : "/api/wb/prices?excel=0", {
      method: "POST",
      headers: { "X-Progress-Id": prog.op },
    });
  } finally {
    prog.stop();
  }
  try {
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error((j.detail || resp.status) || "не удалось загрузить цены");
    msg.textContent = (oz ? "Цены Ozon" : "Цены WB") + " загружены: " + fmt(j.count || 0) + " позиций. Пересчитываю…";
    await renderPricing(false);
    msg.textContent = (oz ? "Цены Ozon" : "Цены WB") + " обновлены: " + fmt(j.count || 0) + " позиций";
  } catch (err) {
    msg.textContent = "Ошибка загрузки цен: " + err.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prev; }
  }
}

// Пустое состояние таблицы автопилота: «нет данных» и «все строки скрыл
// фильтр» — разные вещи. Второе раньше выглядело как «Нет данных за выбранный
// период», хотя данные есть: 305 строк с причиной «держать/пропустить».
function pricingEmptyText(rows, hiddenPassive, hidePassive, reason, costOnly) {
  if (rows.length) return "";
  // T-81: в режиме «только без себестоимости» пустой список — это хорошая новость.
  if (costOnly) return "Товаров без себестоимости нет — у всех в каталоге указана.";
  if (reason) return reason;
  if (hidePassive && hiddenPassive > 0) {
    return "Все " + fmt(hiddenPassive) + " строк скрыты фильтром «Скрыть " +
      "держать/пропустить» — снимите галочку в тулбаре, чтобы увидеть " +
      "причины решений.";
  }
  return "Нет данных за выбранный период";
}

// T-81: предупреждение «себестоимость не указана» + кнопка-фильтр по таким
// товарам. Показывается, только если в ответе есть строки без net_cost.
function renderPricingCostWarn(data) {
  const box = $("#pricingCostWarn");
  const txt = $("#pricingCostWarnText");
  const btn = $("#pricingCostOnly");
  if (!box || !txt || !btn) return;
  const noCost = Number(data.no_cost || 0);
  const est = Number(data.cost_estimated || 0);
  const ayKnown = Number(data.annual_yield_known || 0);
  const ayLow = Number(data.annual_yield_low || 0);
  const ayAvg = data.annual_yield_avg;
  const dep = Number((data.settings || {}).deposit_annual_pct ?? 20);
  const parts = [];
  if (noCost) {
    let t = "Себестоимость не указана у " + fmt(noCost) + " тов.";
    if (est) {
      t += " — у " + fmt(est) + " пол безубыточности считается по оценке " +
        "соседей (группа → наименование → префикс артикула)";
    }
    t += ". Сначала проверьте каталог в «Личные кабинеты → Ссылки и хранилища → " +
      "Каталог себестоимости (products.xlsx)» и нажмите «Обновить каталог из файла»: " +
      "если артикул есть в файле, себестоимость придёт оттуда, а оценка соседей не понадобится.";
    parts.push(t);
  }
  if (ayKnown && ayAvg != null && ayAvg < dep) {
    parts.push("T-95: средняя доходность капитала по товарам с данными ~" + fmt(ayAvg) +
      "%/год, ниже ориентира " + fmt(dep) + "%/год (сигнал по фирме/портфелю). Товаров ниже ориентира: " + fmt(ayLow) +
      " из " + fmt(ayKnown) + " — стоит обратить внимание, но не демпинговать ниже пола.");
  } else if (ayLow > 0) {
    parts.push("T-95: товаров с доходностью ниже ориентира " + fmt(dep) + "%/год: " +
      fmt(ayLow) + " из " + fmt(ayKnown) + ".");
  }
  if (!parts.length) {
    box.classList.add("hidden");
    return;
  }
  txt.textContent = parts.join(" ");
  btn.textContent = noCost
    ? (pricingCostOnly ? "Показать все товары" : "Товары без себестоимости (" + fmt(noCost) + ")")
    : "";
  btn.style.display = noCost ? "" : "none";
  btn.classList.toggle("active", pricingCostOnly);
  box.classList.remove("hidden");
}
async function renderPricing(apply, applyNote) {
  if (pricingMpCurrent() === "oz") return renderPricingOzon(apply, applyNote);
  await buildPricingSettings();
  syncPricingMpUi();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  const msg = statusEl();
  const likeEl = $("#pricingLike") || { value: "" };
  const qRaw = likeEl.value.trim();
  const q = qRaw.toLowerCase();
  // Список «Артикулы ▾» резолвится на сервере (баркоды/nmID/артикулы Ozon),
  // как в остальных вкладках, и складывается с поиском через «И» (T-69).
  const artsParam = pricingArtsMenu.param();
  if (artsParam) s.articles = artsParam;
  const hideSkipEl = $("#pricingHideSkip");
  const hidePassive = hideSkipEl ? hideSkipEl.checked : false;
  msg.textContent = "Считаю рекомендации…";
  try {
    const data = await apiPost("/pricing/recommendations", s);
    _pricingResp = data;
    // renderPricingPricesAge(data); // перенесено в строку состояния
    const allRows = data.rows || [];
    // Ручной сдвиг накладывается поверх свежей рекомендации; базовые значения
    // сервера сохраняются в строке (_shiftBase) для пересчёта при вводе.
    pricingShiftApplyAll(allRows);
    let pre = allRows;
    // T-81: кнопка «Товары без себестоимости» — фильтр по каталогу
    // (net_cost_catalog, а не по оценке: оценённые тоже нуждаются в заполнении).
    if (pricingCostOnly) pre = pre.filter((r) => Number(r.net_cost_catalog) <= 0);
    if (data.articles) {
      pricingArtsMenu.setInfo(data.articles);
      pricingArtsMenu.updateButton();
      pricingArtsMenu.syncNote();
    }
    const artsMsg = (data.articles && data.articles.tokens)
      ? " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens) : "";
    if (q) {
      pre = pre.filter((r) =>
        likeMatchFields(q, [r.article, r.name])
      );
    }
    const hiddenPassive = pre.filter((r) => r.action === "SKIP" || r.action === "HOLD").length;
    const rows = hidePassive
      ? pre.filter((r) => r.action !== "SKIP" && r.action !== "HOLD")
      : pre;
    // Сводка пересчитывается по видимым (отфильтрованным по колонкам) строкам —
    // onFilter в pagedTable вызывает её при каждой фильтрации.
    const updateSummary = (visible) => {
      // «Решений» = строки, которые действительно уйдут в WB (не кулдаун,
      // не исключены чекбоксом).
      const actionable = visible.filter(pricingCanApply).length;
      const excluded = pricingExcludedCount(visible);
      const shifted = pricingShiftCount(visible);
      const underCooldown = visible.filter((r) => r.status === "skipped_cooldown").length;
      // Результат только что выполненного применения — первым: в хвосте строки
      // состояния его обрезает HEADER_MSG_MAX (T-64).
      let summary = (applyNote ? applyNote + " · " : "") + "Товаров: " + fmt(visible.length);
      if (allRows.length !== visible.length) summary += " из " + fmt(allRows.length);
      summary += ", решений: " + fmt(actionable);
      // Исключённые и кулдаун — сразу после «решений»: в хвосте строки
      // состояния их обрезает HEADER_MSG_MAX.
      if (excluded) summary += ", исключено: " + fmt(excluded);
      if (shifted) summary += ", со сдвигом: " + fmt(shifted);
      if (underCooldown) summary += ", в кулдауне: " + fmt(underCooldown);
      if (hidePassive && hiddenPassive > 0) summary += ", скрыто «держать»/«пропустить»: " + fmt(hiddenPassive);
      // T-81: сколько товаров без себестоимости и у скольких она оценена.
      // До «последнего применения»: хвост строки состояния обрезается.
      const noCost = Number(data.no_cost || 0);
      if (noCost > 0) {
        summary += ", без себестоимости: " + fmt(noCost) +
          " (оценка соседей: " + fmt(Number(data.cost_estimated || 0)) + ")";
      }
      if (artsMsg) summary += artsMsg;
      // Последнее применение — сразу после счётчиков: в строке состояния текст
      // обрезается по HEADER_MSG_MAX, и в хвосте его было бы не видно.
      summary += " · " + lastApplyStatusText();
      const hiddenDead = Number(data.hidden_dead || 0);
      if (hiddenDead > 0) summary += ", скрыто нулевых: " + fmt(hiddenDead) + " (вкл. «С нулевыми товарами»)";
      const nonWb = Number(data.non_wb || 0);
      if (nonWb > 0) summary += ", артикулов не из WB-карточек: " + fmt(nonWb) + " (исключены)";
      if (data.settings && data.settings.mode === "old") summary += " · старая модель (не рекомендуется)";
      if (data.date_from && data.date_to) summary += " · окно " + data.date_from + ".." + data.date_to;
      if (data.as_of) summary += " · на " + data.as_of;
      if (data.note) summary += " · " + data.note;
      // Добавляем информацию о снимке цен WB (как давно обновляли)
      try {
        if (data.prices_updated_at) {
          const t = Date.parse(data.prices_updated_at);
          if (isFinite(t)) {
            const hours = (Date.now() - t) / 36e5;
            summary += " · цены WB: " + pricingAgeText(hours) + " назад";
          } else if (data.prices_source === "wb_api") {
            summary += " · цены WB: из API";
          }
        } else if (data.prices_source === "wb_api") {
          summary += " · цены WB: из API";
        }
      } catch (e) { /* ignore */ }
      // Длиннее HEADER_MSG_MAX — хвост уходит в тултип через normalizeStatus.
      msg.textContent = summary;
    };
    await refreshPricingLastApply("wb");
    renderPricingCostWarn(data);
    updateSummary(rows);
    // pagedTable не вызывает onFilter на пустом наборе — сбрасываем строки
    // сами, иначе кнопка «Применить» останется от предыдущего расчёта.
    _pricingRows = rows;
    const tableBox = $("#pricingTable");
    pagedTable(tableBox, colViewHeaders("pricing", pricingActiveHeaders()), rows, null, null, colViewPinKeys("pricing"), {
      footersFn: pricingFooters,
      emptyText: pricingEmptyText(rows, hiddenPassive, hidePassive,
        artsEmptyReason(qRaw, data.articles), pricingCostOnly),
      onFilter: (visible) => {
        _pricingRows = visible;
        updateSummary(visible);
        refreshApplyButton();
        pricingSyncExcludeUi(tableBox, visible);
        pricingShiftSync(tableBox, visible);
      },
    });
    // Делегируем на контейнер: pagedTable пересобирает DOM при сортировке
    // и фильтрации, но сам контейнер остаётся тем же.
    if (tableBox && !tableBox._pricingToolBound) {
      tableBox._pricingToolBound = true;
      const repaint = () => {
        const pt = tableBox._pt;
        if (pt && pt.repaint) pt.repaint();
      };
      const afterExcludeChange = () => {
        const pt = tableBox._pt;
        pricingSyncExcludeUi(tableBox, _pricingRows);
        if (pt && pt.onFilter) pt.onFilter(_pricingRows);
      };
      tableBox.addEventListener("change", (ev) => {
        const t = ev.target;
        if (!t || !t.matches) return;
        if (t.matches("input.pricing-exclude-all")) {
          pricingSetExcludedAll(_pricingRows, t.checked);
          afterExcludeChange();
        } else if (t.matches("input.pricing-exclude-row")) {
          const row = (_pricingRows || []).find((r) => pricingExcludedKey(r) === t.dataset.exclKey);
          if (row) pricingSetExcluded(row, t.checked);
          afterExcludeChange();
        } else if (t.matches("input.pricing-shift-inp")) {
          const key = t.dataset.shiftKey || "";
          const row = (_pricingRows || []).find((r) => pricingExcludedKey(r) === key);
          if (row) {
            pricingShiftSet(row, t.value);
            pricingShiftApply(row);
            repaint();
          }
        } else if (t.matches("input.pricing-shift-all")) {
          const v = String(t.value || "").trim();
          if (v) {
            pricingShiftSetAll(_pricingRows, v);
            pricingShiftApplyAll(_pricingRows);
            repaint();
          }
        }
      });
      tableBox.addEventListener("keydown", (ev) => {
        const t = ev.target;
        if (ev.key === "Enter" && t && t.matches &&
            (t.matches("input.pricing-shift-inp") || t.matches("input.pricing-shift-all"))) {
          ev.preventDefault();
          t.blur(); // change сохранит значение и перерисует таблицу
        }
      });
      tableBox.addEventListener("click", (ev) => {
        const b = ev.target && ev.target.closest
          ? ev.target.closest("button.pricing-shift-clear") : null;
        if (!b) return;
        pricingShiftSetAll(_pricingRows, "");
        pricingShiftApplyAll(_pricingRows);
        repaint();
      });
    }
    await renderPricingHistory();
    refreshApplyButton();
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

// Автопилот цен Ozon (price-based). Считает по базовым артикулам, меняет цену
// витрины напрямую. Журнал решений — общий (/pricing/history).
async function renderPricingOzon(apply, applyNote) {
  await buildPricingSettings();
  syncPricingMpUi();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  const msg = statusEl();
  const likeEl = $("#pricingLike") || { value: "" };
  const qRaw = likeEl.value.trim();
  const q = qRaw.toLowerCase();
  // Список «Артикулы ▾» резолвится на сервере и складывается с поиском через «И» (T-69).
  const artsParam = pricingArtsMenu.param();
  if (artsParam) s.articles = artsParam;
  const hideSkipEl = $("#pricingHideSkip");
  const hidePassive = hideSkipEl ? hideSkipEl.checked : false;
  msg.textContent = "Считаю рекомендации Ozon…";
  try {
    const data = await apiPost("/pricing-ozon/recommendations", s);
    _pricingResp = data;
    // renderPricingPricesAge(data); // перенесено в строку состояния
    const allRows = data.rows || [];
    let pre = allRows;
    if (data.articles) {
      pricingArtsMenu.setInfo(data.articles);
      pricingArtsMenu.updateButton();
      pricingArtsMenu.syncNote();
    }
    const artsMsg = (data.articles && data.articles.tokens)
      ? " · по списку: " + fmt(data.articles.matched) + "/" + fmt(data.articles.tokens) : "";
    if (q) {
      pre = pre.filter((r) =>
        likeMatchFields(q, [r.article, r.name])
      );
    }
    const hiddenPassive = pre.filter((r) => r.action === "SKIP" || r.action === "HOLD").length;
    const rows = hidePassive
      ? pre.filter((r) => r.action !== "SKIP" && r.action !== "HOLD")
      : pre;
    const updateSummary = (visible) => {
      // «Решений» = строки, которые действительно уйдут в Ozon (не кулдаун).
      const actionable = visible.filter(pricingApplyable).length;
      const underCooldown = visible.filter((r) => r.status === "skipped_cooldown").length;
      let summary = (applyNote ? applyNote + " · " : "") + "Ozon · товаров: " + fmt(visible.length);
      if (allRows.length !== visible.length) summary += " из " + fmt(allRows.length);
      summary += ", решений: " + fmt(actionable);
      // Кулдаун — сразу после «решений»: в хвосте строки его обрезает HEADER_MSG_MAX.
      if (underCooldown) summary += ", в кулдауне: " + fmt(underCooldown);
      if (hidePassive && hiddenPassive > 0) summary += ", скрыто «держать»/«пропустить»: " + fmt(hiddenPassive);
      // Ozon: что скрыто фильтром «без остатка/движения» и что заблокировано
      // предохранителями (устаревшие продажи, разброс цен размеров).
      const hiddenDead = Number(data.hidden_dead || 0);
      if (hiddenDead > 0) summary += ", скрыто без остатка/движения: " + fmt(hiddenDead);
      const staleBlocked = Number(data.stale_blocked || 0);
      if (staleBlocked > 0) summary += ", снижение заблокировано (устаревшие продажи): " + fmt(staleBlocked);
      const spreadBlocked = Number(data.spread_blocked || 0);
      if (spreadBlocked > 0) summary += ", разброс цен: " + fmt(spreadBlocked);
      if (data.sales_stale) {
        summary += " · продажи Ozon устарели (последние: " + (data.sales_as_of || "нет") + ")";
      }
      if (data.prices_stale) {
        summary += " · цены Ozon устарели (" + fmt(data.prices_age_hours) + " ч) — обновите";
      }
      if (data.ozon_uniform_price === false) summary += " · унификация размеров выключена";
      // T-81: сколько товаров без себестоимости и у скольких она оценена.
      // До «последнего применения»: хвост строки состояния обрезается.
      const noCost = Number(data.no_cost || 0);
      if (noCost > 0) {
        summary += ", без себестоимости: " + fmt(noCost) +
          " (оценка соседей: " + fmt(Number(data.cost_estimated || 0)) + ")";
      }
      if (artsMsg) summary += artsMsg;
      summary += " · " + lastApplyStatusText();
      if (data.date_from && data.date_to) summary += " · окно " + data.date_from + ".." + data.date_to;
      if (data.as_of) summary += " · на " + data.as_of;
      if (data.note) summary += " · " + data.note;
      msg.textContent = summary;
    };
    await refreshPricingLastApply("ozon");
    renderPricingCostWarn(data);
    updateSummary(rows);
    pagedTable($("#pricingTable"), colViewHeaders("pricing", ozPricingHeaders), rows, null, null, colViewPinKeys("pricing"), {
      footersFn: pricingFooters,
      emptyText: pricingEmptyText(rows, hiddenPassive, hidePassive,
        artsEmptyReason(qRaw, data.articles)),
      onFilter: (visible) => { _pricingRows = visible; updateSummary(visible); refreshApplyButton(); },
    });
    await renderPricingHistory();
    refreshApplyButton();
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function applyPricing() {
  if (pricingMpCurrent() === "oz") return applyPricingOzon();
  const msg = statusEl();
  await buildPricingSettings();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  // Отправляем ровно то, что видно в таблице: _pricingRows уже отфильтрован
  // по строке поиска, фильтрам колонок, «С нулевыми товарами» и «Скрыть держать/пропустить» — сервер НЕ пересчитывает.
  // Строки в кулдауне не отправляем: сервер их всё равно пропустит (T-64).
  // Исключённые чекбоксом строки не уходят в WB ни при каком applying.
  const toApply = _pricingRows.filter(pricingCanApply);
  const excluded = pricingExcludedCount(_pricingRows);
  const lowers = toApply.filter((r) => r.action === "LOWER");
  const halve = toApply.filter((r) => r.action === "HALVE");
  const parts = [];
  if (lowers.length) {
    const list = lowers.slice(0, 5).map((r) => r.article).join(", ") + (lowers.length > 5 ? "…" : "");
    parts.push("снизить цену у " + lowers.length + " артикулов (" + list + ")");
  }
  if (halve.length) parts.push("разделить скидку пополам у " + halve.length + " мёртвых");
  const confirmText = parts.length
    ? "Применить к видимым в таблице товарам?\n• " + parts.join("\n• ")
    : "У видимых товаров нет рекомендаций на изменение — применить всё равно?";
  const oldMode = pricingModeCurrent === "old";
  const exclNote = excluded ? "\n• исключено чекбоксом (не отправляется): " + fmt(excluded) : "";
  const shifted = pricingShiftCount(toApply);
  const manual = toApply.filter((r) => r.delta_shift && r._shiftBase &&
    r._shiftBase.target == null).length;
  const shiftNote = shifted ? "\n• с ручным сдвигом дельты: " + fmt(shifted) +
    " (в WB уйдёт уже скорректированная скидка; WB принимает целые %)" +
    (manual ? "\n• из них включено вручную из «держать»/пропуска: " + fmt(manual) +
      " — проверьте пол цены безубыточности" : "") : "";
  const finalConfirm = (oldMode ? "ВНИМАНИЕ — включена старая модель расчёта (не рекомендуется)!\n\n" : "") +
    confirmText + exclNote + shiftNote;
  if (!confirm(finalConfirm)) return;
  if (!toApply.length) {
    const cd = _pricingRows.filter((r) => r.status === "skipped_cooldown").length;
    msg.textContent = excluded
      ? "Нет товаров для применения: " + fmt(excluded) +
        " исключено чекбоксом" + (cd ? ", ещё " + fmt(cd) + " в кулдауне" : "")
      : cd
      ? "Нет видимых товаров для применения: " + fmt(cd) + " строк в кулдауне " +
        "после предыдущего изменения цены (настраивается в параметрах автопилота)"
      : "Нет видимых товаров для применения";
    return;
  }
  msg.textContent = "Отправляю скидки в WB API…";
  try {
    const body = Object.assign({}, s, { ui_rows: toApply });
    const resp = await fetch("/api/pricing/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error((j.detail || resp.status) || "WB API не принял изменения");
    msg.textContent = j.note || ("Применено: " + (j.applied || []).length + " артикулов");
    await renderPricing(false, j.note || "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

// Автопилот Ozon: применяет цены витрины через /v1/product/import/prices по
// видимым в таблице строкам (RAISE/LOWER).
async function applyPricingOzon() {
  const msg = statusEl();
  await buildPricingSettings();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  const toApply = _pricingRows.filter(pricingApplyable);
  if (!toApply.length) {
    const cd = _pricingRows.filter((r) => r.status === "skipped_cooldown").length;
    msg.textContent = cd
      ? "Нет видимых товаров Ozon для применения: " + fmt(cd) + " строк в кулдауне " +
        "после предыдущего изменения цены (настраивается в параметрах автопилота)"
      : "Нет видимых товаров Ozon для применения";
    return;
  }
  const lowers = toApply.filter((r) => r.action === "LOWER");
  const raises = toApply.filter((r) => r.action === "RAISE");
  const parts = [];
  if (raises.length) parts.push("поднять цену у " + raises.length + " товаров");
  if (lowers.length) parts.push("снизить цену у " + lowers.length + " товаров");
  if (!confirm("Применить цены витрины Ozon для " + toApply.length + " видимых товаров?\n• " + parts.join("\n• ") +
      "\n\nЦена меняется напрямую через Ozon API.")) return;
  const btn = $("#pricingApply");
  const prev = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Отправляю…"; }
  msg.textContent = "Отправляю цены в Ozon API…";
  try {
    const body = Object.assign({}, s, { ui_rows: toApply });
    const resp = await fetch("/api/pricing-ozon/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error((j.detail || resp.status) || "Ozon API не принял изменения");
    msg.textContent = j.note || ("Ozon: применено " + (j.applied || []).length + " артикулов");
    await renderPricing(false, j.note || "");
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prev; }
  }
}

// T-33: минимальные (безубыточные) цены в WB — только видимые строки ниже пола.
async function applyMinPrices() {
  if (pricingMpCurrent() === "oz") return applyMinPricesOzon();
  const msg = statusEl();
  await buildPricingSettings();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  const rows = pricingWbRows(_pricingRows).filter((r) =>
    r.floor_price != null && r.current_vis != null &&
    Number(r.floor_price) > 0 && Number(r.current_vis) < Number(r.floor_price));
  if (!rows.length) {
    msg.textContent = "Нет видимых товаров с ценой ниже безубыточного минимума";
    return;
  }
  const list = rows.slice(0, 5).map((r) => r.article).join(", ") + (rows.length > 5 ? "…" : "");
  // T-82: пол теперь считается и по средним связки (не только по собственной
  // unit-экономике). Такие строки тоже уходят в WB — показываем их число, чтобы
  // решение было осознанным.
  const estCount = rows.filter((r) => r.floor_source && r.floor_source !== "unit_econ").length;
  const estNote = estCount
    ? "\nИз них с оценённым полом (средние связки): " + estCount + "."
    : "";
  if (!confirm("Отправить в WB минимальные (безубыточные) цены для " + rows.length + " видимых товаров?\n(" +
      list + ")" + estNote + "\n\nБазовая цена будет поднята до пола, скидка обнулена.")) return;
  const btn = $("#pricingMinPrices");
  const prev = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Отправляю…"; }
  msg.textContent = "Отправляю минимальные цены в WB API…";
  try {
    const body = Object.assign({}, s, { ui_rows: rows });
    const resp = await fetch("/api/pricing/apply-min", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error((j.detail || resp.status) || "WB API не принял изменения");
    msg.textContent = j.note || ("Минимальные цены отправлены: " + (j.applied || []).length + " артикулов");
    await renderPricing(false);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prev; }
  }
}

// Ozon: минимальные (безубыточные) цены — поднять витрину до пола безубытка.
async function applyMinPricesOzon() {
  const msg = statusEl();
  await buildPricingSettings();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  const rows = _pricingRows.filter((r) =>
    r.floor_price != null && r.price != null &&
    Number(r.floor_price) > 0 && Number(r.price) < Number(r.floor_price));
  if (!rows.length) {
    msg.textContent = "Нет видимых товаров Ozon с ценой ниже безубыточного минимума";
    return;
  }
  const list = rows.slice(0, 5).map((r) => r.article).join(", ") + (rows.length > 5 ? "…" : "");
  if (!confirm("Поднять цены витрины Ozon до безубыточного минимума для " + rows.length + " видимых товаров?\n(" +
      list + ")")) return;
  const btn = $("#pricingMinPrices");
  const prev = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Отправляю…"; }
  msg.textContent = "Отправляю минимальные цены в Ozon API…";
  try {
    const body = Object.assign({}, s, { ui_rows: rows });
    const resp = await fetch("/api/pricing-ozon/apply-min", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error((j.detail || resp.status) || "Ozon API не принял изменения");
    msg.textContent = j.note || ("Ozon: минимальные цены отправлены: " + (j.applied || []).length + " артикулов");
    await renderPricing(false);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prev; }
  }
}

// Календарь акций WB → wb_promotions, затем пересчёт рекомендаций.
async function refreshPricingPromos() {
  const msg = statusEl();
  if (pricingMpCurrent() === "oz") {
    msg.textContent = "Акции WB не применяются к автопилоту Ozon";
    return;
  }
  const btn = $("#pricingPromoRefresh");
  const prev = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Обновляю акции…"; }
  msg.textContent = "Загружаю календарь акций WB…";
  try {
    const resp = await fetch("/api/promo/refresh", { method: "POST" });
    const j = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error((j.detail || resp.status) || "не удалось обновить акции");
    msg.textContent = "Акции WB: " + fmt(j.count || 0) + " записей"
      + (j.window ? " (" + j.window + ")" : "") + " — пересчитываю…";
    await renderPricing(false);
    msg.textContent = "Акции WB обновлены: " + fmt(j.count || 0) + " записей";
  } catch (err) {
    msg.textContent = "Ошибка обновления акций: " + err.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prev || "Обновить акции WB"; }
  }
}

async function exportPricing() {
  await buildPricingSettings();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  const cp = colViewParam("pricing").replace(/^cols=/, "");
  if (cp) s.cols = cp;
  // Выгрузка повторяет таблицу: тот же список «Артикулы ▾» (T-69).
  const artsParam = pricingArtsMenu.param();
  if (artsParam) s.articles = artsParam;
  const oz = pricingMpCurrent() === "oz";
  const msg = statusEl();
  msg.textContent = "Формирую Excel…";
  try {
    const resp = await fetch(oz ? "/api/pricing-ozon/export" : "/api/pricing/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(s),
    });
    if (!resp.ok) {
      let detail = "";
      try {
        const j = await resp.json();
        detail = j.detail || "";
      } catch (e) { /* не Json */ }
      throw new Error(resp.status + " " + detail);
    }
    const blob = await resp.blob();
    const count = resp.headers.get("X-Count");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filenameFromDisposition(resp.headers.get("Content-Disposition")) || (oz ? "pricing_ozon.xlsx" : "pricing.xlsx");
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
    msg.textContent = "Excel сохранён: строк " + (count == null ? "—" : count);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

function yandexStamp() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + "-" + pad(now.getHours()) + pad(now.getMinutes());
}
async function uploadBlobToYandex(blob, name, msg) {
  const fd = new FormData();
  fd.append("file", blob, name);
  msg.textContent = "Загружаю на Яндекс.Диск (" + name + ")…";
  const up = await fetch("/api/yandex/upload", { method: "POST", body: fd });
  const j = await up.json();
  if (!up.ok) throw new Error(j.detail || up.status);
  msg.textContent = "На Яндекс.Диске: " + (j.folder || "") + "/" + j.name;
}

async function uploadMarginFunnelToDisk() {
  const msg = statusEl();
  const url = $("#exportMarginFunnel") ? $("#exportMarginFunnel").href : "";
  if (!url || !msg) return;
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const f = filters();
    const name = "margin_funnel_" + (f.date_from || "na") + "_" + (f.date_to || "na") + "_" + yandexStamp() + ".xlsx";
    await uploadBlobToYandex(blob, name, msg);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadMarginDetailToDisk() {
  const msg = statusEl();
  const url = $("#exportMarginDetail") ? $("#exportMarginDetail").dataset.url : "";
  if (!url || !msg) return;
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const f = filters();
    const name = "margin_detail_" + (f.date_from || "na") + "_" + (f.date_to || "na") + "_" + yandexStamp() + ".xlsx";
    await uploadBlobToYandex(blob, name, msg);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadMarginOzonDetailToDisk() {
  const msg = statusEl();
  const url = $("#exportMarginOzonDetail") ? $("#exportMarginOzonDetail").dataset.url : "";
  if (!url || !msg) return;
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(resp.status + " " + (await resp.text()));
    const blob = await resp.blob();
    const f = filters();
    const name = "margin_ozon_detail_" + (f.date_from || "na") + "_" + (f.date_to || "na") + "_" + yandexStamp() + ".xlsx";
    await uploadBlobToYandex(blob, name, msg);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

async function uploadPricingToDisk() {
  await buildPricingSettings();
  const s = pricingWithDates(collectPricingSettings());
  const showZeroEl = $("#pricingShowZero");
  if (showZeroEl) s.show_zero = showZeroEl.checked;
  const cp = colViewParam("pricing").replace(/^cols=/, "");
  if (cp) s.cols = cp;
  // Файл на диске — та же выборка, что в таблице (T-69).
  const artsParam = pricingArtsMenu.param();
  if (artsParam) s.articles = artsParam;
  const oz = pricingMpCurrent() === "oz";
  const msg = statusEl();
  msg.textContent = "Формирую файл…";
  try {
    const resp = await fetch(oz ? "/api/pricing-ozon/export" : "/api/pricing/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(s),
    });
    if (!resp.ok) {
      let detail = "";
      try {
        const j = await resp.json();
        detail = j.detail || "";
      } catch (e) { /* не Json */ }
      throw new Error(resp.status + " " + detail);
    }
    const blob = await resp.blob();
    const name = (oz ? "pricing_ozon_" : "pricing_") + yandexStamp() + ".xlsx";
    await uploadBlobToYandex(blob, name, msg);
  } catch (err) {
    msg.textContent = "Ошибка: " + err.message;
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  await loadColViews();
  initAllMenuSelects();
  initDates();
  initStatusWatch();
  initWriteDb();
  initOzBySize();
  initHelp();
  initTipFlip();
  initHeaderTip();
  initYandexTab();
  initAutomationTabs();
  initTableHover();
  initSearchTips();
  await loadCabinets();
  initBatchMenu();
  if (localStorage.getItem("cab-auto-refresh") === "1") {
    setTimeout(() => autoRefreshAtStart(), 300);
  }
  updateCrumb("dashboard");

  const menuBtn = $("#menuBtn");
  const navLinks = $("#navLinks");
  const closeNav = () => { if (navLinks) navLinks.classList.remove("open"); };
  if (menuBtn && navLinks) {
    menuBtn.addEventListener("click", () => navLinks.classList.toggle("open"));
  }
  const brand = $(".brand");
  if (brand) {
    brand.addEventListener("click", () => {
      openTab("dashboard");
      if (navLinks) navLinks.classList.remove("open");
    });
  }
  document.querySelectorAll(".dropdown").forEach((dropdown) => {
    const dropBtn = dropdown.querySelector(".dropbtn");
    if (!dropBtn) return;
    dropBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const wasOpen = dropdown.classList.contains("open");
      document.querySelectorAll(".dropdown").forEach((d) => d.classList.remove("open"));
      if (!wasOpen) dropdown.classList.add("open");
    });
  });
  document.addEventListener("click", () => {
    document.querySelectorAll(".dropdown").forEach((d) => d.classList.remove("open"));
  });
  document.querySelectorAll(".nav-link").forEach((link) => {
    link.addEventListener("click", (e) => {
      if (!link.dataset.tab) return;
      e.preventDefault();
      if (navLinks) navLinks.classList.remove("open");
      openTab(link.dataset.tab, link);
    });
  });
  document.querySelectorAll(".wb-dl").forEach((btn) => {
    const api = btn.dataset.api || "wb";
    const tag = api === "ozon" ? "oz" : "wb";
    const kind = btn.dataset.kind;
    btn.addEventListener("click", () => busyRun(() => apiDownload(api, kind, "#headerMsg")));
    const yd = document.createElement("button");
    yd.type = "button";
    yd.className = "btn";
    yd.textContent = "Загрузить на диск";
    yd.title = "Заливает свежий Excel-отчёт в настроенную папку на Яндекс.Диске";
    yd.addEventListener("click", () => busyRun(() => apiUploadDisk(api, kind, "#headerMsg")));
    btn.parentNode.insertBefore(yd, btn.nextSibling);
    if (api !== "wb") return;
    const upd = document.createElement("button");
    upd.type = "button";
    upd.className = "btn";
    upd.textContent = "Обновить базу";
    upd.title = "Тянет данные из WB API и пишет в БД, файл не скачивается";
    upd.addEventListener("click", () => busyRun(() => apiDownload(api, kind, "#headerMsg", true)));
    btn.parentNode.insertBefore(upd, yd.nextSibling);
    btn.title = "Тянет данные из WB API → пишет в БД (если «в БД») → скачивает Excel";
  });
  const btnExportWbDetail = document.getElementById("btnExportWbDetail");
  if (btnExportWbDetail) btnExportWbDetail.addEventListener("click", () => busyRun(downloadWbDetailExcel));
  const btnDiskWbDetail = document.getElementById("btnDiskWbDetail");
  if (btnDiskWbDetail) btnDiskWbDetail.addEventListener("click", () => busyRun(uploadWbDetailToDisk));
  const btnExportOzDetail = document.getElementById("btnExportOzDetail");
  if (btnExportOzDetail) btnExportOzDetail.addEventListener("click", () => busyRun(downloadOzDetailExcel));
  const btnDiskOzDetail = document.getElementById("btnDiskOzDetail");
  if (btnDiskOzDetail) btnDiskOzDetail.addEventListener("click", () => busyRun(uploadOzDetailToDisk));
  onTabChange("ozDetailRaw", "oz-detail", () => {
    syncOzBySizeDisabled();
    loadTab("oz-detail");
  });
  const btnExportOzPlacement = document.getElementById("btnExportOzPlacement");
  if (btnExportOzPlacement) btnExportOzPlacement.addEventListener("click", () => busyRun(downloadOzPlacementExcel));
  const btnDiskOzPlacement = document.getElementById("btnDiskOzPlacement");
  if (btnDiskOzPlacement) btnDiskOzPlacement.addEventListener("click", () => busyRun(uploadOzPlacementToDisk));
  const btnOzPlacementPull = document.getElementById("btnOzPlacementPull");
  if (btnOzPlacementPull) btnOzPlacementPull.addEventListener("click", () => busyRun(() => {
    const spec = apiPullByTab["oz-placement"];
    if (!spec) return Promise.resolve();
    return apiDownload(spec[0], spec[1], spec[2], true);
  }));
  onTabChange("ozPlacementRaw", "oz-placement", () => {
    syncOzBySizeDisabled();
    loadTab("oz-placement");
  });
  onTabInput("ozPlacementLike", "oz-placement");
  const btnOzAccrualPull = document.getElementById("btnOzAccrualPull");
  if (btnOzAccrualPull) btnOzAccrualPull.addEventListener("click", () => busyRun(() => {
    const spec = apiPullByTab["oz-accrual"];
    if (!spec) return Promise.resolve();
    return apiDownload(spec[0], spec[1], spec[2], true);
  }));
  const btnExportOzAccrual = document.getElementById("btnExportOzAccrual");
  if (btnExportOzAccrual) btnExportOzAccrual.addEventListener("click", () => busyRun(downloadOzAccrualExcel));
  [["wb-cards", "Cards"], ["wb-stock", "Stock"], ["wb-funnel", "Funnel"], ["wb-sales", "Sales"], ["wb-prices", "Prices"], ["wb-storage", "Storage"]].forEach(([tab, pfx]) => {
    const ex = document.getElementById("btnExportWb" + pfx);
    if (ex) ex.addEventListener("click", () => busyRun(() => { currentTab = tab; return downloadViewExcel(); }));
    const ds = document.getElementById("btnDiskWb" + pfx);
    if (ds) ds.addEventListener("click", () => busyRun(() => { currentTab = tab; return uploadViewToDisk(); }));
  });
  [["oz-cards", "OzCards"], ["oz-stock", "OzStock"], ["oz-prices", "OzPrices"], ["oz-realization", "OzReal"]].forEach(([tab, pfx]) => {
    const ex = document.getElementById("btnExport" + pfx);
    if (ex) ex.addEventListener("click", () => busyRun(() => { currentTab = tab; return downloadViewExcel(); }));
    const ds = document.getElementById("btnDisk" + pfx);
    if (ds) ds.addEventListener("click", () => busyRun(() => { currentTab = tab; return uploadViewToDisk(); }));
  });

  const apiPullByTab = {
    "wb-cards": ["wb", "cards", "#headerMsg"],
    "wb-stock": ["wb", "stock", "#headerMsg"],
    "wb-funnel": ["wb", "funnel", "#headerMsg"],
    "wb-sales": ["wb", "sales", "#headerMsg"],
    "wb-prices": ["wb", "prices", "#headerMsg"],
    "wb-storage": ["wb", "storage", "#headerMsg"],
    "wb-detail": ["wb", "detail", "#headerMsg"],
    "oz-cards": ["ozon", "cards", "#headerMsg"],
    "oz-stock": ["ozon", "stock", "#headerMsg"],
    "oz-prices": ["ozon", "prices", "#headerMsg"],
    "oz-realization": ["ozon", "realization", "#headerMsg"],
    "oz-detail": ["ozon", "detail", "#headerMsg"],
    "oz-placement": ["ozon", "placement", "#headerMsg"],
    "oz-accrual": ["ozon", "accrual", "#headerMsg"],
    "oz-cashflow": ["ozon", "cashflow", "#headerMsg"],
    "products": ["products", "refresh", "#headerMsg"],
  };
  const btnUpdateWbDetail = document.getElementById("btnUpdateWbDetail");
  if (btnUpdateWbDetail) btnUpdateWbDetail.addEventListener("click", () => busyRun(() => {
    const spec = apiPullByTab[currentTab];
    if (!spec) return Promise.resolve();
    return apiDownload(spec[0], spec[1], spec[2], true);
  }));
  const btnWbGapsCheck = document.getElementById("wbGapsCheck");
  if (btnWbGapsCheck) btnWbGapsCheck.addEventListener("click", () => checkWbDetailGaps());
  const btnWbGapsDownload = document.getElementById("wbGapsDownload");
  if (btnWbGapsDownload) btnWbGapsDownload.addEventListener("click", () => downloadMissingWbDetail());
  const funnelExp = document.getElementById("wbFunnelExpanded");
  if (funnelExp) funnelExp.addEventListener("change", () => loadTab("wb-funnel"));
  $("#btnApply").addEventListener("click", () => loadTab(currentTab));

  const dashMp = $("#dashMarketplace");
  if (dashMp) dashMp.addEventListener("change", () => loadTab("dashboard"));
  const dashCmp = $("#dashCompare");
  if (dashCmp) dashCmp.addEventListener("change", () => loadTab("dashboard"));
  ["dashFrom", "dashTo"].forEach((id) => {
    const el = $("#" + id);
    if (el) el.addEventListener("change", () => loadTab("dashboard"));
  });
  initDatePreset("fPreset", "fFrom", "fTo", () => loadTab(currentTab));
  initDatePreset("dashPreset", "dashFrom", "dashTo", () => loadTab("dashboard"));
  document.addEventListener("click", (ev) => {
    const title = ev.target.closest(".dash-sec-title");
    if (title) {
      // Название секции выделяют, чтобы скопировать — не сворачиваем.
      if (textSelected()) return;
      const sec = title.closest("[data-csec]");
      if (sec) toggleDashSection(sec);
    }
  });
  ["chartMetric", "chartGran", "chartType"].forEach((id) => {
    const el = $("#" + id);
    if (el) el.addEventListener("change", repaintDashCharts);
  });
  const chartDim = $("#chartADim");
  if (chartDim) chartDim.addEventListener("change", () => loadTab("dashboard"));
  const chartMetric = $("#chartAMetric");
  if (chartMetric) chartMetric.addEventListener("change", repaintDashCharts);
  initDashCollapse();
  initDashDrag();
  initDashTabs();
  initDashGroupBy();
  initDashViewMenu();
  const cabBtn = $("#cabBtn");
  if (cabBtn) cabBtn.addEventListener("click", (e) => { e.stopPropagation(); openCabinets(); });
  const cabClose = $("#cabDrawerClose");
  if (cabClose) cabClose.addEventListener("click", closeCabinets);
  const cabOverlay = $("#cabDrawerOverlay");
  if (cabOverlay) cabOverlay.addEventListener("click", closeCabinets);
  const cabEdClose = $("#cabEditorClose");
  if (cabEdClose) cabEdClose.addEventListener("click", closeCabEditor);
  const cabEdSave = $("#cabEditorSave");
  if (cabEdSave) cabEdSave.addEventListener("click", saveCabEditor);
  const cabEdFields = $("#cabEditorFields");
  if (cabEdFields) cabEdFields.addEventListener("click", (e) => {
    const b = e.target.closest("[data-clear]");
    if (!b) return;
    e.preventDefault();
    const key = b.dataset.clear;
    const inp = Array.from(cabEdFields.querySelectorAll("input[data-cred]"))
      .find((x) => x.dataset.cred === key);
    if (inp) {
      inp.value = "";
      inp.dataset.cleared = "1";
      inp.placeholder = "будет удалено после «Сохранить»";
    }
    b.disabled = true;
  });
  const cabList = $("#cabList");
  if (cabList) cabList.addEventListener("click", (e) => {
    // Клик по плашке/чекбоксу сравнения не должен выбирать кабинет (target
    // бывает LABEL — раньше он проваливался в ветку [data-cab] и переключал
    // связку, закрывая дровер). Само сравнение ловим на change ниже.
    if (e.target.closest(".cab-compare")) return;
    // Шестерёнка «Ключи и настройки связки» сидит внутри .cab-item[data-cab]:
    // без отдельной ветки клик проваливался в выбор связки и закрывал дровер.
    const eb = e.target.closest("[data-cab-edit]");
    if (eb) {
      e.stopPropagation();
      e.preventDefault();
      openCabEditor(parseInt(eb.dataset.cabEdit, 10));
      return;
    }
    const rb = e.target.closest("[data-refresh]");
    if (rb) { e.stopPropagation(); refreshCabinetById(parseInt(rb.dataset.refresh, 10)); return; }
    const item = e.target.closest("[data-cab]");
    if (item) selectCabinet(parseInt(item.dataset.cab, 10));
  });
  if (cabList) cabList.addEventListener("change", (e) => {
    const input = e.target.closest ? e.target.closest("input[data-compare]") : null;
    if (!input) return;
    e.stopPropagation();
    cabToggleCompareLink(parseInt(input.dataset.compare, 10), input.checked);
    if (["dashboard", "margin-funnel", "margin-detail", "margin-ozon-detail"].indexOf(currentTab) !== -1) {
      loadTab(currentTab);
    }
  });
  const cabAuto = $("#cabAutoRefresh");
  if (cabAuto) {
    cabAuto.checked = localStorage.getItem("cab-auto-refresh") === "1";
    cabAuto.addEventListener("change", () =>
      localStorage.setItem("cab-auto-refresh", cabAuto.checked ? "1" : "0"));
  }
  const cabCmp = $("#cabCompare");
  if (cabCmp) {
    cabCmp.checked = cabCompareOn();
    cabCmp.addEventListener("change", () => {
      localStorage.setItem(CAB_COMPARE_KEY, cabCmp.checked ? "1" : "0");
      renderCabinets();
      if (["dashboard", "margin-funnel", "margin-detail", "margin-ozon-detail"].indexOf(currentTab) !== -1) {
        loadTab(currentTab);
      }
    });
  }
  const cabMain = $("#cabMainSelect");
  if (cabMain) cabMain.addEventListener("change", async () => {
    const id = cabMain.value ? Number(cabMain.value) : null;
    try {
      const res = await apiPost("/cabinet/main", { id });
      cabState.main = res.main;
      if (cabState.user) cabState.user.main_cabinet_id = res.main;
      if (currentTab === "pricing") loadTab("pricing");
    } catch (err) {
      alert(apiErrorMessage(err));
      fillMainCabinet();
    }
  });
  const cabHide = $("#cabHideNoKeys");
  if (cabHide) {
    cabHide.checked = cabHideNoKeys();
    cabHide.addEventListener("change", () => {
      localStorage.setItem("cab-hide-nokeys", cabHide.checked ? "1" : "0");
      renderCabinets();
    });
  }
  const cabSyncPricing = $("#cabSyncPricing");
  if (cabSyncPricing) {
    cabSyncPricing.checked = cabSyncPricingOn();
    cabSyncPricing.addEventListener("change", () => {
      setCabSyncPricingOn(cabSyncPricing.checked);
    });
  }
  const cabCopyPricing = $("#cabCopyPricing");
  if (cabCopyPricing) cabCopyPricing.addEventListener("click", () => copyPricingSettingsAll());
  const cabSizeRefresh = $("#cabSizeRefresh");
  if (cabSizeRefresh) cabSizeRefresh.addEventListener("click", () => loadSystemSize(true));
  initCabStorage();
  $("#refreshStart").addEventListener("click", () => {
    if (refreshAllMode) startRefreshAll();
    else startRefreshJob();
  });
  $("#refreshClose").addEventListener("click", () => {
    $("#refreshModal").classList.add("hidden");
    if (refreshPoll) { clearInterval(refreshPoll); refreshPoll = null; }
  });
  $("#refreshModal").addEventListener("click", (e) => {
    if (e.target.id === "refreshModal") $("#refreshModal").classList.add("hidden");
  });
  const refreshBadge = $("#refreshBadge");
  if (refreshBadge) refreshBadge.addEventListener("click", showRefreshModal);
  [["marginFunnelLike", "margin-funnel"], ["marginDetailLike", "margin-detail"], ["marginOzonDetailLike", "margin-ozon-detail"]]
    .forEach(([id, tab]) => onTabInput(id, tab));
  initCompareMenus();
  ["replenishWindow", "replenishTarget", "replenishSort", "replenishShowInactive", "replenishView",
   "replenishHideZeroSizes", "replenishWish", "replenishWishStep"]
    .forEach((id) => onTabChange(id, "replenish"));
  onTabChange("replenishCabinet", "replenish", () => {
    syncReplenishView();
    loadTab("replenish");
  });
  onTabInput("replenishLike", "replenish");
  onTabInput("wbFunnelLike", "wb-funnel");
  onTabInput("wbStockLike", "wb-stock");
  onTabChange("wbStockAgg", "wb-stock");
  onTabChange("wbPriceAgg", "wb-prices");
  [["wbPricesLike", "wb-prices"], ["wbStorageLike", "wb-storage"]]
    .forEach(([id, tab]) => onTabInput(id, tab));
  [["wbSalesLike", "wb-sales"], ["wbDetailLike", "wb-detail"]]
    .forEach(([id, tab]) => onTabInput(id, tab));
  onTabInput("ozDetailLike", "oz-detail");
  [["ozStockLike", "oz-stock"], ["ozPricesLike", "oz-prices"], ["ozRealLike", "oz-realization"]]
    .forEach(([id, tab]) => onTabInput(id, tab));
  onTabChange("ozStockAgg", "oz-stock");
  onTabChange("ozPriceAgg", "oz-prices");
  $("#oursImport").addEventListener("click", () => uploadFile("/import/custom-stock", $("#oursFile"), "#headerMsg", "products"));
  onTabInput("productsLike", "products");
  onTabChange("productsSizes", "products");
  onTabChange("productsStocks", "products");
  const productsOverwriteEl = $("#productsOverwrite");
  if (productsOverwriteEl) {
    productsOverwriteEl.addEventListener("change", () => {
      const msg = statusEl();
      if (msg) msg.textContent = "Перезапись: " + (productsOverwriteEl.checked ? "включена" : "выключена");
    });
  }
  const exportProductsBtn = $("#btnExportProducts");
  if (exportProductsBtn) exportProductsBtn.addEventListener("click", () => busyRun(downloadProductsExcel));
  const diskProductsBtn = $("#btnDiskProducts");
  if (diskProductsBtn) diskProductsBtn.addEventListener("click", () => busyRun(uploadProductsToDisk));
  const priceProductsBtn = $("#btnPriceProducts");
  if (priceProductsBtn) {
    priceProductsBtn.addEventListener("click", () => {
      const panel = $("#productsPricePanel");
      if (!panel) return;
      if (panel.classList.contains("hidden")) {
        busyRun(buildProductsPricePanel);
        panel.classList.remove("hidden");
      } else {
        panel.classList.add("hidden");
      }
    });
  }
  const productsPreviewBtn = $("#productsPreview");
  if (productsPreviewBtn) productsPreviewBtn.addEventListener("click", () => busyRun(previewProductsPrices));
  const productsApplyPriceBtn = $("#productsApplyPrice");
  if (productsApplyPriceBtn) productsApplyPriceBtn.addEventListener("click", () => busyRun(sendProductsPrices));
  const productsPriceClose = $("#productsPriceClose");
  if (productsPriceClose) {
    productsPriceClose.addEventListener("click", () => {
      const panel = $("#productsPricePanel");
      if (panel) panel.classList.add("hidden");
    });
  }
  // ── «Наш склад»: импорт/экспорт/диск (контрагенты, приходы, отправки) ──
  $("#whCpImport").addEventListener("click", () => uploadFile("/warehouse/import/counterparties", $("#whCpFile"), "#headerMsg", "wh-cp"));
  $("#whRImport").addEventListener("click", () => uploadFile("/warehouse/import/docs?type=receipt", $("#whRFile"), "#headerMsg", "wh-receipt"));
  $("#whSImport").addEventListener("click", () => uploadFile("/warehouse/import/docs?type=shipment", $("#whSFile"), "#headerMsg", "wh-shipment"));
  wireWhDisk("#whCpToDisk", { kind: "counterparties" }, "#headerMsg", "wh-cp", false);
  wireWhDisk("#whCpFromDisk", { type: "counterparties" }, "#headerMsg", "wh-cp", true);
  wireWhDisk("#whRToDisk", { kind: "docs-list", type: "receipt" }, "#headerMsg", "wh-receipt", false);
  wireWhDisk("#whRFromDisk", { type: "receipt" }, "#headerMsg", "wh-receipt", true);
  wireWhDisk("#whSFromDisk", { type: "shipment" }, "#headerMsg", "wh-shipment", true);
  // «На диск» в отправках выгружает текущий режим (документы/товары/сводку),
  // а не всегда полный список строк, — поэтому свой обработчик, не wireWhDisk.
  const whSToDisk = $("#whSToDisk");
  if (whSToDisk) whSToDisk.addEventListener("click", () => busyRun(uploadWhShipToDisk));
  const whSExport = $("#whSExport");
  if (whSExport) whSExport.addEventListener("click", () => busyRun(downloadWhShipExcel));
  // Переключатель режимов: кнопки-сегменты в тулбаре.
  document.querySelectorAll("[data-wh-ship-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const v = btn.dataset.whShipView;
      if (!v) return;
      localStorage.setItem(WH_SHIP_VIEW_KEY, v);
      syncWhShipUi();
      buildColViewMenu("wh-shipment");
      if (currentTab === "wh-shipment") renderWhShipments();
    });
  });
  const whShipCollapseEl = $("#whShipCollapse");
  if (whShipCollapseEl) {
    whShipCollapseEl.addEventListener("change", () => {
      localStorage.setItem(WH_SHIP_COLLAPSE_KEY, whShipCollapseEl.checked ? "1" : "0");
      syncWhShipUi();
      buildColViewMenu("wh-shipment");
      if (currentTab === "wh-shipment") renderWhShipments();
    });
  }
  initWhShipCabsMenu();
  initToolbarDrop("whSFile", "whSDrop", "«Загрузить отправку»");
  initToolbarDrop("whRFile", "whRDrop", "«Загрузить приход»");
  initToolbarDrop("whCpFile", "whCpDrop", "«Загрузить контрагентов»");
  onTabInput("whSLike", "wh-shipment", null, 350);
  const whSFromPaths = $("#whSFromPaths");
  if (whSFromPaths) whSFromPaths.addEventListener("click", () => busyRun(openWhPathsPanel));
  const whPathsCabinet = $("#whPathsCabinet");
  if (whPathsCabinet) whPathsCabinet.addEventListener("change", () => busyRun(whPathsCabinetChanged));
  const whPathsRoot = $("#whPathsRoot");
  if (whPathsRoot) whPathsRoot.addEventListener("change", () => busyRun(whPathsRootSelectChanged));
  const whPathsRootCustom = $("#whPathsRootCustom");
  if (whPathsRootCustom) whPathsRootCustom.addEventListener("change", () => busyRun(whPathsRootCustomChanged));
  const whPathsMode = $("#whPathsMode");
  if (whPathsMode) whPathsMode.addEventListener("change", whPathsModeChanged);
  const whPathsSave = $("#whPathsSave");
  if (whPathsSave) whPathsSave.addEventListener("click", () => busyRun(() => saveWhPathsSettings(false)));
  const whPathsScan = $("#whPathsScan");
  if (whPathsScan) whPathsScan.addEventListener("click", () => busyRun(scanWhPaths));
  const whPathsImport = $("#whPathsImport");
  if (whPathsImport) whPathsImport.addEventListener("click", () => busyRun(importAllWhPaths));
  const whPathsCancel = $("#whPathsCancel");
  if (whPathsCancel) whPathsCancel.addEventListener("click", () => {
    const panel = $("#whShipmentPathsPanel");
    if (panel) panel.classList.add("hidden");
  });
  const whPathsResults = $("#whPathsResultsTable");
  if (whPathsResults) whPathsResults.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-paths-idx]");
    if (!btn) return;
    busyRun(() => importWhPathsRow(Number(btn.dataset.pathsIdx)));
  });
  [["whRTable", "whRDetail"], ["whSTable", "whSDetail"]].forEach(([t, d]) => {
    const box = $("#" + t);
    const detail = $("#" + d);
    if (!box || !detail) return;
    box.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-doc-id]");
      if (!btn) return;
      detail.innerHTML = '<div class="empty">Загружаю…</div>';
      try {
        const data = await api("/warehouse/docs/" + btn.dataset.docId + "/items");
        pagedTable(detail, whDocItemHeaders, data.rows || [], whDocItemFooters(data.rows || []));
      } catch (err) {
        detail.innerHTML = '<div class="empty">Ошибка: ' + escapeHtml(err.message) + "</div>";
      }
    });
  });

  // T-116: кнопки «Честный знак» на приходах и в панели кодов.
  const whRTable = $("#whRTable");
  if (whRTable) whRTable.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-chz-doc-id]");
    if (btn) chzPrepare(Number(btn.dataset.chzDocId));
  });
  const chzImport = $("#whRCodesImport");
  if (chzImport) chzImport.addEventListener("click", () => busyRun(chzImportCodes));
  const chzPrintFree = $("#whRCodesPrint");
  if (chzPrintFree) chzPrintFree.addEventListener("click", () => busyRun(() => chzPrint(null)));
  const chzRefresh = $("#whRBatchesRefresh");
  if (chzRefresh) chzRefresh.addEventListener("click", () => busyRun(chzLoadBatches));
  const chzBatchBox = $("#whRBatches");
  if (chzBatchBox) chzBatchBox.addEventListener("click", (ev) => {
    const attach = ev.target.closest("[data-chz-attach]");
    if (attach) {
      busyRun(() => chzAttach(Number(attach.dataset.chzAttach)));
      return;
    }
    const print = ev.target.closest("[data-chz-print]");
    if (print) busyRun(() => chzPrint(Number(print.dataset.chzPrint)));
  });
  chzLoadBatches();

  initCardsUpload();
  initDetailUpload();
  initProductsUpload();
  initNetCostUpload();
  const pricingExport = $("#pricingExport");
  if (pricingExport) pricingExport.addEventListener("click", () => exportPricing());
  const pricingApply = $("#pricingApply");
  if (pricingApply) pricingApply.addEventListener("click", () => applyPricing());
  const pricingPromoRefresh = $("#pricingPromoRefresh");
  if (pricingPromoRefresh) pricingPromoRefresh.addEventListener("click", () => refreshPricingPromos());
  const pricingPriceRefresh = $("#pricingPriceRefresh");
  if (pricingPriceRefresh) pricingPriceRefresh.addEventListener("click", () => refreshPricingPrices());
  const pricingMinPrices = $("#pricingMinPrices");
  if (pricingMinPrices) pricingMinPrices.addEventListener("click", () => applyMinPrices());
  // T-81: кнопка в предупреждении «Товары без себестоимости» — фильтр строк по
  // каталогу. Заодно снимаем «Скрыть держать/пропустить»: такие товары обычно
  // именно в SKIP/HOLD, иначе фильтр показал бы пустую таблицу.
  const pricingCostOnlyBtn = $("#pricingCostOnly");
  if (pricingCostOnlyBtn) pricingCostOnlyBtn.addEventListener("click", () => {
    pricingCostOnly = !pricingCostOnly;
    if (pricingCostOnly) {
      const hide = $("#pricingHideSkip");
      if (hide && hide.checked) {
        hide.checked = false;
        localStorage.setItem("pricing_hide_skip", "0");
      }
    }
    if (currentTab === "pricing") renderPricing(false);
  });
  const pricingMpWbBtn = $("#pricingMpWb");
  if (pricingMpWbBtn) pricingMpWbBtn.addEventListener("click", () => {
    if (pricingMpCurrent() === "wb") return;
    setPricingMp("wb");
    syncPricingMpUi();
    if (currentTab === "pricing") renderPricing(false);
  });
  const pricingMpOzBtn = $("#pricingMpOz");
  if (pricingMpOzBtn) pricingMpOzBtn.addEventListener("click", () => {
    if (pricingMpCurrent() === "oz") return;
    setPricingMp("oz");
    syncPricingMpUi();
    if (currentTab === "pricing") renderPricing(false);
  });
  // Поиск по артикулу в «Автопилоте цен» сохраняется: пользователь фильтрует
  // несколько артикулов, правит дельту и возвращается к тому же фильтру позже.
  const pricingLikeEl = $("#pricingLike");
  if (pricingLikeEl) {
    try { pricingLikeEl.value = localStorage.getItem("pricing-like-filter") || ""; }
    catch (e) { /* приватный режим */ }
    pricingLikeEl.addEventListener("input", () => {
      try { localStorage.setItem("pricing-like-filter", pricingLikeEl.value || ""); }
      catch (e) { /* приватный режим */ }
    });
  }
  onTabInput("pricingLike", "pricing", () => renderPricing(false), 350);
  initPricingShowMenu();
  initPricingMinpromoMenu();
  initPricingLimitsMenu();
  initPricingSettingsMenu();
  const pricingSettingsBox = $("#pricingSettings");
  if (pricingSettingsBox) {
    // Автосохранение: любое изменение поля в форме сразу пишется в localStorage,
    // чтобы значения не терялись. Пересчёт — только «Обновить» в меню «Настройки».
    const autosave = debounceRun(() => {
      collectPricingSettings();
      const m = statusEl();
      if (m) m.textContent = "Настройки сохранены — примените их кнопкой «Обновить» в меню «Настройки»";
    }, 400);
    pricingSettingsBox.addEventListener("change", (ev) => {
      if (!ev.target.matches || !ev.target.matches("input[data-key]")) return;
      autosave();
    });
  }
  syncHeaderForTab(currentTab);
  for (const t of Object.keys(_COLVIEWS)) {
    if (!_VIEW_OVERRIDE[t]) initColViewMenu(t);
  }
  initReplenishPdfMenu();
  initReplenishExtraMenu();
  initMarginArtsMenu();
  ozMarginArtsMenu.init();
  funnelArtsMenu.init();
  wbDetailArtsMenu.init();
  ozDetailArtsMenu.init();
  pricingArtsMenu.init();
  replenishArtsMenu.init();
  packingArtsMenu.init();
  for (const m of [productArtsMenu, wbCardsArtsMenu, ozCardsArtsMenu,
                   wbStockArtsMenu, ozStockArtsMenu, wbFunnelArtsMenu,
                   wbSalesArtsMenu, ozRealArtsMenu, wbPricesArtsMenu,
                   ozPricesArtsMenu, wbStorageArtsMenu, ozPlacementArtsMenu,
                   ozAccrualArtsMenu, salesArtsMenu]) m.init();
  initPackingSettings();
  initReplenishWishMenu();
  const btnExportMarginDetail = $("#exportMarginDetail");
  if (btnExportMarginDetail) {
    btnExportMarginDetail.addEventListener("click", () => {
      const url = btnExportMarginDetail.dataset.url;
      if (url) window.open(url, "_blank");
    });
  }
  const btnExportMarginOzonDetail = $("#exportMarginOzonDetail");
  if (btnExportMarginOzonDetail) {
    btnExportMarginOzonDetail.addEventListener("click", () => {
      const url = btnExportMarginOzonDetail.dataset.url;
      if (url) window.open(url, "_blank");
    });
  }
  const uploadMarginFunnel = $("#uploadMarginFunnel");
  if (uploadMarginFunnel) uploadMarginFunnel.addEventListener("click", () => uploadMarginFunnelToDisk());
  const uploadMarginDetail = $("#uploadMarginDetail");
  if (uploadMarginDetail) uploadMarginDetail.addEventListener("click", () => uploadMarginDetailToDisk());
  const uploadMarginOzonDetail = $("#uploadMarginOzonDetail");
  if (uploadMarginOzonDetail) uploadMarginOzonDetail.addEventListener("click", () => uploadMarginOzonDetailToDisk());
  const pricingUpload = $("#pricingUpload");
  if (pricingUpload) pricingUpload.addEventListener("click", () => uploadPricingToDisk());
  initTicketsTab();
  const minSel = $("#dashXyzMinActive");
  if (minSel) {
    minSel.addEventListener("change", () => {
      renderDashXyz();
    });
  }
  initXyzDrill();
  loadTab(currentTab);
});

// ----------------------------------------------------- ABC/XYZ: раскрытие ячейки
// Клик по ячейке матрицы открывает модалку с артикулами этой ячейки и их
// вкладом; список можно скопировать в буфер обмена.
let _dashXyzData = null;
let _dashXyzRows = [];
let _dashXyzRowsDrill = [];

function initXyzDrill() {
  const modal = $("#xyzDrillModal");
  const close = $("#xyzDrillClose");
  const backdrop = $("#xyzDrillBackdrop");
  const copy = $("#xyzDrillCopy");
  if (close) close.addEventListener("click", () => { if (modal) modal.classList.add("hidden"); });
  if (backdrop) backdrop.addEventListener("click", () => { if (modal) modal.classList.add("hidden"); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && modal) modal.classList.add("hidden");
  });
  if (copy) {
    copy.addEventListener("click", async () => {
      const rows = _dashXyzRowsDrill || [];
      const arts = rows.map((r) => r.article).filter(Boolean).join("\n");
      const done = () => {
        copy.textContent = "Скопировано";
        setTimeout(() => { copy.textContent = "Скопировать артикулы"; }, 900);
      };
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(arts);
          done();
        } else {
          throw new Error("clipboard unavailable");
        }
      } catch (e) {
        const ta = document.createElement("textarea");
        ta.value = arts;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
        done();
      }
    });
  }
  // Клик по ячейке матрицы (делегирование — ячейки перерисовываются).
  const mx = $("#dashXyzMatrix");
  if (mx) {
    mx.addEventListener("click", (e) => {
      const td = e.target.closest ? e.target.closest("td.xyz-cell[data-abc]") : null;
      if (!td) return;
      // Выделяли цифры в ячейке — не открываем модалку.
      if (textSelected()) return;
      openXyzDrill(td.dataset.abc, td.dataset.xyz);
    });
  }
}

function openXyzDrill(abc, xyz) {
  const modal = $("#xyzDrillModal");
  const tbody = $("#xyzDrillTbody");
  const title = $("#xyzDrillTitle");
  const countEl = $("#xyzDrillCount");
  const revEl = $("#xyzDrillRev");
  const mEl = $("#xyzDrillMargin");
  const hintEl = $("#xyzDrillHint");
  if (!modal || !tbody) return;
  const rows = (_dashXyzRows || []).filter(
    (r) => (r.abc || "") === abc && (r.xyz_class || "") === xyz);
  rows.sort((a, b) => (b.revenue || 0) - (a.revenue || 0));
  _dashXyzRowsDrill = rows;
  if (title) {
    title.textContent = (abc || "") + " × " + (xyz === "NEW" ? "Новинка" : (xyz || ""));
  }
  tbody.innerHTML = "";
  let totalRev = 0, totalM = 0;
  rows.forEach((r) => { totalRev += r.revenue || 0; totalM += r.margin || 0; });
  rows.forEach((r) => {
    const share = totalRev ? (r.revenue || 0) / totalRev * 100 : 0;
    const tr = document.createElement("tr");
    tr.innerHTML = "<td>" + escapeHtml(r.article || "") + "</td>"
      + "<td>" + escapeHtml(r.name || "") + "</td>"
      + "<td>" + escapeHtml(r.abc || "") + "</td>"
      + "<td>" + escapeHtml(r.xyz_class || "") + "</td>"
      + '<td class="num">' + fmt(r.sells || 0) + "</td>"
      + '<td class="num">' + fmt(r.avg_month_qty || 0) + "</td>"
      + '<td class="num">' + fmtPct(r.cv_pct) + "</td>"
      + '<td class="num">' + fmt(r.active_months || 0) + "</td>"
      + '<td class="num">' + fmtMoney(r.revenue || 0) + "</td>"
      + '<td class="num">' + fmtMoney(r.margin || 0) + "</td>"
      + '<td class="num">' + share.toFixed(1) + " %</td>";
    tbody.appendChild(tr);
  });
  if (countEl) countEl.textContent = fmt(rows.length);
  if (revEl) revEl.textContent = fmtMoney(totalRev);
  if (mEl) mEl.textContent = fmtMoney(totalM);
  // В ячейке бывают артикулы без помесячного спроса (только возвраты) — их
  // в списке нет, показываем разницу, чтобы счётчики не расходились.
  if (hintEl) {
    const cell = ((_dashXyzData && _dashXyzData.matrix
      && _dashXyzData.matrix.cells) || []).find(
      (c) => c.abc === abc && c.xyz === xyz);
    const total = cell ? (cell.articles || 0) : rows.length;
    hintEl.textContent = total > rows.length
      ? "Показано " + rows.length + " из " + total
        + " артикулов ячейки: у остальных нет помесячного спроса (только возвраты). "
        + "Итоги ниже — по показанным строкам."
      : "";
  }
  modal.classList.remove("hidden");
}
// ── T-101: Упаковочный лист ──────────────────────────────────────────────
let packingDraft = null;

// Статус жил в отдельной зелёной строке над таблицей и затирал счётчик
// «Показано X из Y». Пишем в шапку через setStatus: он сохраняет суффикс
// пагинации, поэтому оба сообщения видны одновременно.
function packingMsg(text, isErr=false) {
  setStatus(text || "", { error: isErr });
}

function packingDefaultDates() {
  const iso = d => d.toISOString().slice(0, 10);
  const globalFrom = $("#fFrom")?.value || "";
  const globalTo = $("#fTo")?.value || iso(new Date());
  const to = globalTo;
  const from = globalFrom || iso(new Date(new Date(to).getTime() - 30 * 24 * 3600 * 1000));
  if ($("#packingFrom") && !$("#packingFrom").value) $("#packingFrom").value = from;
  if ($("#packingTo") && !$("#packingTo").value) $("#packingTo").value = to;
  updatePackingSettingsButton();
}

// Подпись кнопки строится по тому же принципу, что «Сравнения: 2 поля ·
// 2 периода ▾»: сразу видно текущие настройки, ▾ — часть текста, без entity.
function packingSettingsLabel() {
  const from = $("#packingFrom")?.value || "";
  const to = $("#packingTo")?.value || "";
  const period = from && to ? from + "…" + to : (from || to || "период не задан");
  const days = Math.max(1, Number($("#packingTargetDays")?.value || 30));
  const mp = $("#packingIncludeOzon")?.checked ? "WB+Ozon" : "WB";
  return "Настройки: " + period + " · " + days + " "
    + cmpPlural(days, "день", "дня", "дней") + " · " + mp + " ▾";
}
function updatePackingSettingsButton() {
  const btn = $("#btnPackingSettings");
  if (btn) btn.textContent = packingSettingsLabel();
}

async function renderPackingTab() {
  packingDefaultDates();
  await renderPackingHistory();
  if (packingDraft) renderPackingDraftTable();
}

function packingDraftParams() {
  const p = {
    date_from: $("#packingFrom")?.value || "",
    date_to: $("#packingTo")?.value || "",
    target_days: Number($("#packingTargetDays")?.value || 30),
    include_ozon: $("#packingIncludeOzon")?.checked ? 1 : 0,
  };
  const like = tabLike("packingLike");
  if (like) p.article_like = like;
  const arts = packingArtsMenu.param();
  if (arts) p.articles = arts;
  return p;
}

function initPackingSettings() {
  const btn = $("#btnPackingSettings");
  const panel = $("#packingSettingsPanel");
  if (btn && panel) {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const wasHidden = panel.classList.contains("hidden");
      // Не держим две панели открытыми одновременно.
      ["packingArtsPanel", "whPackingViewPanel"].forEach((id) => {
        const other = $("#" + id);
        if (other) other.classList.add("hidden");
      });
      panel.classList.toggle("hidden", !wasHidden);
    });
    panel.addEventListener("click", (e) => e.stopPropagation());
    panel.addEventListener("input", updatePackingSettingsButton);
    panel.addEventListener("change", updatePackingSettingsButton);
    document.addEventListener("click", () => panel.classList.add("hidden"));
    // Соседние меню сами закрывают «Вид таблицы», но про настройки не знают.
    ["btnPackingArts", "btnwhPackingView"].forEach((id) => {
      const other = $("#" + id);
      if (other) other.addEventListener("click", () => panel.classList.add("hidden"));
    });
  }
  // Пресет только подставляет даты; черновик пересчитывается кнопкой
  // «Сформировать черновик», как и при ручной правке периода.
  initDatePreset("packingPreset", "packingFrom", "packingTo");
  updatePackingSettingsButton();
}

async function loadPackingDraft() {
  packingDefaultDates();
  const p = packingDraftParams();
  if (!p.date_from || !p.date_to) {
    packingMsg("Укажите период: «с» и «по».", true);
    return;
  }
  packingMsg("Формирую черновик…");
  const data = await api("/packing/draft" + qs(p));
  packingDraft = data;
  renderPackingDraftTable();
  if (data.articles) {
    packingArtsMenu.setInfo(data.articles);
    packingArtsMenu.updateButton();
    packingArtsMenu.syncNote();
  }
  packingMsg(`Черновик: ${data.count} строк, нужно ${data.need_total}, в упаковку ${data.pack_total}. Файл остатков: ${data.stock_file}` + packingFilterNote());
}

function packingCodes() {
  return (packingDraft && packingDraft.cabinets || []).map((c) => c.code);
}
function packingFilterNote() {
  const a = packingDraft && packingDraft.articles;
  const arts = a && a.tokens
    ? " · по списку: " + fmt(a.matched) + "/" + fmt(a.tokens) : "";
  const like = tabLike("packingLike");
  return arts + (like ? " · поиск: " + like : "");
}
function packingDraftSummary() {
  if (!packingDraft) return "";
  const items = packingDraft.items || [];
  return "Черновик: " + fmt(items.length) + " строк, нужно " + fmt(_footSum(items, "need_qty")) +
    ", в упаковку " + fmt(_footSum(items, "pack_qty")) +
    ". Файл остатков: " + (packingDraft.stock_file || "") + packingFilterNote();
}
function packingSetPack(idx, value) {
  const it = packingDraft && packingDraft.items[idx];
  if (!it) return;
  const max = Math.max(0, Math.min(Number(it.available_qty) || 0, Number(it.need_qty) || 0));
  it.pack_qty = Math.max(0, Math.min(Number(value) || 0, max));
  it.allocation = packingAllocate(it.pack_qty, packingCodes());
  it.status = packingStatusKey(it);
  packingMsg(packingDraftSummary());
  renderPackingDraftTable();
}
function renderPackingDraftTable() {
  const wrap = $("#packingTable");
  if (!wrap) return;
  // Delegation: pagedTable пересобирает DOM при сортировке/фильтре, поэтому
  // обработчики нельзя вешать на конкретные input-ы после каждой отрисовки.
  if (!wrap._packBound) {
    wrap._packBound = true;
    wrap.addEventListener("change", (ev) => {
      const inp = ev.target;
      if (!inp || !inp.dataset) return;
      if (inp.dataset.packIdx != null) {
        packingSetPack(Number(inp.dataset.packIdx), inp.value);
      } else if (inp.dataset.allocIdx != null) {
        const it = packingDraft && packingDraft.items[Number(inp.dataset.allocIdx)];
        if (!it) return;
        it.allocation = it.allocation || {};
        it.allocation[inp.dataset.cab] = Math.max(0, Number(inp.value || 0));
        it.allocation = packingNormalizeAlloc(it.allocation, packingCodes(), it.pack_qty);
        renderPackingDraftTable();
      }
    });
    wrap.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest
        ? ev.target.closest("button[data-pack-inc],button[data-pack-dec],button[data-pack-fill],button[data-pack-zero]")
        : null;
      if (!btn) return;
      const d = btn.dataset;
      if (d.packInc != null || d.packDec != null) {
        const idx = Number(d.packInc != null ? d.packInc : d.packDec);
        const it = packingDraft && packingDraft.items[idx];
        if (!it) return;
        packingSetPack(idx, it.pack_qty + (d.packInc != null ? 1 : -1));
      } else if (d.packFill != null) {
        const idx = Number(d.packFill);
        const it = packingDraft && packingDraft.items[idx];
        if (!it) return;
        packingSetPack(idx, Math.min(it.need_qty, it.available_qty));
      } else if (d.packZero != null) {
        packingSetPack(Number(d.packZero), 0);
      }
    });
  }
  if (!packingDraft || !packingDraft.items || !packingDraft.items.length) {
    setColViewDyn("wh-packing", []);
    pagedTable(wrap, packingHeaders, [], null, "#packingTablePager", colViewPinKeys("wh-packing"), {
      emptyText: "Нет позиций для упаковки. Нажмите «Сформировать черновик».",
      colviewTab: "wh-packing",
    });
    return;
  }
  const cabs = packingDraft.cabinets || [];
  const codes = cabs.map((c) => c.code);
  const rows = packingDraft.items.map((it, idx) => {
    it.allocation = packingNormalizeAlloc(it.allocation || {}, codes, it.pack_qty);
    it.status = packingStatusKey(it);
    const r = Object.assign({}, it, { _idx: idx });
    for (const c of cabs) r["cab_" + c.code] = it.allocation[c.code] || 0;
    return r;
  });
  // Колонки связок меняются от черновика к черновику — регистрируем их как
  // динамические, чтобы они появились в «Виде таблицы» и участвовали в
  // закреплении/перестановке. Кнопки остаются всегда видимым хвостом.
  const cabHeaders = cabs.map(packingCabHeader);
  setColViewDyn("wh-packing", cabHeaders);
  const headers = colViewHeaders("wh-packing", packingHeaders.concat(cabHeaders))
    .concat([packingActionHeader]);
  pagedTable(wrap, headers, rows, null, "#packingTablePager", colViewPinKeys("wh-packing"), {
    footersFn: (list) => packingDraftFooters(list, headers),
    colviewTab: "wh-packing",
  });
}

function packingAllocate(packQty, codes) {
  const w = {"ip_prudnikov_wb":1,"oo_joinco":2,"ip_prudnikov":3};
  const alloc = {}; codes.forEach(c=>alloc[c]=0);
  packQty = Math.max(0, Number(packQty || 0));
  if (packQty<=0 || !codes.length) return alloc;
  const totalW = codes.reduce((s,c)=>s+Math.max(0,Number(w[c]||1)),0) || codes.length;
  let remain = packQty; const fracs=[];
  for (const c of codes) {
    const exact = packQty * Math.max(0,Number(w[c]||1)) / totalW;
    const base = Math.floor(exact); alloc[c]=base; remain-=base; fracs.push([exact-base,c]);
  }
  fracs.sort((a,b)=>b[0]-a[0] || codes.indexOf(a[1])-codes.indexOf(b[1]));
  for (const [,c] of fracs) { if (remain<=0) break; alloc[c]++; remain--; }
  return alloc;
}

function packingNormalizeAlloc(alloc, codes, packQty) {
  const out = {}; codes.forEach(c => { out[c] = Math.max(0, Number((alloc||{})[c] || 0)); });
  packQty = Math.max(0, Number(packQty || 0));
  let sum = codes.reduce((s,c)=>s + out[c], 0);
  if (sum <= packQty) return out;
  const scale = packQty / (sum || 1);
  let remain = packQty;
  const fracs = [];
  for (const c of codes) {
    const exact = out[c] * scale;
    const base = Math.floor(exact);
    out[c] = base; remain -= base; fracs.push([exact-base, c]);
  }
  fracs.sort((a,b)=>b[0]-a[0] || codes.indexOf(a[1])-codes.indexOf(b[1]));
  for (const [,c] of fracs) { if (remain<=0) break; out[c]++; remain--; }
  return out;
}

async function commitPackingDraft() {
  if (!packingDraft) { packingMsg("Сначала сформируйте черновик", true); return; }
  if (!confirm("Создать упаковочный лист и списать остатки из ОСТАТКИ.xlsx? Будет создан backup в ОРИГИНАЛ.")) return;
  packingMsg("Создаю файл и списываю остатки…");
  const res = await apiPost("/packing/commit", { draft: packingDraft });
  packingMsg(`Готово: ${res.packing_file}. Списано ${res.pack_total} шт. Backup: ${res.backup_file}`);
  packingDraft = null; await renderPackingHistory();
  renderPackingDraftTable();
}

async function downloadPackingExcel() {
  if (!packingDraft) { packingMsg("Сначала сформируйте черновик", true); return; }
  packingMsg("Готовлю Excel…");
  try {
    // Экспорт повторяет выбор таблицы: скрытые колонки не попадают в файл,
    // порядок их колонок сохранён (а не «текущая» путаница от таблицы).
    const cp = colViewParam("wh-packing").replace(/^cols=/, "");
    const resp = await fetch("/api/packing/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ draft: packingDraft, cols: cp }),
    });
    if (!resp.ok) {
      let detail = "";
      try { detail = (await resp.json()).detail || ""; } catch (e) { /* не JSON */ }
      throw new Error(resp.status + " " + detail);
    }
    const blob = await resp.blob();
    const stamp = (packingDraft.date_to || "draft").replace(/[^0-9-]/g, "") || "draft";
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "packing_" + stamp + ".xlsx";
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(a.href);
    packingMsg("Excel выгружен");
  } catch (err) {
    packingMsg("Ошибка: " + err.message, true);
  }
}

async function uploadPackingToDisk() {
  if (!packingDraft) { packingMsg("Сначала сформируйте черновик", true); return; }
  packingMsg("Сохраняю на диск…");
  try {
    const r = await apiPost("/packing/to-disk", { draft: packingDraft });
    packingMsg("На диске: " + (r.path || r.file || "ok"));
  } catch (err) {
    packingMsg("Ошибка: " + err.message, true);
  }
}

async function renderPackingHistory() {
  const wrap = $("#packingHistoryTable");
  if (!wrap) return;
  // Откат — в делегированном обработчике: pagedTable пересобирает строки при
  // сортировке и фильтрации, поэтому кнопка не должна терять слушателя.
  if (!wrap._revertBound) {
    wrap._revertBound = true;
    wrap.addEventListener("click", async (ev) => {
      const btn = ev.target && ev.target.closest
        ? ev.target.closest("button[data-packing-revert]") : null;
      if (!btn) return;
      const id = Number(btn.dataset.packingRevert);
      if (!confirm("Откатить упаковочный лист #" + id + "? Будет восстановлен backup остатков, если файл не менялся.")) return;
      try {
        await apiPost("/packing/" + id + "/revert", {});
        packingMsg("Упаковочный лист #" + id + " откачен.");
        await renderPackingHistory();
      } catch (e) { packingMsg(String(e.message || e), true); }
    });
  }
  const data = await api("/packing/history?limit=30");
  const items = data.items || [];
  if (!items.length) {
    pagedTable(wrap, packingHistoryHeaders, [], null, null, ["id"],
      { emptyText: "Истории пока нет." });
    return;
  }
  const rows = items.map((it) => {
    const full = String(it.packing_file || "");
    return Object.assign({}, it, {
      file: full.split(/[/\\]/).pop(),
      file_path: full,
    });
  });
  pagedTable(wrap, packingHistoryHeaders, rows, packingHistoryFooters(rows), null, ["id"]);
}

document.addEventListener("click", async (e) => {
  const t = e.target; if (!(t instanceof Element)) return;
  if (t.id === "btnPackingDraft" || t.closest("#btnPackingDraft")) { try { await loadPackingDraft(); } catch(e2){ packingMsg(String(e2.message||e2), true); } }
  if (t.id === "btnPackingCommit" || t.closest("#btnPackingCommit")) { try { await commitPackingDraft(); } catch(e2){ packingMsg(String(e2.message||e2), true); } }
  if (t.id === "btnPackingRefreshHistory" || t.closest("#btnPackingRefreshHistory")) { try { await renderPackingHistory(); } catch(e2){ packingMsg(String(e2.message||e2), true); } }
  if (t.id === "btnPackingExport" || t.closest("#btnPackingExport")) { try { await downloadPackingExcel(); } catch(e2){ packingMsg(String(e2.message||e2), true); } }
  if (t.id === "btnPackingToDisk" || t.closest("#btnPackingToDisk")) { try { await uploadPackingToDisk(); } catch (err) { packingMsg("Ошибка: " + err.message, true); } }
});
