"""Проверка чистых JS-хелперов (fmt/q/…) через Node vm.

Выполняется node --check (синтаксис) + прогон функций в изолированном
контексте с заглушкой DOM. Если node недоступен — тест пропускается.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parents[2] / "app" / "static" / "app.js"

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const APP_PATH = process.argv[2];

const el = (sel) => ({
  value: "", checked: false, innerHTML: "", textContent: "", dataset: {},
  children: [], title: "", type: "", className: "", tagName: "",
  options: [], selectedIndex: 0, parentNode: { insertBefore() {} },
  addEventListener() {},
  appendChild(c) {
    this.children.push(c);
    if (c && c.tagName === "option") this.options.push(c);
  },
  insertBefore() {},
  setAttribute() {},
  closest() { return null; },
  querySelector: () => null,
  querySelectorAll: () => [],
  classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  style: {}, files: { length: 0 }, disabled: false,
});
const doc = {
  querySelector: () => el(), querySelectorAll: () => [],
  getElementById: () => el(),
  createElement: (tag) => { const e = el(); e.tagName = String(tag || "").toLowerCase(); return e; },
  createTextNode: (t) => ({ textContent: String(t) }),
  addEventListener() {},
};

const lsStore = {};
const sandbox = {
  document: doc, window: { addEventListener() {} }, location: { search: "" },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  alert() {}, confirm: () => true, URLSearchParams,
  console, Object, Array, Number, String, Math, Date, JSON, RegExp, Map, Set,
  Promise, setTimeout, clearTimeout, setInterval, clearInterval,
  require, process, __filename, __dirname,
  localStorage: {
    getItem: (k) => (k in lsStore ? lsStore[k] : null),
    setItem: (k, v) => { lsStore[k] = String(v); },
    removeItem: (k) => { delete lsStore[k]; },
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(APP_PATH, "utf8"), sandbox);

const { fmt, fmtMoney, fmtFloat, fmtPct, cls, qs, writeDbStorage, setWriteDbStorage,
        pricingAgeText, likeMatch, likeMatchFields } = sandbox;

const norm = (s) => s.replace(/[\u202F\u00A0]/g, " ");
assert.strictEqual(norm(fmt(1234)), "1 234", "fmt thousand separator");
assert.strictEqual(fmt(0), "0", "fmt zero");
assert.ok(fmtMoney(100).endsWith("\u20BD"));
assert.strictEqual(fmtPct(12.345), "12.3%", "fmtPct");
assert.strictEqual(fmtPct(""), "\u2014", "fmtPct empty");
assert.strictEqual(fmtPct("abc"), "\u2014", "fmtPct non-numeric");
assert.strictEqual(cls(-2), "neg", "cls negative");
assert.strictEqual(cls(5), "pos", "cls positive");
assert.strictEqual(
  qs({ a: 1, b: "", c: null, d: undefined, e: "x y" }),
  "?a=1&e=x+y",
  "qs drops empty and encodes"
);
assert.strictEqual(qs({}), "", "qs empty");

assert.ok(sandbox.xyzMatrixHtml, "есть xyzMatrixHtml");
assert.ok(sandbox.xyzClassShort, "есть xyzClassShort");
assert.ok(sandbox.xyzClassStats, "есть xyzClassStats");
assert.ok(sandbox.dashXyzNoteText, "есть dashXyzNoteText");

const xyzData = {
  rows: [
    {article:"A1", name:"Т1", abc:"A", xyz_class:"X", avg_month_qty:10, cv_pct:5, active_months:12, revenue:1000, margin:200},
    {article:"A2", name:"Т2", abc:"C", xyz_class:"NEW", avg_month_qty:1, cv_pct:0, active_months:2, revenue:50, margin:10},
  ],
  count: 2,
  meta: {marketplace:"WB", window_months:12, min_active_months:6, x_cv_threshold:15, y_cv_threshold:40},
  matrix: {
    abc_rows:["A","B","C"], xyz_cols:["X","Y","Z","NEW"],
    cells:[
      {abc:"A",xyz:"X",articles:1,revenue:1000,margin:200},
      {abc:"C",xyz:"NEW",articles:1,revenue:50,margin:10},
    ],
    totals:{articles:2,revenue:1050,margin:210},
  },
};
const mx = sandbox.xyzMatrixHtml(xyzData);
assert.ok(mx.includes("xyz-matrix"), "матрица рендерит таблицу");
assert.ok(mx.includes("A1") || mx.includes("A2") || mx.includes("арт"), "матрица содержит данные");
// Артикулы в матрице не выводятся в тексте ячеек — проверяем, что итоги/сумма по строке A есть.
assert.ok(mx.includes("Итого"), "матрица содержит итоги");

assert.strictEqual(sandbox.xyzClassShort("X"), "X");
assert.ok(["NEW", "Новинка"].includes(sandbox.xyzClassShort("NEW")), "xyzClassShort NEW");

// Раскрытие ячейки матрицы: у кликабельных ячеек есть data-abc/data-xyz.
assert.ok(sandbox.openXyzDrill, "есть openXyzDrill");
assert.ok(mx.includes('data-abc="A"') && mx.includes('data-xyz="X"'),
  "ячейки матрицы кликабельны (drill-down)");

// Порог «Новинка» (6/3/1) уходит из селектора в запрос к API.
assert.ok(sandbox.dashXyzQuery, "есть dashXyzQuery");
const _origQS = doc.querySelector;
doc.querySelector = (sel) => (sel === "#dashXyzMinActive"
  ? Object.assign(el(), { value: "3" }) : _origQS(sel));
let xyzQ = null;
try { xyzQ = sandbox.dashXyzQuery(); } finally { doc.querySelector = _origQS; }
assert.strictEqual(xyzQ.min_active_months, "3", "порог «Новинка» попадает в запрос");
assert.strictEqual(xyzQ.group_by, undefined, "group_by в XYZ-запросе не нужен");

// Фильтр по колонкам таблиц: числовые — numMatch (диапазон/оператор), текст —
// вхождение подстроки без регистра; «Итого» пересчитывается по отфильтрованным.
const { numMatch, filterActive, rowPassesFilters, recomputeFooters } = sandbox;
const fHeaders = [{ k: "article" }, { k: "stock", num: true }];
assert.strictEqual(filterActive(fHeaders, {}), false, "нет активных фильтров");
assert.strictEqual(filterActive(fHeaders, { stock: "   " }), false, "пробел не фильтр");
assert.strictEqual(filterActive(fHeaders, { article: "a" }), true, "текстовый фильтр активен");
assert.strictEqual(numMatch(120, ">100"), true, "numMatch >");
assert.strictEqual(numMatch(50, ">100"), false, "numMatch > reject");
assert.strictEqual(numMatch(30, "10..50"), true, "numMatch диапазон");
assert.strictEqual(numMatch(5, "10..50"), false, "numMatch диапазон reject");
const fRows = [
  { article: "Apple", stock: 10 },
  { article: "Pear", stock: 200 },
  { article: "apricot", stock: 3 },
];
assert.strictEqual(
  fRows.filter((r) => rowPassesFilters(r, fHeaders, { article: "pea" })).length, 1,
  "подстрока без учёта регистра (Pear)");
assert.strictEqual(
  fRows.filter((r) => rowPassesFilters(r, fHeaders, { article: "APPLE" })).length, 1,
  "регистронезависимо (APPLE → Apple)");
assert.strictEqual(
  fRows.filter((r) => rowPassesFilters(r, fHeaders, { stock: ">100" })).length, 1,
  "числовой оператор в rowPassesFilters");
const jf = (o) => JSON.stringify(o);
assert.strictEqual(jf(recomputeFooters(fHeaders, { stock: 213 }, fRows)), jf({ stock: 213 }),
  "сумма по всем строкам");
assert.strictEqual(jf(recomputeFooters(fHeaders, { stock: 213 }, fRows.slice(0, 2))), jf({ stock: 210 }),
  "сумма по отфильтрованным");
assert.strictEqual(jf(recomputeFooters(fHeaders, { stock: { avg: 71 } }, fRows.slice(0, 2))),
  jf({ stock: { avg: 105 } }), "среднее по отфильтрованным");
assert.strictEqual(jf(recomputeFooters(fHeaders, { stock: 213 }, [])), jf({}),
  "пустой набор — пустые итоги");

// «в разрезе размеров» OZON: переключатель в тулбаре каждого раздела, состояние
// своё у каждого (ключ localStorage «ozBySize:<tab>»), по умолчанию выключено.
const { ozBySize, setOzBySize, ozBySizeParam } = sandbox;
assert.strictEqual(ozBySize("oz-detail"), false, "по умолчанию свёрнуто по товарам");
assert.strictEqual(ozBySizeParam("oz-detail", "?a=1"), "?a=1", "by_size не добавляется");
assert.strictEqual(ozBySizeParam("oz-detail", ""), "", "пустой запрос остаётся пустым");
setOzBySize("oz-detail", true);
assert.strictEqual(ozBySize("oz-detail"), true, "режим по размерам включён");
assert.strictEqual(ozBySizeParam("oz-detail", "?a=1"), "?a=1&by_size=1", "by_size добавлен");
assert.strictEqual(ozBySizeParam("oz-detail", ""), "?by_size=1", "by_size без других параметров");
assert.strictEqual(ozBySize("oz-placement"), false, "состояние разделов независимо");
assert.strictEqual(ozBySizeParam("oz-placement", "?a=1"), "?a=1", "соседний раздел не затронут");
setOzBySize("oz-detail", false);
assert.strictEqual(ozBySize("oz-detail"), false, "режим по размерам выключен обратно");

assert.strictEqual(writeDbStorage("wb", "cards"), true, "write-db default true");
setWriteDbStorage("wb", "cards", false);
assert.strictEqual(writeDbStorage("wb", "cards"), false, "write-db off persisted");
setWriteDbStorage("wb", "cards", true);
assert.strictEqual(writeDbStorage("wb", "cards"), true, "write-db back on");
assert.strictEqual(writeDbStorage("ozon", "realization"), true, "write-db default separate kind");

// «Вид таблицы»: id кнопки/меню/панели, выводимые из tab, должны существовать в index.html.
const HTML_PATH = process.argv[3];
const htmlSrc = fs.readFileSync(HTML_PATH, "utf8");
const jsSrc = fs.readFileSync(APP_PATH, "utf8");
const apiSrc = fs.readFileSync(process.argv[4], "utf8");
const colsJson = JSON.parse(fs.readFileSync(process.argv[6], "utf8"));
const ccTab2 = (tab) => {
  const [head, ...rest] = tab.split("-");
  return head + rest.map((s) => s[0].toUpperCase() + s.slice(1)).join("");
};
const colTabs = [...jsSrc.matchAll(/registerColView\("([^"]+)"/g)].map((m) => m[1]);
assert.ok(colTabs.length >= 10, "registered col-view tabs: " + colTabs.length);
// Обзор: одна таблица с переключателем, поэтому у dash-* видов общий
// «Вид таблицы» (btn/menu/panel) — производные id для них не нужны.
assert.ok(htmlSrc.includes('id="btndashActiveView"')
  && htmlSrc.includes('id="dashActiveViewMenu"')
  && htmlSrc.includes('id="dashActiveViewPanel"'),
  "в index.html нет общего «Вид таблицы» для таблиц обзора");
for (const t of colTabs) {
  if (t.startsWith("dash-")) continue;
  const base = ccTab2(t);
  for (const id of ["btn" + base + "View", base + "ViewMenu", base + "ViewPanel"]) {
    assert.ok(htmlSrc.includes('id="' + id + '"'),
              "в index.html нет id для «Вид таблицы» таба " + t + ": " + id);
  }
}

// «Обновить базу»: кнопка есть в шапке, для каждой вкладки API — маршрут в app.js.
assert.ok(htmlSrc.includes('id="btnUpdateWbDetail"'), "в шапке нет кнопки «Обновить базу»");
for (const tab of ["wb-cards", "wb-stock", "wb-prices", "oz-cards", "oz-stock",
                   "oz-prices", "oz-realization", "oz-detail", "oz-cashflow"]) {
  assert.ok(jsSrc.includes('"' + tab + '":'),
            "в apiPullByTab нет маршрута для " + tab);
}

// «Проверить пропущенные детализации» (WB → Детализация продаж): кнопка обязана
// вызывать checkWbDetailGaps. Функция была объявлена, но нигде не подключена —
// клик не давал никакого результата.
assert.ok(htmlSrc.includes('id="wbGapsCheck"'), "в шапке нет кнопки wbGapsCheck");
assert.ok(htmlSrc.includes('id="wbGapsDownload"'), "в WB-детализации нет кнопки wbGapsDownload");
assert.ok(htmlSrc.includes('id="wbGapsBox"'), "нет контейнера wbGapsBox для таблицы пропусков");
assert.ok(htmlSrc.includes('id="wbGapsInfo"'), "нет строки статуса wbGapsInfo");
assert.ok(jsSrc.includes('async function checkWbDetailGaps()'),
          "нет функции checkWbDetailGaps");
assert.ok(jsSrc.includes('addEventListener("click", () => checkWbDetailGaps())'),
          "кнопка «Проверить пропущенные детализации» не вызывает checkWbDetailGaps");
assert.ok(jsSrc.includes('addEventListener("click", () => downloadMissingWbDetail())'),
          "кнопка «Догрузить пропущенные» не вызывает downloadMissingWbDetail");
assert.ok(jsSrc.includes('api("/wb/detail-gaps"'),
          "checkWbDetailGaps должен обращаться к GET /api/wb/detail-gaps");
assert.ok(apiSrc.includes('@router.get("/wb/detail-gaps")'),
          "в app/api/ нет маршрута GET /wb/detail-gaps");

// Раздел OZON: кнопки «Скачать Excel» (wb-dl) допустимы только в export-only oz-cashflow.
// Остальные oz-панели — правило эталона: подсказка + тулбар таблицы (без дублей).
const ozPanes = [...htmlSrc.matchAll(/<section id="(tab-oz-[^"]+)" class="pane">([\s\S]*?)<\/section>/g)];
assert.ok(ozPanes.length >= 6, "раздел Ozon должен содержать 6 панелей, найдено: " + ozPanes.length);
for (const [, id, body] of ozPanes) {
  const hasDl = body.includes("wb-dl");
  if (id === "tab-oz-cashflow") {
    assert.ok(hasDl, "oz-cashflow остаётся export-only с кнопкой wb-dl");
  } else {
    assert.ok(!hasDl, "в " + id + " не должно быть wb-dl-кнопок (эталон: без дублей тулбара)");
  }
}

// Переключатель «в разрезе размеров» OZON: по одному в тулбаре каждого раздела,
// где есть свод по товару. Общего переключателя в меню больше нет.
for (const [tab, id] of [["margin-ozon-detail", "marginOzBySize"],
                          ["oz-detail", "ozDetailBySize"],
                          ["oz-placement", "ozPlacementBySize"]]) {
  assert.ok(htmlSrc.includes('id="' + id + '"'), "в index.html нет переключателя " + id);
  assert.ok(htmlSrc.includes('data-oz-size-for="' + tab + '"'),
            "нет переключателя по размерам для " + tab);
  assert.ok(jsSrc.includes('"' + tab + '": "' + id + '"'), "нет таба " + tab + " в OZ_BY_SIZE");
  assert.ok(jsSrc.includes('ozBySizeParam("' + tab + '"'),
            "ozBySizeParam должен получать tab: " + tab);
}
assert.ok(!htmlSrc.includes('id="ozBySize"'), "галочка #ozBySize должна быть убрана из меню OZON");
assert.ok(!jsSrc.includes('#ozBySize'), "js не должен ссылаться на #ozBySize");
assert.ok(jsSrc.includes('mode: () => (ozBySize("margin-ozon-detail")'),
          "набор колонок маржи должен зависеть от режима «в разрезе размеров»");
assert.ok(jsSrc.includes('function syncOzBySizeDisabled()'),
          "нет приглушения переключателя в режиме «Строками»");

// Раздел «Наш склад → Товары» (T-21): каталог, фильтры, «Вид таблицы», экспорт и цены.
assert.ok(jsSrc.includes("async function renderProducts"), "нет renderProducts");
assert.ok(jsSrc.includes('registerColView("products"'), "нет registerColView(\"products\")");
for (const id of ["productsLike", "productsSizes", "productsStocks", "productsOverwrite"]) {
  assert.ok(htmlSrc.includes('id="' + id + '"'), "в index.html нет id=" + id);
}
assert.ok(/renderProducts[\s\S]{0,600}api\("\/products"/.test(jsSrc),
          "renderProducts не вызывает GET /api/products");
assert.ok(jsSrc.includes('apiPost("/products/preview"'), "нет POST /api/products/preview");
assert.ok(jsSrc.includes('api("/products/price-settings"'), "нет GET /api/products/price-settings");
assert.ok(jsSrc.includes('"/api/export/products"'), "нет /api/export/products в app.js");
assert.ok(jsSrc.includes('"products": ["products", "refresh", "#headerMsg"]'),
    "вкладка products в apiPullByTab пишет статус в шапку (#headerMsg)");
assert.ok(apiSrc.includes('@router.post("/products/refresh")'), "в app/api/ нет POST /products/refresh");

// T-29: статус разделов один — в шапке рядом с «Применить» (#headerMsg).
assert.ok(htmlSrc.includes('<span class="msg header-msg" id="headerMsg">'),
          "в шапке нет строки статуса #headerMsg");
// Статус должен идти после всех кнопок ряда (в т.ч. «Обновить базу»), а прижат
// к правому краю шапки через margin-left: auto в .header-msg.
const hdrEnd = htmlSrc.indexOf("</header>");
const hdr = htmlSrc.slice(htmlSrc.indexOf('<header class="filters">'), hdrEnd);
const order = ["id=\"btnApply\"", "id=\"btnUpdateWbDetail\"", "id=\"busySpinner\"",
               "id=\"headerMsg\""].map((k) => hdr.indexOf(k));
assert.ok(order.every((v) => v >= 0), "в шапке нет кнопок/статуса: " + order.join(","));
for (let i = 1; i < order.length; i++) {
  assert.ok(order[i] > order[i - 1],
    "статус должен идти после всех кнопок шапки, нарушен порядок: " + order.join(","));
}
const paneMsgSpans = htmlSrc.match(/<span[^>]*class="[^"]*\bmsg\b[^"]*"[^>]*>/g) || [];
// Статус разделов один — в шапке (#headerMsg); в ящике кабинетов допускается
// собственный локальный статус редактора (#cabEditorMsg).
const statusSpans = paneMsgSpans.filter((s) => !/id="cabEditorMsg"/.test(s));
assert.strictEqual(statusSpans.length, 1,
  "в разметке должен остаться ровно один статус — #headerMsg, найдено: " + statusSpans.length);
assert.ok(paneMsgSpans.some((s) => /id="headerMsg"/.test(s)),
  "в шапке нет статуса #headerMsg");
assert.ok(!htmlSrc.includes("data-date"),
  "в панелях не должно быть своих полей периода (data-date): период только в шапке");
assert.ok(jsSrc.includes("function paneDates()") &&
           /function paneDates\(\)[\s\S]{0,320}filters\(\)/.test(jsSrc),
  "paneDates должен брать период из шапки (filters), а не из панели");
assert.ok(jsSrc.includes("function clearStatus()"), "нет clearStatus");
assert.ok(/clearStatus\(\);\s*try \{/.test(jsSrc),
          "статус должен гаситься при загрузке вкладки (loadTabInner)");
const { setStatus, clearStatus, emptyPeriodReason, ozEmptyReason } = sandbox;
const headerEl = {
  textContent: "", dataset: {}, _err: false,
  classList: {
    toggle: (_c, v) => { headerEl._err = v; },
    add: (_c) => { headerEl._err = true; },
    remove: (c) => { if (c === "error") headerEl._err = false; },
    contains: (c) => (c === "error" ? headerEl._err : false),
  },
};
sandbox.document.getElementById = (id) => (id === "headerMsg" ? headerEl : null);
clearStatus();
setStatus("Строк: 12");
assert.strictEqual(headerEl.textContent, "Строк: 12", "setStatus пишет в #headerMsg");
setStatus("Ошибка: boom", { error: true });
assert.strictEqual(headerEl._err, true, "setStatus({error}) должен красить строку в ошибку");
setStatus("Строк: 1");
assert.strictEqual(headerEl._err, false, "error должен сниматься следующимsetStatus");
const long = "я".repeat(300);
setStatus(long);
assert.ok(headerEl.textContent.length < 300, "длинный статус должен обрезаться");
assert.strictEqual(headerEl.dataset.tip, long, "полный текст длинного статуса — в data-tip");
clearStatus();
assert.strictEqual(headerEl.textContent, "", "clearStatus очищает строку");
assert.ok(!("tip" in headerEl.dataset), "clearStatus убирает data-tip");

// Регрессия T-31: normalizeStatus обязан сходиться. Обрезка даёт
// HEADER_MSG_MAX + 1 символ, то есть снова проходит проверку
// s.length > HEADER_MSG_MAX, и MutationObserver на #headerMsg будит
// normalizeStatus снова и снова. Так зависал главный поток на вкладке
// «Наш склад → Потребность в товаре» — единственном разделе, где статус
// длиннее 150 символов: страница отвечала «не отвечает, ждать дальше».
const { normalizeStatus } = sandbox;
headerEl.textContent = long;
let passes = 0;
let prev = null;
while (passes < 10) {
  normalizeStatus();
  passes++;
  if (headerEl.textContent === prev) break;
  prev = headerEl.textContent;
}
assert.ok(passes <= 2, "normalizeStatus должен сойтись за один проход, крутился " + passes + " раз");
assert.strictEqual(headerEl.textContent.length, 151,
  "статус должен быть 150 символов + многоточие");
assert.strictEqual(headerEl.dataset.tip, long,
  "повторный проход не затирает подсказку обрезанным текстом");
clearStatus();

// Пустой результат объясняется фактами, а не зашитыми датами.
assert.ok(!jsSrc.includes("период с данными: 2026-02-21"),
          "в app.js не должно быть зашитого периода в тексте пустого раздела");
const win = { date_from: "2026-03-01", date_to: "2026-03-31" };
const emptyNoCover = { window: win, detail_range: { date_from: null, date_to: null, rows: 0 } };
assert.ok(/Пусто: детализации продаж Ozon в базе нет/.test(ozEmptyReason(emptyNoCover)),
          "нет текста «в базе нет»: " + ozEmptyReason(emptyNoCover));
const cover = { date_from: "2026-02-21", date_to: "2026-08-30", rows: 100 };
const covered = { window: win, detail_range: cover };
assert.ok(/за 2026-03-01 … 2026-03-31/.test(ozEmptyReason(covered)),
          "в тексте должно быть запрошенное окно: " + ozEmptyReason(covered));
assert.ok(/в базе покрыто 2026-02-21 … 2026-08-30/.test(ozEmptyReason(covered)),
          "в тексте должно быть покрытие базы: " + ozEmptyReason(covered));
assert.ok(/размещения Ozon/.test(emptyPeriodReason({ window: win, detail_range: cover }, "размещения Ozon", "Х")),
          "emptyPeriodReason должен называть раздел и брать подсказку");

// Актуальность снимка цен WB: расчёт идёт по базе, плашка показывает её свежесть.
assert.strictEqual(pricingAgeText(0.5), "30 мин", "полчаса -> минуты");
assert.strictEqual(pricingAgeText(5), "5 ч", "часы");
assert.strictEqual(pricingAgeText(72), "3 дн", "сутки");
assert.ok(htmlSrc.includes('id="pricingPricesAge"'), "в index.html есть плашка актуальности цен");
assert.ok(htmlSrc.includes('id="pricingPriceRefresh"'), "в index.html есть кнопка обновления цен");
assert.ok(jsSrc.includes("/api/wb/prices"), "кнопка зовёт существующий эндпоинт цен");
// Автопилот цен следует маркетплейсу активной связки: у Ozon-связки
// автоматически выбрана кнопка Ozon (иначе по умолчанию открывался WB).
const cabFn = jsSrc.slice(jsSrc.indexOf("async function loadCabinets"),
                          jsSrc.indexOf("function fillReplenishCabinet"));
assert.ok(cabFn.includes('cabMp === "ozon"') && cabFn.includes('setPricingMp("oz")'),
  "loadCabinets должен выбирать Ozon по маркетплейсу активной связки");
assert.ok(cabFn.includes("syncPricingMpUi()"),
  "loadCabinets должен синхронизировать кнопки маркетплейса автопилота цен");

// «Ключи и настройки связки»: шестерёнка внутри .cab-item[data-cab] не должна
// проваливаться в выбор связки (тот закрывает дровер и настройки не видны).
const cabClick = jsSrc.slice(jsSrc.indexOf('cabList.addEventListener("click"'),
                            jsSrc.indexOf("selectCabinet(parseInt(item.dataset.cab"));
assert.ok(cabClick.includes("data-cab-edit") &&
          cabClick.indexOf("data-cab-edit") < cabClick.indexOf('closest("[data-cab]")'),
  "клик по шестерёнке «Ключи и настройки связки» обрабатывается после выбора связки");
assert.ok(cabClick.includes("openCabEditor("),
  "шестерёнка не открывает редактор ключей связки");
assert.ok(jsSrc.includes('$("#cabEditorClose")') &&
          jsSrc.includes('cabEdClose.addEventListener("click", closeCabEditor)'),
  "кнопка «×» редактора ключей не подключена");
assert.ok(jsSrc.includes('cabEdSave.addEventListener("click", saveCabEditor)'),
  "кнопка «Сохранить» редактора ключей не подключена");
assert.ok(jsSrc.includes('inp.dataset.cleared = "1"'),
  "удаление ключа не помечает поле очищенным (сохранится старое значение)");

// T-46: поля воронки продаж в таблице автопилота (WB) + ярлык решения MIN.
assert.ok(jsSrc.includes('{ k: "orders", label: "Заказы"'),
  "в pricingHeaders нет колонки «Заказы»");
assert.ok(jsSrc.includes('{ k: "views", label: "Просмотры"') &&
          jsSrc.includes('{ k: "adds", label: "Добавления в корзину"') &&
          jsSrc.includes('{ k: "cancelled", label: "Отмены"'),
  "в pricingHeaders нет полей воронки (просмотры/корзина/отмены)");
assert.ok(jsSrc.includes('label: "Просмотр\u2192Корзина, %"') &&
          jsSrc.includes('label: "Корзина\u2192Заказ, %"') &&
          jsSrc.includes('{ k: "avg_orders_per_day", label: "Заказов в день"'),
  "в pricingHeaders нет конверсий/скорости заказов из воронки");
assert.ok(jsSrc.includes('MIN: { txt: "минимальная цена", cls: "p-min" }'),
  "PRICING_ACTION не содержит ярлык решения MIN");
const pxDict = (colsJson.dicts || {}).pricing_export || [];
for (const k of ["views", "adds", "orders", "cancelled",
                 "conv_to_cart_percent", "conv_cart_to_order_percent",
                 "avg_orders_per_day"]) {
  assert.ok(pxDict.some((c) => c.k === k),
    "в Excel-словаре pricing_export нет колонки " + k);
}

// Меню PDF «Потребности»: галка прибыльности включена по умолчанию, едет в URL.
const { pdfParams, savePdfParams } = sandbox;
assert.strictEqual(pdfParams().profit, true, "учёт прибыльности включён по умолчанию");
assert.strictEqual(pdfParams().velDays, 180, "окно скорости по умолчанию 180 дней");
const pdfP = pdfParams();
pdfP.profit = false;
savePdfParams(pdfP);
assert.strictEqual(pdfParams().profit, false, "галка запоминается в localStorage");
pdfP.profit = true;
savePdfParams(pdfP);
assert.strictEqual(pdfParams().profit, true, "и обратно включается");
assert.ok(jsSrc.includes('params.set("profit", p.profit ? 1 : 0)'),
  "replenishPdfUrl должен передавать profit как 1/0");
assert.ok(jsSrc.includes("Учитывать прибыльность"),
  "в меню PDF есть галка «Учитывать прибыльность»");

// Список «Артикулы ▾» — общий фильтр таблицы и выгрузок: replenishQs кладёт
// articles, а PDF-URL строится из тех же параметров (регресс T-66: PDF не
// фильтровался, потому что бэкенд не объявлял articles).
assert.ok(jsSrc.includes("if (arts) q.articles = arts;"),
  "replenishQs передаёт список «Артикулы» как articles");
assert.ok(jsSrc.includes("const q = replenishQs(f);"),
  "replenishPdfUrl строится из общих параметров таблицы (articles в т.ч.)");

// Скачать PDF — только из меню «PDF ▾»: дубль в тулбаре удалён, он же и «протухал».
assert.ok(htmlSrc.includes('id="btnReplenishPdf"'), "меню «PDF ▾» осталось");
assert.ok(htmlSrc.includes('id="exportReplenish"'), "экспорт в Excel на месте");
assert.ok(!htmlSrc.includes('id="exportReplenishPdf"'),
  "в тулбаре не должно быть второй кнопки выгрузки PDF");
assert.ok(!jsSrc.includes('const expPdf = $("#exportReplenishPdf")'),
  "app.js не должен обновлять href удалённой ссылки");

// Чекбокс «без нулевых размеров» в разминке «Размеры»: по умолчанию снят
// (показываются все размеры, включая «везде 0»), при включении скрывает
// размеры без продаж и остатков.
assert.ok(htmlSrc.includes('id="replenishHideZeroSizes"'),
  "в тулбаре Потребности есть чекбокс «без нулевых размеров»");
assert.ok(htmlSrc.includes("без нулевых размеров"),
  "подпись чекбокса про нулевые размеры на месте");
assert.ok(jsSrc.includes('hide_zero_sizes: $("#replenishHideZeroSizes")'),
  "app.js передаёт hide_zero_sizes в запрос Потребности");
assert.ok(apiSrc.includes("hide_zero_sizes: int = 0"),
  "в /api/replenish есть параметр hide_zero_sizes");

// «Доп. настройки ▾»: «Неактуальные», «без нулевых размеров» и окна
// спроса/запаса свёрнуты в одно меню в стиле «PDF ▾».
assert.ok(htmlSrc.includes('id="btnReplenishExtra"') &&
  htmlSrc.includes('id="replenishExtraPanel"'),
  "настройки Потребности свёрнуты в меню «Доп. настройки»");
const extraStart = htmlSrc.indexOf('id="replenishExtraPanel"');
const extraHtml = htmlSrc.slice(extraStart, htmlSrc.indexOf('id="replenishPdfMenu"'));
for (const id of ["replenishShowInactive", "replenishHideZeroSizes",
  "replenishWindow", "replenishTarget"]) {
  assert.ok(extraHtml.includes('id="' + id + '"'),
    id + " должен быть внутри «Доп. настроек»");
}
assert.ok(!htmlSrc.slice(0, extraStart).includes('id="replenishShowInactive"'),
  "галка «Неактуальные» убрана из видимого тулбара");
assert.ok(jsSrc.includes("function initReplenishExtraMenu") &&
  jsSrc.includes("initReplenishExtraMenu();"),
  "меню «Доп. настройки» инициализируется");
assert.ok(jsSrc.includes('"replenishHideZeroSizes", "replenishWish"'),
  "галка нулевых размеров перезагружает таблицу при переключении");

// «Потребность в товаре» — первый пункт меню «Наш Склад».
const oursMenu = htmlSrc.slice(htmlSrc.indexOf('id="oursMenu"'),
  htmlSrc.indexOf('id="profitDropdown"'));
const replenishPos = oursMenu.indexOf('data-tab="replenish"');
const productsPos = oursMenu.indexOf('data-tab="products"');
assert.ok(replenishPos >= 0 && replenishPos < productsPos,
  "«Потребность в товаре» первая в меню «Наш Склад»");

// «Пожелание» (T-43): ручной объём отгрузки на WB + шаг размера. Клиентский
// parseWishStep обязан совпадать с серверным parse_wish_step.
assert.ok(htmlSrc.includes('id="replenishWish"'),
  "в тулбаре Потребности нет поля «Пожелание»");
assert.ok(htmlSrc.includes('id="replenishWishStep"'),
  "в тулбаре Потребности нет селектора шага размера");
assert.ok(htmlSrc.includes('id="replenishWishMenu"') && htmlSrc.includes('id="btnReplenishWish"'),
  "«Пожелание» не свёрнуто в меню-селектор (как PDF)");
assert.ok(jsSrc.includes("function initReplenishWishMenu") &&
  jsSrc.includes("initReplenishWishMenu()"),
  "нет инициализации меню «Пожелание»");
assert.ok(htmlSrc.indexOf('id="replenishWishMenu"') < htmlSrc.indexOf('id="replenishPdfMenu"'),
  "меню «Пожелание» должно стоять рядом с «PDF ▾» (перед ним)");
// Runtime assertions: функции должны быть глобальными (не вложены)
assert.strictEqual(typeof sandbox.initReplenishWishMenu, "function",
  "initReplenishWishMenu не глобальная функция");
assert.strictEqual(typeof sandbox.syncReplenishWishBtn, "function",
  "syncReplenishWishBtn не глобальная функция");
assert.ok(jsSrc.includes('q.wish = wish') && jsSrc.includes('q.wish_step ='),
  "replenishQs не передаёт wish/wish_step в запрос");
assert.ok(apiSrc.includes("wish: int = 0"), "в /api/replenish нет параметра wish");
assert.ok(apiSrc.includes("parse_wish_step"), "эндпоинт не валидирует шаг через parse_wish_step");
const { parseWishStep } = sandbox;
const step = (s) => [...parseWishStep(s)];
assert.deepStrictEqual(step("2"), [2, 2], "шаг 2 → [2,2]");
assert.deepStrictEqual(step("2-4"), [2, 4], "шаг 2-4 → [2,4]");
assert.deepStrictEqual(step(""), [1, 1], "пустой шаг → все размеры [1,1]");
assert.deepStrictEqual(step(null), [1, 1], "null → все размеры");
for (const bad of ["0", "-1", "4-2", "a", "2-4-6", "2-", "x-y"]) {
  let threw = false;
  try { parseWishStep(bad); } catch (e) { threw = true; }
  assert.ok(threw, "parseWishStep должен ругаться на " + JSON.stringify(bad));
}

// «Дослать» — колонка плана подсортировки (как PDF) в обоих видах и в Excel.
assert.ok(jsSrc.includes('{ k: "to_sort", label: "Дослать"'),
  "в «По артикулам» нет колонки «Дослать»");
assert.ok((jsSrc.match(/\{ k: "to_sort", label: "Дослать"/g) || []).length === 2,
  "«Дослать» должна быть и в «По артикулам», и в «По размерам»");
assert.ok(jsSrc.includes('to_sort: _footSum(rows, "to_sort")'),
  "в итогах Потребности нет суммы «Дослать»");

// Итоги Потребности: суммы по аддитивным колонкам + среднее по неаддитивным.
// В размерном виде склад/маржа/рентабельность заданы по артикулу целиком и
// повторяются в каждом размере — берём их по уникальным артикулам (иначе 2×/N×).
const footRows = [
  { article: "A", our_stock: 10, our_cost: 100, margin_per_one: 2, margin_pct: 10,
    margin: 10, margin_gross: 12,
    wb_sells: 3, wb_net: 3, wb_ret: 0, wb_qty: 5, sells: 3, returns_qty: 0,
    income: 900, oz_qty: 1 },
  { article: "A", our_stock: 10, our_cost: 100, margin_per_one: 2, margin_pct: 10,
    margin: 10, margin_gross: 12,
    wb_sells: 0, wb_net: 0, wb_ret: 1, wb_qty: 2, sells: 3, returns_qty: 0,
    income: 900, oz_qty: 1 },
  { article: "B", our_stock: 7, our_cost: 200, margin_per_one: 4, margin_pct: 20,
    margin: 20, margin_gross: 25,
    wb_sells: 1, wb_net: 1, wb_ret: 0, wb_qty: 4, sells: 1, returns_qty: 2,
    income: 300, oz_qty: 3 },
];
const fa = sandbox.replenishFooters(footRows);
assert.strictEqual(fa.sells, 7, "итог «Продано, шт» — сумма");
assert.strictEqual(fa.returns_qty, 2, "итог «Возвраты, шт» — сумма");
assert.strictEqual(fa.income, 2100, "итог «К перечислению» — сумма");
assert.strictEqual(fa.oz_qty, 5, "итог «Ozon склад» — сумма");
assert.strictEqual(fa.wb_qty, 11, "итог «WB склад» — сумма");
assert.strictEqual(fa.our_cost.avg, 400 / 3, "итог «Себест-ть» — среднее (≈)");

const fsz = sandbox.replenishSizeFooters(footRows);
assert.strictEqual(fsz.our_stock, 17, "склад по уникальным артикулам (A=10, B=7)");
assert.strictEqual(fsz.margin_per_one.avg, 3, "маржа/шт по уникальным артикулам ((2+4)/2)");
assert.strictEqual(fsz.margin_pct.avg, 15, "рент-сть по уникальным артикулам ((10+20)/2)");
assert.strictEqual(fsz.wb_net, 4, "итог «Продажи WB нетто» — сумма");
assert.strictEqual(fsz.wb_ret, 1, "итог «Возвраты WB» — сумма");
assert.strictEqual(fsz.wb_qty, 11, "итог «WB склад» (размеры) — сумма");
assert.strictEqual(fsz.margin, 30, "итог «Прибыль» по уникальным артикулам");
assert.strictEqual(fsz.margin_gross, 37,
                   "итог «Маржа, до себестоимости» по уникальным артикулам");

// Итоги «WB API ▸ Остатки»: доступно/всего на складах/в пути — сумма.
const sf = sandbox.stockFooters([
  { quantity: 5, quantity_full: 9, in_way: 3 },
  { quantity: 2, quantity_full: 11, in_way: 3 },
]);
assert.strictEqual(sf.quantity, 7, "итог «Кол-во/Доступно» — сумма");
assert.strictEqual(sf.quantity_full, 20, "итог «Всего на складах» — сумма");
assert.strictEqual(sf.in_way, 6, "итог «В пути» — сумма");
assert.strictEqual(sandbox.stockFooters([]), null,
  "пустой срез остатков — без строки «Итого»");
assert.ok(jsSrc.includes("stockFooters(rows), null, colViewPinKeys(\"wb-stock\")"),
  "в «WB API ▸ Остатки» итоги не передаются в pagedTable");
assert.strictEqual((jsSrc.match(/stockFooters\(rows\)/g) || []).length, 4,
  "итоги остатков должны быть во всех трёх таблицах (Остатки, WB, Ozon)");

// Итоги продаж: количество/выручка/к перечислению — суммы.
const slf = sandbox.salesFooters([
  { quantity: 2, revenue: 1000, income: 500 },
  { quantity: 3, revenue: 1500, income: 700 },
]);
assert.strictEqual(slf.quantity, 5, "итог «Продано, шт» — сумма");
assert.strictEqual(slf.revenue, 2500, "итог «Выручка» — сумма");
assert.strictEqual(slf.income, 1200, "итог «К перечислению» — сумма");
assert.strictEqual((jsSrc.match(/salesFooters\(rows\)/g) || []).length, 4,
  "итоги продаж должны быть во всех таблицах продаж (общая, WB, Ozon)");

// Итоги цен: цена за единицу и скидка — среднее (≈).
const pf = sandbox.priceFooters([
  { price: 1000, discounted_price: 900, discount: 10 },
  { price: 2000, discounted_price: 1500, discount: 25 },
]);
assert.strictEqual(pf.price.avg, 1500, "итог «Цена без скидки» — среднее");
assert.strictEqual(pf.discounted_price.avg, 1200, "итог «Цена со скидкой» — среднее");
assert.strictEqual(pf.discount.avg, 17.5, "итог «Скидка, %» — среднее");
assert.ok(pf.discount.pct, "среднее скидки рендерится как процент");
assert.strictEqual((jsSrc.match(/priceFooters\(rows\)/g) || []).length, 3,
  "итоги цен должны быть в WB и Ozon, но не в свёрнутом виде");

// Хранение WB: баркоды/объём/сумма хранения — сумма, цена за баркод — среднее.
const stf = sandbox.storageFooters([
  { barcodes_count: 2, volume: 1.5, storage_price: 3, warehouse_price: 6 },
  { barcodes_count: 1, volume: 2.5, storage_price: 5, warehouse_price: 5 },
]);
assert.strictEqual(stf.barcodes_count, 3, "итог «Баркодов» — сумма");
assert.strictEqual(stf.volume, 4, "итог «Объём, л» — сумма");
assert.strictEqual(stf.warehouse_price, 11, "итог «Сумма хранения» — сумма");
assert.strictEqual(stf.storage_price.avg, 4, "итог «Хранение за баркод» — среднее");

// Наш склад: документы и их строки.
const wdf = sandbox.whDocFooters([
  { total: 100, items_count: 2 }, { total: 50, items_count: 1 },
]);
assert.strictEqual(wdf.total, 150, "итог «Сумма» документа — сумма");
assert.strictEqual(wdf.items_count, 3, "итог «Строк» — сумма");
const wif = sandbox.whDocItemFooters([
  { quantity: 2, price: 100, amount: 200 },
  { quantity: 3, price: 200, amount: 600 },
]);
assert.strictEqual(wif.quantity, 5, "итог «Кол-во» строк — сумма");
assert.strictEqual(wif.amount, 800, "итог «Сумма» строк — сумма");
assert.strictEqual(wif.price.avg, 150, "итог «Цена» строк — среднее");

// Воронка прибыльности: количества/деньги — сумма, проценты/цены — среднее.
const mff = sandbox.marginFunnelFooters([
  { views: 100, orders: 10, revenue: 5000, margin: 1000, margin_pct: 20,
    avg_price: 500, net_cost: 100, nm_id: 111 },
  { views: 200, orders: 20, revenue: 9000, margin: 2000, margin_pct: 22,
    avg_price: 450, net_cost: 200, nm_id: 222 },
]);
assert.strictEqual(mff.views, 300, "итог «Просмотры» — сумма");
assert.strictEqual(mff.revenue, 14000, "итог «Выручка» — сумма");
assert.strictEqual(mff.margin, 3000, "итог «Маржа» — сумма");
assert.strictEqual(mff.margin_pct.avg, 21, "итог «Маржа, %» — среднее");
assert.strictEqual(mff.avg_price.avg, 475, "итог «Ср. цена» — среднее");
assert.strictEqual(mff.net_cost.avg, 150, "итог «Себестоимость» — среднее");
assert.ok(!("nm_id" in mff), "nm_id не суммируется в итогах воронки");

const toSortLabels = ["_REPLENISH_EXPORT", "_REPLENISH_EXPORT_SIZES"].map(
  (n) => (colsJson.dicts[n] || []).find((c) => c.k === "to_sort")?.label);
assert.deepStrictEqual(toSortLabels, ["Дослать", "Дослать"],
  "в Excel-словарях columns.json нет колонки «Дослать» (article + sizes)");

// Поля карточки PDF = колонки «Вида таблицы» (отдельного списка галочек нет).
const pdfColsOf = sandbox.replenishPdfCols;
assert.ok(!jsSrc.includes("Поля в карточке"),
  "дубль «Поля в карточке» убран из меню PDF");
assert.ok(jsSrc.includes("Поля карточки — колонки во «Вид таблицы»"),
  "в меню PDF осталась подсказка про «Вид таблицы»");
assert.strictEqual(pdfParams().photoCount, 6, "по умолчанию 6 фото на карточку");
assert.ok(!("cols" in pdfParams()),
  "сохранённый когда-то ключ cols больше не читается");
assert.strictEqual(sandbox.colViewState("replenish", "article").name, true,
  "«Наименование» видимо по умолчанию");
assert.ok(pdfColsOf().includes("wb_sells"), "новая «Продано WB» видна по умолчанию");
assert.ok(!pdfColsOf().includes("article"), "артикул печатаётся отдельной строкой");
sandbox.localStorage.setItem("replenishCols_article",
  JSON.stringify({ name: false, wb_sells: false }));
const colsHidden = pdfColsOf();
assert.ok(!colsHidden.includes("name"), "выключенная колонка ушла из карточки");
assert.ok(!colsHidden.includes("wb_sells"), "…в том числе новая «Продано WB»");
assert.ok(colsHidden.includes("demand"), "остальные видимые колонки остались");
sandbox.localStorage.removeItem("replenishCols_article");
sandbox.localStorage.setItem("replenishCols_sizes", JSON.stringify({ name: false }));
assert.ok(pdfColsOf().includes("name"),
  "состояние вида «По размерам» не влияет на карточку PDF");
sandbox.localStorage.removeItem("replenishCols_sizes");
savePdfParams({ cols: ["demand"], photoCount: 4 });
assert.strictEqual(pdfParams().photoCount, 4, "выбранное число фото запоминается");
assert.ok(pdfColsOf().includes("name"), "старый cols не перекрывает «Вид таблицу»");
savePdfParams({});
assert.strictEqual(pdfParams().photoCount, 6, "после сброса — снова 6 фото по умолчанию");

// Режим «для поставщика»: галка в меню PDF, параметр supplier в URL.
assert.strictEqual(pdfParams().supplier, false, "режим поставщика по умолчанию выключен");
savePdfParams({ supplier: true });
assert.strictEqual(pdfParams().supplier, true, "галка поставщика читается из localStorage");
savePdfParams({ supplier: "yes" });
assert.strictEqual(pdfParams().supplier, false, "нестроковое true не включает режим");
savePdfParams({});
assert.strictEqual(pdfParams().supplier, false, "сброс выключает режим поставщика");
assert.ok(jsSrc.includes("Для поставщика (без аналитики)"),
  "в меню PDF есть галка «Для поставщика»");
assert.ok(jsSrc.includes('params.set("supplier", p.supplier ? 1 : 0)'),
  "URL PDF содержит параметр supplier");

// PDF из Excel: дропзона в меню, распознавание файла, сводка предпросмотра.
const { isExcelFileName, replenishExcelSummary } = sandbox;
assert.strictEqual(isExcelFileName("potrebnost_2026-09-01_2026-09-30.xlsx"), true,
  "выгрузка .xlsx распознаётся");
assert.strictEqual(isExcelFileName("FILE.XLSX"), true, "расширение без учёта регистра");
assert.strictEqual(isExcelFileName("old.xls"), false, "старый .xls не принимается");
assert.strictEqual(isExcelFileName("table.csv"), false, "csv не принимается");
assert.strictEqual(isExcelFileName(""), false, "пустое имя — не файл");
const excelSum = replenishExcelSummary({
  name: "правки.xlsx",
  meta: { count: 57, unknown: ["Заметки"], dropped: 2, truncated: 1 },
});
assert.ok(excelSum.includes("правки.xlsx") && excelSum.includes("57"),
  "сводка называет файл и число карточек");
assert.ok(excelSum.includes("Заметки"), "сводка показывает нераспознанные колонки");
assert.ok(excelSum.includes("без артикула"), "сводка считает строки без артикула");
assert.ok(excelSum.includes("обрезано"), "сводка считает обрезанные строки");
assert.ok(jsSrc.includes('"/api/replenish/import-excel"'),
  "app.js отправляет файл на /api/replenish/import-excel");
assert.ok(jsSrc.includes("JSON.stringify({ rows: x.rows, source: x.name })"),
  "PDF из файла грузится POST-ом со строками");
assert.ok(jsSrc.includes('accept = ".xlsx'), "file input принимает только xlsx");
assert.ok(jsSrc.includes("Excel с правками: перетащите файл сюда"),
  "дропзона есть в меню PDF");
assert.ok(jsSrc.includes('"Скачать PDF из Excel"'),
  "кнопка подписывает режим файла");
assert.ok(apiSrc.includes('@router.post("/replenish/import-excel")'),
  "в app/api/ есть POST /replenish/import-excel");
assert.ok(apiSrc.includes('@router.post("/export/replenish/pdf")'),
  "в app/api/ есть POST /export/replenish/pdf для строк файла");
assert.ok(apiSrc.includes("apply_sort_budget"),
  "бюджет «Итого дослать» применяется в PDF-сборке");
const excelCss = fs.readFileSync(process.argv[5], "utf8"); // cssSrc объявится ниже
if (!/\.pdf-drop\s*\{/.test(excelCss)) throw new Error("нет CSS-правил для .pdf-drop");
if (!excelCss.includes(".pdf-x-info")) throw new Error("нет CSS карточки загруженного файла");
const uiVer = (jsSrc.match(/const UI_VERSION = "(\d+)"/) || [])[1];
assert.ok(uiVer, "app.js объявляет UI_VERSION");
assert.ok(htmlSrc.includes("app.js?v=" + uiVer),
  "index.html подключает app.js v" + uiVer + " (бамп UI_VERSION забыл в index.html?)");
assert.ok(!htmlSrc.includes("autoreload.js"),
  "index.html не подключает autoreload.js: страницу обновляет только пользователь");

assert.ok(["ticketDraft", "draftModal", "draftModalTitle", "draftText", "draftSave"]
  .every((id) => htmlSrc.includes('id="' + id + '"')),
  "вкладка «Тикеты» содержит окно черновика");
assert.ok(jsSrc.includes('apiPost("/tickets/draft"') && jsSrc.includes("copyTicketDraft(")
  && jsSrc.includes('data-act="edit-draft"') && jsSrc.includes('/draft", { text }'),
  "окно черновика сохраняет, копирует и редактирует черновик");
assert.ok(apiSrc.includes('@router.post("/tickets/draft")')
  && apiSrc.includes('@router.post("/tickets/{tid}/draft")')
  && apiSrc.includes('@router.post("/tickets/{tid}/promote")')
  && apiSrc.includes('@router.post("/tickets/{tid}/discard")'),
  "бэкенд тикетов: draft/update/promote/discard");

// «Массовые действия → Обновить аналитику на диск»: чекбокс + прокидка дат.
assert.ok(htmlSrc.includes('id="batchAnalytics"'),
  "в меню массовых действий есть чекбокс batchAnalytics");
assert.ok(/id="batchAnalytics"[^>]*\bchecked\b/.test(htmlSrc),
  "«Обновить аналитику на диск» включён по умолчанию");
assert.ok(jsSrc.includes('"analytics"') && jsSrc.includes('"batchAnalytics"'),
  "batchActions() знает про действие analytics");
assert.ok(/for \(const id of \["batchRefresh", "batchPromotions", "batchRecalc", "batchApply", "batchMinpromo", "batchAnalytics", "batchDetailCheck", "batchPacking"\]\)/.test(jsSrc),
  "initBatchMenu подписывает batchAnalytics/batchDetailCheck/batchPacking на updateBatchHint");
assert.ok(jsSrc.includes("const per = batchPeriodRange();") &&
  jsSrc.includes("date_from: per.date_from, date_to: per.date_to"),
  "startBatch передаёт период массовых действий (из шапки или выбранный в меню)");

// «Массовые действия»: период виден до запуска и выбирается прямо в меню.
assert.ok(htmlSrc.includes('id="batchPeriod"'),
  "в меню массовых действий есть селектор периода");
assert.ok(htmlSrc.includes('<option value="" selected>Как в шапке</option>'),
  "по умолчанию период массовых действий берётся из шапки");
assert.ok(htmlSrc.includes('<option value="30">Последний месяц</option>'),
  "в меню есть пресет «Последний месяц»");
assert.ok(jsSrc.includes("function presetRange(days)") &&
  jsSrc.includes("function batchPeriodRange()") &&
  jsSrc.includes("function batchPeriodLabel(r)"),
  "есть общий presetRange и batchPeriodRange/batchPeriodLabel");
assert.ok(jsSrc.includes('"Период: " + batchPeriodLabel(per)'),
  "подсказка у кнопки «Запустить» показывает точный период");
assert.ok(jsSrc.includes("presetRange(30)"),
  "шапка по умолчанию — последние 30 дней (явный пресет «Последний месяц»)");
const pr30 = sandbox.presetRange(30);
assert.ok(/^\d{4}-\d{2}-\d{2}$/.test(pr30.date_from) && /^\d{4}-\d{2}-\d{2}$/.test(pr30.date_to),
  "presetRange возвращает ISO-даты");
assert.strictEqual((new Date(pr30.date_to) - new Date(pr30.date_from)) / 864e5 + 1, 30,
  "presetRange(30) — окно ровно 30 дней включительно");
assert.strictEqual(sandbox.batchPeriodLabel({ date_from: "2026-09-23", date_to: "2026-10-22" }),
  "23.09.2026 — 22.10.2026", "batchPeriodLabel форматирует даты как ДД.ММ.ГГГГ");

// «Массовые действия → Проверить пропущенные детализации».
assert.ok(htmlSrc.includes('id="batchDetailCheck"'),
  "в меню массовых действий есть чекбокс batchDetailCheck");
assert.ok(/id="batchDetailCheck"[^>]*\bchecked\b/.test(htmlSrc),
  "«Проверить пропущенные детализации» включён по умолчанию");
assert.ok(jsSrc.includes("detail_check: \"batchDetailCheck\""),
  "batchActions() знает про действие detail_check");
assert.ok(jsSrc.includes('s.action === "detail_check"') && jsSrc.includes("s.details"),
  "stepHtml показывает периоды пропущенных детализаций");
assert.ok(apiSrc.includes("date_from=payload.get(\"date_from\")"),
  "api /batch/run прокидывает date_from в сервис");
assert.ok(jsSrc.includes("Файлы аналитики будут перезаписаны"),
  "подсказка про перезапись файлов аналитики");

// «Массовые действия → Упаковочный лист на диск».
assert.ok(htmlSrc.includes('id="batchPacking"'),
  "в меню массовых действий есть чекбокс batchPacking");
assert.ok(/id="batchPacking"[^>]*\bchecked\b/.test(htmlSrc),
  "«Упаковочный лист на диск» включён по умолчанию");
assert.ok(jsSrc.includes('packing: "batchPacking"'),
  "batchActions() знает про действие packing");
assert.ok(jsSrc.includes("Упаковочный лист будет записан на Google Drive"),
  "подсказка про запись упаковочного листа на Диск");

// «Массовые действия»: строка «Последняя загрузка» и история прогонов.
assert.ok(htmlSrc.includes('id="batchLast"') && htmlSrc.includes('id="batchLastVal"'),
  "в меню массовых действий есть строка «Последняя загрузка»");
assert.ok(jsSrc.includes('api("/batch/history?limit=1")'),
  "loadBatchLast берёт последний прогон из /batch/history");
assert.ok(jsSrc.includes("function openBatchRun(") && jsSrc.includes("batchViewOnly"),
  "клик по «Последней загрузке» открывает подробности без опроса");
assert.ok(apiSrc.includes('@router.get("/batch/history")'),
  "есть эндпоинт GET /batch/history");

// Массовые действия: полный план виден сразу + прогресс-полоса.
assert.ok(/CAB_STATUS = \{ pending:/.test(jsSrc),
  "CAB_STATUS знает статус pending («ожидание»)");
assert.ok(jsSrc.includes("refreshBar") && jsSrc.includes("refreshBarFill"),
  "renderRefreshBar обновляет полосу прогресса");
assert.ok(jsSrc.includes("renderRefreshBar(done, total)"),
  "renderRefresh считает общий прогресс и рисует полосу");
assert.ok(/refresh-step\s*' \+ s\.status/.test(jsSrc) ||
  jsSrc.includes("refresh-step ' + s.status"),
  "шаги рисуются с классом своего статуса (pending/running/ok/failed)");
assert.ok(htmlSrc.includes('id="refreshBar"'),
  "в модалке есть полоса прогресса refreshBar");

// Автопилот: последнее применение — в зелёной строке состояния, а не плашкой
// в тулбаре (длинный текст раздвигал кнопки).
assert.ok(!htmlSrc.includes('id="pricingLastApply"'),
  "в тулбаре автопилота нет плашки последнего применения");
assert.ok(jsSrc.includes("refreshPricingLastApply") &&
  jsSrc.includes('"/pricing/last-apply?mp="'),
  "app.js грузит /pricing/last-apply по активному маркетплейсу");
assert.ok(jsSrc.includes("fmtLastApplyFull") && jsSrc.includes("lastApplyStatusText"),
  "есть полный формат последнего применения для строки состояния");
assert.ok(jsSrc.includes('"применений ещё не было"'),
  "пустой журнал применения сообщается в строке состояния");
assert.ok(/refreshPricingLastApply\("wb"\)/.test(jsSrc) &&
  /refreshPricingLastApply\("ozon"\)/.test(jsSrc),
  "renderPricing и renderPricingOzon обновляют последнее применение своего МП");
assert.strictEqual((jsSrc.match(/summary \+= " · " \+ lastApplyStatusText\(\);/g) || []).length, 2,
  "последнее применение добавляется в сводку WB и Ozon");

// T-101: вместо журнала решений — история изменений (снимки двух применений).
assert.ok(htmlSrc.includes("История изменений") && !htmlSrc.includes("Журнал решений"),
  "под таблицей автопилота — «История изменений», а не «Журнал решений»");
assert.ok(jsSrc.includes('api("/pricing/apply-history?runs=2")'),
  "app.js грузит снимки последних применений из /pricing/apply-history");
assert.ok(jsSrc.includes("function applyHistSummary") &&
  jsSrc.includes("function applyHistHeaders") &&
  jsSrc.includes("function renderApplyHistory"),
  "история изменений рисуется по снимкам: сводка, колонки, блоки применений");

// Пустое состояние автопилота: «все строки скрыл фильтр» ≠ «нет данных».
assert.ok(/function pricingEmptyText\(/.test(jsSrc),
  "есть helper pricingEmptyText для пустого состояния автопилота");
assert.ok(jsSrc.includes("скрыты фильтром «Скрыть"),
  "пустая таблица объясняет, что строки скрыл фильтр «Скрыть держать/пропустить»");
assert.strictEqual((jsSrc.match(/emptyText: pricingEmptyText\(/g) || []).length, 2,
  "пустое состояние передаётся в таблицу автопилота WB и Ozon");
assert.ok(/st\.emptyText = opts\.emptyText/.test(jsSrc),
  "pagedTable умеет кастомный текст пустого состояния");

// T-64: кулдаун виден в таблице, «решений» не считает строки в кулдауне,
// а результат применения не теряется при перерисовке.
assert.ok(/function pricingApplyable\(/.test(jsSrc),
  "есть helper pricingApplyable: решение + не кулдаун");
assert.ok((jsSrc.match(/filter\(pricingCanApply\)|filter\(pricingApplyable\)/g) || []).length >= 4,
  "счётчик «решений», кнопка и apply-функции фильтруют по применимости с исключениями");
assert.ok((jsSrc.match(/\(applyNote \? applyNote \+ " · " : ""\)/g) || []).length === 2,
  "результат применения выводится первым в сводке WB и Ozon");
assert.ok(/async function renderPricing\(apply, applyNote\)/.test(jsSrc) &&
  /async function renderPricingOzon\(apply, applyNote\)/.test(jsSrc),
  "renderPricing/renderPricingOzon принимают текст применения");
assert.strictEqual((jsSrc.match(/renderPricing\(false, j\.note \|\| ""\)/g) || []).length, 2,
  "applyPricing/applyPricingOzon передают note в перерисовку");
assert.ok(jsSrc.includes("Все рекомендации в кулдауне"),
  "кнопка «Применить» объясняет, что все строки в кулдауне");

// Чекбоксы исключения из WB-применения: состояние хранится по артикулу и
// переживает фильтрацию/пересчёт; Ozon и строки в кулдауне не затрагиваются.
{
  const { pricingExcludedKey, pricingIsExcluded, pricingSetExcluded,
          pricingSetExcludedAll, pricingCanApply, pricingWbRows,
          pricingExcludedCount, pricingSyncExcludeUi } = sandbox;
  const pricingExcludeHeader = vm.runInContext("pricingExcludeHeader", sandbox);
  const pricingHeadersJs = vm.runInContext("pricingHeaders", sandbox);
  sandbox.localStorage.setItem("pricing-mp", "wb");
  assert.strictEqual(JSON.stringify(pricingHeadersJs.slice(0, 3).map((h) => h.k)),
    JSON.stringify(["article", "nm_id", "_excl"]),
    "чекбокс стоит сразу после «Артикул WB»");
  assert.ok(pricingHeadersJs[0].pinned && pricingHeadersJs[1].pinned &&
            pricingExcludeHeader.pinned,
    "артикул, артикул WB и чекбокс закреплены по умолчанию");
  assert.ok(jsSrc.includes("if (pin0.includes(k))"),
    "закреплённые колонки не получают ручку перетаскивания");
  const pxCols = colsJson.tabs.pricing.modes.default.columns;
  assert.strictEqual(pxCols[pxCols.findIndex((c) => c.k === "nm_id") + 1].k, "_excl",
    "в columns.json колонка исключения идёт после nm_id");
  assert.ok(colsJson.tabs.pricing.groups[0].keys.includes("_excl"),
    "колонка исключения входит в группу «Товар» — drag разрешён");
  // Старые сохранения «Вида таблицы» не знают про _excl: миграция ставит его
  // после nm_id и добавляет к уже закреплённым артикулам.
  sandbox.localStorage.setItem("pricingCols_default", JSON.stringify({
    order: ["nm_id", "article", "target_discount"],
    pin: ["article", "nm_id"],
    _excl: true,
  }));
  assert.strictEqual(
    JSON.stringify(sandbox.colViewHeaders("pricing", pricingHeadersJs).slice(0, 3).map((h) => h.k)),
    JSON.stringify(["nm_id", "_excl", "article"]), "миграция порядка старых сохранений");
  assert.strictEqual(JSON.stringify(sandbox.colViewState("pricing").pin),
    JSON.stringify(["article", "nm_id", "_excl"]),
    "чекбокс добавляется к закреплённым «Артикул»/«Артикул WB»");
  sandbox.localStorage.removeItem("pricingCols_default");
  assert.strictEqual(pricingExcludedKey({ article: " abC " }), "ABC",
    "ключ исключения — верхний регистр артикула");
  assert.strictEqual(pricingExcludedKey({ article: "", nm_id: 123 }), "123",
    "без артикула берём nmID");
  const xRows = [
    { article: "X1", action: "LOWER", status: "suggested" },
    { article: "X2", action: "RAISE", status: "suggested" },
    { article: "X3", action: "HALVE", status: "skipped_cooldown" },
  ];
  pricingSetExcludedAll(xRows, false);
  assert.strictEqual(pricingIsExcluded(xRows[0]), false, "по умолчанию строка не исключена");
  pricingSetExcluded(xRows[0], true);
  assert.strictEqual(pricingIsExcluded({ article: "x1" }), true,
    "исключение сохраняется по артикулу после пересчёта");
  assert.strictEqual(pricingCanApply(xRows[0]), false, "исключённая строка не применима");
  assert.strictEqual(pricingCanApply(xRows[1]), true, "остальные строки применимы");
  assert.strictEqual(pricingExcludedCount(xRows), 1, "счётчик исключённых решений");
  assert.deepStrictEqual(pricingWbRows(xRows).map((r) => r.article), ["X2", "X3"],
    "WB-запросы не получают исключённый артикул");
  const cell = pricingExcludeHeader.render(null, xRows[0]);
  assert.ok(cell.includes('data-excl-key="X1"') && cell.includes("checked"),
    "ячейка чекбокса отражает сохранённое исключение");
  const allBox = el(), rowBox = el();
  rowBox.dataset.exclKey = "X1";
  const box = el();
  box.querySelector = () => allBox;
  box.querySelectorAll = () => [rowBox];
  pricingSyncExcludeUi(box, xRows);
  assert.strictEqual(allBox.checked, false, "шапка не отмечена, если исключена не каждая строка");
  assert.strictEqual(allBox.indeterminate, true, "шапка неопределена при частичном выборе");
  assert.strictEqual(rowBox.checked, true, "чекбокс строки синхронизирован с хранилищем");
  pricingSetExcludedAll(xRows, true);
  pricingSyncExcludeUi(box, xRows);
  assert.strictEqual(allBox.checked, true, "шапка отмечает все отфильтрованные строки");
  pricingSetExcludedAll(xRows, false);
  pricingSyncExcludeUi(box, xRows);
  assert.strictEqual(allBox.checked, false, "снятие шапки очищает исключения");
  assert.strictEqual(pricingIsExcluded(xRows[0]), false, "исключение снято");
}

// Ручной сдвиг «Дельты скидки»: число = ±п.п., число с % = относительно.
// Значения хранятся по артикулу и накладываются на свежую рекомендацию.
{
  const { pricingShiftParse, pricingShiftSet, pricingShiftSetAll,
          pricingShiftApply, pricingShiftApplyAll, pricingShiftCount,
          pricingShiftSync, pricingShiftRaw } = sandbox;
  const shiftHeader = vm.runInContext("pricingShiftHeader", sandbox);
  const pricingHeadersJs = vm.runInContext("pricingHeaders", sandbox);
  const shiftKeyName = vm.runInContext("PRICING_SHIFT_KEY", sandbox);
  const di = pricingHeadersJs.findIndex((h) => h.k === "delta_discount");
  assert.strictEqual(pricingHeadersJs[di + 1].k, "_shift",
    "«Дельта сдвиг» стоит сразу после «Дельта скидки»");
  const excludeHeader = vm.runInContext("pricingExcludeHeader", sandbox);
  assert.ok(shiftHeader.noSort && shiftHeader.head.includes("pricing-shift-all") &&
            shiftHeader.head.includes("pricing-shift-clear"),
    "в шапке есть ввод для всех отфильтрованных и кнопка сброса");
  assert.ok(shiftHeader.noFilter && excludeHeader.noFilter &&
            jsSrc.includes("if (c.noFilter)") && jsSrc.includes("no-filter-cell"),
    "служебные колонки не получают фильтр под шапкой");
  const pxCols = colsJson.tabs.pricing.modes.default.columns;
  const pxI = pxCols.findIndex((c) => c.k === "delta_discount");
  assert.strictEqual(pxCols[pxI + 1].k, "_shift",
    "в columns.json сдвиг идёт после дельты");
  assert.ok(colsJson.tabs.pricing.groups.some((g) =>
    g.keys.includes("delta_discount") && g.keys.includes("_shift")),
    "сдвиг входит в ту же группу «Вида таблицы», что и дельта");
  // Старые сохранения «Вида таблицы» не знают про _shift.
  sandbox.localStorage.setItem("pricingCols_default", JSON.stringify({
    order: ["article", "nm_id", "_excl", "delta_discount", "target_vis"],
    _excl: true,
  }));
  assert.strictEqual(
    JSON.stringify(sandbox.colViewHeaders("pricing", pricingHeadersJs).map((h) => h.k).slice(0, 6)),
    JSON.stringify(["article", "nm_id", "_excl", "delta_discount", "_shift", "target_vis"]),
    "миграция старого порядка ставит сдвиг после дельты");
  sandbox.localStorage.removeItem("pricingCols_default");

  assert.strictEqual(JSON.stringify(pricingShiftParse("2")),
    JSON.stringify({ pct: false, value: 2 }), "число = п.п.");
  assert.strictEqual(JSON.stringify(pricingShiftParse("-1.5")),
    JSON.stringify({ pct: false, value: -1.5 }), "отрицательный сдвиг в п.п.");
  assert.strictEqual(JSON.stringify(pricingShiftParse("2 п.п.")),
    JSON.stringify({ pct: false, value: 2 }), "явный суффикс п.п.");
  assert.strictEqual(JSON.stringify(pricingShiftParse("50%")),
    JSON.stringify({ pct: true, value: 50 }), "процент = относительный сдвиг");
  assert.strictEqual(pricingShiftParse("мусор"), null, "нечисло игнорируется");

  const mk = (art) => ({
    article: art, action: "LOWER", status: "suggested", price: 1000,
    current_discount: 10, target_discount: 13, delta_discount: 3, target_vis: 870,
  });
  const row = mk("SH1");
  pricingShiftApply(row);
  assert.strictEqual(row.target_discount, 13, "без сдвига рекомендация не меняется");
  pricingShiftSet(row, "2");
  pricingShiftApply(row);
  assert.strictEqual(row.delta_discount, 5, "2 п.п.: дельта 3 → 5");
  assert.strictEqual(row.target_discount, 15, "целевая скидка 13 → 15");
  assert.strictEqual(row.target_vis, 850, "целевая цена пересчитана");
  pricingShiftSet(row, "50%");
  pricingShiftApply(row);
  assert.strictEqual(row.delta_discount, 4.5, "50%: дельта 3 → 4,5");
  assert.strictEqual(row.target_discount, 14.5, "относительный сдвиг применён к базе");
  assert.strictEqual(row.target_vis, 855, "цена подтянута за скидкой");
  assert.strictEqual(sandbox.localStorage.getItem(shiftKeyName),
    JSON.stringify({ SH1: "50%" }), "сдвиг сохранён по артикулу");
  const fresh = mk("sh1");
  pricingShiftApply(fresh);
  assert.strictEqual(fresh.target_discount, 14.5,
    "после пересчёта сдвиг применяется заново, а не суммируется");
  assert.strictEqual(pricingShiftCount([fresh]), 1, "счётчик сдвинутых решений");
  const cell = shiftHeader.render(null, fresh);
  assert.ok(cell.includes('data-shift-key="SH1"') && cell.includes('value="50%"'),
    "ячейка показывает сохранённый сдвиг");
  const shiftedBox = el(), clearBtn = el();
  shiftedBox.dataset.shiftKey = "SH1";
  const box2 = el();
  box2.querySelectorAll = () => [shiftedBox];
  box2.querySelector = (s) => (s === "button.pricing-shift-clear" ? clearBtn : null);
  pricingShiftSync(box2, [fresh]);
  assert.strictEqual(shiftedBox.value, "50%", "значение восстановлено из localStorage после фильтра");
  assert.ok(!shiftedBox.disabled, "поле активно для строки с решением");
  assert.ok(!clearBtn.disabled, "кнопка сброса активна");
  pricingShiftSetAll([fresh], "");
  pricingShiftApply(fresh);
  assert.strictEqual(fresh.target_discount, 13, "сброс возвращает рекомендацию сервера");
  assert.strictEqual(fresh.delta_shift, undefined, "пометка сдвига убрана из строки");
  pricingShiftSet(fresh, "200");
  pricingShiftApply(fresh);
  assert.strictEqual(fresh.target_discount, 99, "скидка ограничена потолком WB 99%");
  pricingShiftSetAll([fresh], "");
  pricingShiftSync(box2, [fresh]);
  assert.ok(!clearBtn.disabled, "кнопка сброса не переходит в disabled без сдвигов");

  // Пустые строки («держать», пропуск): сдвиг считается от текущей скидки и
  // превращает строку в активное решение, иначе «Применить» её проигнорирует.
  const hold = {
    article: "HOLD1", action: "HOLD", status: "hold", reason: "спрос",
    price: 1000, current_discount: 10,
    target_discount: null, delta_discount: null, target_vis: null,
  };
  pricingShiftApply(hold);
  assert.strictEqual(hold.target_discount, null, "без сдвига «держать» остаётся пустым");
  assert.strictEqual(hold.action, "HOLD", "без сдвига действие не меняется");
  assert.ok(shiftHeader.render(null, hold).includes("pricing-shift-inp"),
    "поле сдвига доступно и у строки без решения");
  pricingShiftSet(hold, "2");
  pricingShiftApply(hold);
  assert.strictEqual(hold.target_discount, 12, "число: 10% + 2 п.п. = 12%");
  assert.strictEqual(hold.delta_discount, 2, "дельта появилась из пустой");
  assert.strictEqual(hold.action, "LOWER", "рост скидки = снижение цены");
  assert.strictEqual(hold.status, "suggested", "строка стала активной для применения");
  assert.ok(hold.reason.includes("ручной сдвиг"), "причина помечает ручное включение");
  assert.strictEqual(pricingShiftCount([hold]), 1, "сдвинутая «держать» учитывается в счётчике");
  pricingShiftSet(hold, "50%");
  pricingShiftApply(hold);
  assert.strictEqual(hold.target_discount, 15, "процент: 10% × 1,5 = 15%");
  assert.strictEqual(hold.delta_discount, 5, "дельта 5 п.п. от текущей скидки");
  pricingShiftSet(hold, "-50%");
  pricingShiftApply(hold);
  assert.strictEqual(hold.target_discount, 5, "отрицательный процент: 10% × 0,5 = 5%");
  assert.strictEqual(hold.action, "RAISE", "снижение скидки = повышение цены");
  pricingShiftSet(hold, "200");
  pricingShiftApply(hold);
  assert.strictEqual(hold.target_discount, 99, "скидка из пустой строки ограничена 99%");
  pricingShiftSetAll([hold], "");
  pricingShiftApply(hold);
  assert.strictEqual(hold.target_discount, null, "сброс возвращает пустую рекомендацию");
  assert.strictEqual(hold.action, "HOLD", "сброс возвращает действие «держать»");
  assert.strictEqual(hold.reason, "спрос", "сброс возвращает исходную причину");
  assert.ok(jsSrc.includes('r._shiftBase.target == null') &&
            jsSrc.includes("включено вручную из"),
    "ручное включение «держать» показывается перед отправкой");
  assert.ok(jsSrc.includes('localStorage.setItem("pricing-like-filter"') &&
            jsSrc.includes('localStorage.getItem("pricing-like-filter"'),
    "поиск по артикулу сохраняется между фильтрациями");
  assert.ok(jsSrc.includes("button.pricing-shift-clear") &&
            jsSrc.includes("input.pricing-shift-all"),
    "обработчики шапки сдвига подключены");
}

// Обзор: сравнение за периоды на графиках «Динамика» и «Доход по МП».
assert.ok(htmlSrc.includes('id="btnDashCompare"') && htmlSrc.includes('id="dashComparePanel"'),
  "в фильтрах Обзора есть меню «Сравнить ▾» для периодов");
assert.ok(/"dashboard": \{ btn: "btnDashCompare", panel: "dashComparePanel" \}/.test(jsSrc),
  "CMP_TABS знает вкладку dashboard");
assert.ok(jsSrc.includes('const cmp = cmpQuery("dashboard")'),
  "dashQuery подмешивает cmpQuery(dashboard)");
assert.ok(jsSrc.includes("d.daily_prev") && jsSrc.includes('label: "Пред. период"'),
  "«Динамика за период» рисует прошлый период вторым рядом");
assert.ok(jsSrc.includes("per_marketplace_prev"),
  "«Доход по МП» использует per_marketplace_prev для парных столбцов");
assert.ok(jsSrc.includes("function dashPrevColor"),
  "есть приглушение цвета для прошлого периода");
assert.ok(jsSrc.includes("function paintDashCompareCaption"),
  "подпись окна сравнения выводится в заголовке «Динамика за период»");

assert.ok(htmlSrc.includes('<option value="cab">По связкам</option>'),
  "в разрезе графика «Доход» есть «По связкам»");
assert.ok(jsSrc.includes("function _cabLinksFiltered(mp, force)") &&
  jsSrc.includes("if (!force && !cabCompareOn()) return undefined;") &&
  jsSrc.includes("function cabLinksAll(force)") &&
  jsSrc.includes("function cabLinksFor(mp, force)"),
  "_cabLinksFiltered умеет принудительно брать связки без глобального сравнения");
assert.ok(jsSrc.includes('const dim = $("#chartADim") ? $("#chartADim").value : "mp";'),
  "dashQuery читает разрез графика «Доход»");
assert.ok(/const links = dim === "cab"\s*\n\s*\? \(mp \? cabLinksFor\(mp, true\) : cabLinksAll\(true\)\)/.test(jsSrc),
  "dashQuery включает links для разреза «По связкам» даже без cab-compare");
assert.ok(jsSrc.includes("const owners = Array.from(new Set(rows.map((x) => x.owner)))"),
  "цвета связок назначаются по уникальному владельцу");
assert.ok(jsSrc.includes('if (dim === "cab") {') &&
  jsSrc.includes('allRows.filter((x) => x.owner)') &&
  jsSrc.includes("dashCabColor("),
  "график «Доход» рисует связки с подписью и цветом по владельцу");
assert.ok(jsSrc.includes(': dim === "cab" ? " по связкам"'),
  "подпись графика показывает разрез «по связкам»");
assert.ok(jsSrc.includes('chartDim.addEventListener("change", () => loadTab("dashboard"))') &&
  jsSrc.includes('chartMetric.addEventListener("change", repaintDashCharts)'),
  "смена разреза перезагружает Обзор, смена метрики только перерисовывает график");

// Множественные виды графика «Динамика за период»: столбцы / линия / кривая / область.
assert.ok(htmlSrc.includes('id="chartType"') && htmlSrc.includes('value="smooth"')
  && htmlSrc.includes('value="area"'),
  "виды графика: столбцы, линия, кривая, область");
assert.ok(jsSrc.includes("function dashRgba"),
  "есть dashRgba для полупрозрачной заливки области");
assert.ok(jsSrc.includes('chartType === "smooth"') && jsSrc.includes('chartType === "area"'),
  "paintDashDailyChart учитывает кривую и область");
// Значения по умолчанию для «Динамики за период»: Доход / По неделям / Область.
assert.ok(/<option value="income" selected/.test(htmlSrc),
  "по умолчанию выбран показатель «Доход»");
assert.ok(/<option value="week" selected/.test(htmlSrc),
  "по умолчанию группировка «По неделям»");
assert.ok(/<option value="area" selected/.test(htmlSrc),
  "по умолчанию вид графика «Область»");

// Итоговые суммы в подписи графика + день в метках оси X.
assert.ok(jsSrc.includes("function dashPeriodTotal"),
  "есть dashPeriodTotal для итогов по периоду");
assert.ok(jsSrc.includes("(было ") && jsSrc.includes('m.label + ": " + fmtMoney(cur)'),
  "подпись графика показывает итог текущего и предыдущего периодов");
assert.ok(jsSrc.includes('gran === "month"') && jsSrc.includes('Number(p[2]) + "." + p[1]'),
  "метки оси X содержат день (ДД.ММ) для дневной/недельной группировки");

// Секция «Итого» сворачивается как остальные разделы обзора.
assert.ok(htmlSrc.includes('data-csec="hero"') && htmlSrc.includes('class="dash-sec dash-hero"'),
  "секция Итого оформлена сворачиваемой секцией обзора");

// Быстрый выбор периода (пресеты) у пар дат «С … по …».
assert.ok(htmlSrc.includes('id="fPreset"') && htmlSrc.includes('id="dashPreset"'),
  "в шапке и дашборде есть пресеты периода");
assert.ok(htmlSrc.includes("Последние 2 недели") && htmlSrc.includes("Последний месяц")
  && htmlSrc.includes("Последний квартал") && htmlSrc.includes("Последний год"),
  "пресеты: 2 недели / месяц / квартал / год");
assert.ok(jsSrc.includes("function initDatePreset"),
  "есть initDatePreset для пар дат");
assert.ok(jsSrc.includes('initDatePreset("fPreset", "fFrom", "fTo"')
  && jsSrc.includes('initDatePreset("dashPreset", "dashFrom", "dashTo"'),
  "пресеты подключены к шапке и к дашборду");

// Список «Артикулы» на «Детализация Продаж WB»: текст + Excel, как меню PDF.
const { marginArtsList, setMarginArts, marginArtsParam } = sandbox;
setMarginArts([" tst-1 ", "TST-1", "", "2001"]);
assert.strictEqual(marginArtsParam(), "tst-1,2001",
  "список артикулов: trim + dedup без учёта регистра");
setMarginArts(["a", "b", "c"]);
assert.strictEqual(marginArtsList().length, 3, "список читается из localStorage");
setMarginArts([]);
assert.strictEqual(marginArtsParam(), "", "пустой список не добавляет параметр articles");
setMarginArts(Array.from({ length: 3100 }, (_, i) => "A" + i));
assert.strictEqual(marginArtsList().length, 3000, "список ограничен 3000 значениями");
setMarginArts([]);
assert.ok(jsSrc.includes("articles: marginArtsParam() || undefined"),
  "renderMarginDetail получает параметр articles из списка");
assert.ok(jsSrc.includes('"/api/margin/articles-import"'),
  "Excel со списком грузится на /api/margin/articles-import");
assert.ok(apiSrc.includes('@router.post("/margin/articles-import")'),
  "в app/api/ есть POST /margin/articles-import");
assert.ok(htmlSrc.includes('id="btnMarginDetailArts"') &&
  htmlSrc.includes('id="marginDetailArtsPanel"'),
  "в панели «Детализация Продаж WB» есть меню «Артикулы»");
assert.ok(jsSrc.includes("initMarginArtsMenu();"), "меню «Артикулы» инициализируется");
assert.ok(excelCss.includes(".margin-arts-text"), "есть CSS для поля списка артикулов");

// Упаковочный лист: тот же список «Артикулы», настройки и экспорт в Excel.
assert.ok(htmlSrc.includes('id="btnPackingArts"') &&
  htmlSrc.includes('id="packingArtsPanel"'),
  "в «Упаковочном листе» есть меню «Артикулы» как в детализациях");
assert.ok(htmlSrc.includes('id="btnPackingSettings"') &&
  htmlSrc.includes('id="packingSettingsPanel"') &&
  htmlSrc.includes('id="packingFrom"') && htmlSrc.includes('id="packingTo"') &&
  htmlSrc.includes('id="packingTargetDays"') && htmlSrc.includes('id="packingIncludeOzon"'),
  "период, горизонт запаса и Ozon перенесены в меню «Настройки»");
assert.ok(htmlSrc.includes('id="btnPackingExport"') &&
  jsSrc.includes("async function downloadPackingExcel"),
  "в «Упаковочном листе» есть экспорт черновика в Excel");
assert.ok(jsSrc.includes('"/api/packing/export"') &&
  apiSrc.includes('@router.post("/packing/export")'),
  "экспорт черновика оформлен отдельным API");
assert.ok(jsSrc.includes("function packingMsg") &&
  jsSrc.includes("setStatus(text || \"\", { error: isErr })"),
  "статус черновика пишется в шапку и сохраняет пагинацию");
assert.ok(jsSrc.includes('"packingArticles":') &&
  htmlSrc.includes('id="packingPreset"'),
  "список артикулов и пресет периода зарегистрированы");
assert.ok(htmlSrc.includes('id="btnPackingSettings"') &&
  htmlSrc.includes('>Настройки ▾</button>') &&
  jsSrc.includes("function packingSettingsLabel") &&
  jsSrc.includes('return "Настройки: " + period'),
  "подпись «Настройки» динамическая, в стиле «Сравнения: 2 поля · 2 периода ▾»");

// Всплывающие комментарии: текст можно выделить и скопировать — подсказка
// не исчезает, как только курсор сошёл с заголовка/иконки «?».
assert.ok(jsSrc.includes("function _hdrTipInside(el)"),
  "подсказка заголовка понимает, что курсор внутри неё");
assert.ok(jsSrc.includes("initHeaderTip();"),
  "initHeaderTip подключён в DOMContentLoaded — title-подсказки в тёмном окошке");
assert.ok(jsSrc.includes("function _hdrTipHasSelection()"),
  "подсказка не прячется, пока её текст выделен");
assert.ok(jsSrc.includes("setTimeout(hideHeaderTip, 250)"),
  "у подсказки заголовка есть задержка скрытия");
assert.ok(jsSrc.includes('_hdrTipEl.addEventListener("mouseover", _cancelHdrTipHide)'),
  "курсор внутри подсказки отменяет скрытие");
assert.ok(jsSrc.includes("function _tipNodeFor(el)") &&
  jsSrc.includes('t.dataset.tipFromTitle = "1"'),
  "подсказки кнопок/селекторов берутся из title и показываются как у заголовков");
assert.ok(jsSrc.includes("function _restoreTipTitle(n)") &&
  jsSrc.includes("_restoreTipTitle(_hdrTipNode)"),
  "title возвращается на место после скрытия подсказки");
assert.ok(/#hdrTip\s*\{[^}]*pointer-events:\s*auto/.test(excelCss),
  "#hdrTip принимает курсор (pointer-events: auto)");
assert.ok(/\.tip \.tip-text\s*\{[^}]*user-select:\s*text/.test(excelCss),
  "текст подсказок «?» можно выделить");
assert.ok(/\.reason-cell \.tip-text\s*\{[^}]*user-select:\s*text/.test(excelCss),
  "полная «Причина» в подсказке тоже выделяется");
assert.ok(excelCss.includes("transition: opacity .12s ease, visibility 0s linear .3s"),
  "подсказки «?» прячутся с задержкой, а не мгновенно");

// Расширенный поиск «*»: клиентский likeMatch должен совпадать с серверным.
const LIKE_CASES = [
  // базовый пример пользователя
  ["артикул-1-12-blue", "тику*12", true],
  ["новыйАртикул12-1", "тику*12", true],
  // порядок фрагментов значим
  ["ABC12XYZ", "abc*12*xyz", true],
  ["xyz12abc", "abc*12*xyz", false],
  // звёздочка может закрывать несколько фрагментов и пустое место
  ["01597-300-5-GREEN", "01597*GREEN", true],
  ["GREEN-01597", "01597*GREEN", false],
  ["abc", "a*c", true],
  ["ac", "a*c", true],
  ["abc", "*", true],
  // регистр не важен
  ["TIE-CORE-BLACK", "tie*black", true],
  ["tie-core-black", "TIE*BLACK", true],
  // «%» и «_» — литералы, а не спецсимволы (как на сервере)
  ["100% хлопок", "100%", true],
  ["1000 символов", "100%", false],
  ["002юбка_шорты", "юбка_шорты", true],
  ["002юбкаXшорты", "юбка_шорты", false],
  // regex-метасимволы в пользовательском вводе — литералы
  ["a.b", "a.b", true],
  ["aXb", "a.b", false],
  ["a(b)c", "a(b)c", true],
  ["цена $5 (USD)", "цена $5 (usd)", true],
  // пустой запрос = всё подходит
  ["что угодно", "", true],
  ["что угодно", "   ", true],
  // якоря: «^» в начале, «$» в конце (T-67)
  ["SK-MI-N30", "^S*N30$", true],
  ["SK-MI-N30-2", "^S*N30$", false],
  ["SK-MI-N30", "^s", true],
  ["XSK-MI-N30", "^s", false],
  ["SK-MI-N30", "n30$", true],
  ["SK-MI-N30-2", "n30$", false],
  ["abc", "^abc$", true],
  ["abcd", "^abc$", false],
  // без якорей — прежняя подстрока
  ["SK-MI-N30-2", "N30", true],
  ["sk035-n30-mink-white", "S*N30*MINK", true],
  ["sk035-n30-mink-white", "^s*N30*mink$", false],
  // «$» внутри строки — литерал (это не хвостовой якорь)
  ["цена $5", "$5", true],
  ["цена 5", "$5", false],
  // пустое тело после снятия якорей = без фильтра
  ["что угодно", "^", true],
  ["что угодно", "$", true],
  ["что угодно", "^$", true],
];

let likeFail = 0;
for (const [hay, query, want] of LIKE_CASES) {
  const got = likeMatch(hay, query);
  if (got !== want) {
    likeFail++;
    console.error(`  likeMatch FAIL: ${JSON.stringify(hay)} ~ ${JSON.stringify(query)} => ${got}, ожидалось ${want}`);
  }
}
// null/undefined не должны падать
if (likeMatch(null, "abc") !== false) { likeFail++; console.error("  likeMatch FAIL: null haystack"); }
if (likeMatch("abc", null) !== true) { likeFail++; console.error("  likeMatch FAIL: null query"); }
// кэш не должен ломать результат при >200 разных запросах.
// haystack подбирается под запрос (иначе «арт*0» = false по смыслу: в
// «артикул-12» нет «0»), плюс отдельная негативная проверка после очистки.
for (let i = 0; i < 250; i++) {
  if (!likeMatch("артикул-" + i, "арт*" + i)) {
    likeFail++;
    console.error(`  likeMatch FAIL: cache (i=${i})`);
    break;
  }
}
if (likeMatch("артикул-12", "арт*0")) {
  likeFail++;
  console.error("  likeMatch FAIL: negative after cache clear");
}
if (likeFail) throw new Error(`${likeFail} ошибок likeMatch`);

// T-67: якоря проверяются по каждому полю отдельно, а не по склейке
// «артикул + название» (иначе «$» упирался бы в конец названия).
const FIELDS_CASES = [
  [["SK-MI-N30", "Товар N30"], "^sk*", true],
  [["SK-MI-N30", "Товар N30"], "^Товар", true],
  [["SK-MI-N30", "Товар N30"], "^N30", false],
  [["SK-MI-N30", "Товар N3"], "n30$", true],
  [["SK-MI", "N30"], "MI N30$", false],
  [["SK-MI", "N30"], "^SK-MI$", true],
  [["SK-MI", "N30"], "^N30$", true],
  [["SK-MI", "N30"], "^SK-MI N30$", false],
  [[null, "N30"], "^n30$", true],
  [[null, null], "^$", true],
  // без якорей — прежняя склейка (запрос может пересекать границу полей)
  [["SK-MI", "N30"], "MI N30", true],
];
let fieldsFail = 0;
for (const [fields, query, want] of FIELDS_CASES) {
  const got = likeMatchFields(query, fields);
  if (got !== want) {
    fieldsFail++;
    console.error(`  likeMatchFields FAIL: ${JSON.stringify(fields)} ~ ${JSON.stringify(query)} => ${got}, ожидалось ${want}`);
  }
}
if (!likeMatchFields("", ["SK-MI", "N30"])) {
  fieldsFail++;
  console.error("  likeMatchFields FAIL: пустой запрос");
}
if (fieldsFail) throw new Error(`${fieldsFail} ошибок likeMatchFields`);

// серверные плейсхолдеры подсказывают про «*»
const SEARCH_INPUTS = [
  "salesSearch",
  "marginFunnelLike", "marginOzonDetailLike", "marginDetailLike",
  "pricingLike", "replenishLike", "productsLike",
  "wbCardsLike", "wbStockLike", "wbFunnelLike", "wbSalesLike", "wbDetailLike",
  "wbPricesLike", "wbStorageLike",
  "ozCardsLike", "ozStockLike", "ozPricesLike", "ozRealLike", "ozDetailLike",
];
for (const id of SEARCH_INPUTS) {
  const re = new RegExp(`id="${id}"[^>]*placeholder="([^"]*)"`);
  const m = htmlSrc.match(re);
  if (!m) { console.error(`  placeholder FAIL: нет поля ${id}`); continue; }
  if (!m[1].includes("* = любая часть")) {
    console.error(`  placeholder FAIL: ${id} => ${JSON.stringify(m[1])}`);
  }
  // T-67: подсказка про якоря начала/конца
  if (!m[1].includes("^ = начало") || !m[1].includes("$ = конец")) {
    console.error(`  placeholder anchors FAIL: ${id} => ${JSON.stringify(m[1])}`);
  }
}

// клиентских substring-фильтров по артикулу больше не осталось
const STRAY = [
  /\.toLowerCase\(\)\.includes\(/,
  /\.toLowerCase\(\)\s*$/,
];
for (const re of STRAY) {
  const hits = jsSrc.split("\n").filter((l) => re.test(l) && /article|name/.test(l) && /includes/.test(l));
  if (hits.length) console.error(`  stray substring filter: ${hits.join(" | ")}`);
}

// серверных f"%{...}%" шаблонов для article_like/like больше не осталось
const sqlSrc = apiSrc;
const straySql = sqlSrc.split("\n").filter((l) => /ilike\(f?"%\{/.test(l));
if (straySql.length) console.error(`  stray ilike f-string: ${straySql.join(" | ")}`);

console.log("LIKE_TESTS_OK");

// ─── «Вид таблицы»: поле фильтра по колонкам ────────────────────────────
// Фильтр прячет строки и целые группы, не перерисовывая панель (иначе при
// наборе теряется фокус). Семантика «*» — та же, что в общем поиске.
const { setColViewFilter } = sandbox;
let colviewFail = 0;
const colfail = (msg) => { colviewFail++; console.error("  colview FAIL: " + msg); };
const PANELS = {};
doc.querySelector = (sel) =>
  (typeof sel === "string" && sel.endsWith("ViewPanel") ? PANELS[sel] || el(sel) : el(sel));

const mkRow = (lbl) => ({ dataset: { lbl }, style: { display: "" } });
const vis = (r) => r.style.display !== "none";
const mkGrp = (title) => {
  const g = { dataset: { lbl: title }, style: { display: "" }, rows: [] };
  g.querySelectorAll = (s) => (s === ".colview-row" ? g.rows : []);
  return g;
};
const mkPanel = (rows, grps, hrs) => {
  const p = { rows, grps, hrs, empty: { hidden: true } };
  p.querySelectorAll = (s) =>
    s === ":scope > .colview-row" ? rows :
    s === ".colview-grp" ? grps :
    s === "hr" ? hrs : [];
  p.querySelector = (s) => (s === ".colview-filter-empty" ? p.empty : null);
  return p;
};

const rows = [mkRow("Прибыльность"), mkRow("Воронка Продаж WB"), mkRow("Скидка")];
const g1 = mkGrp("Маркетинг"); g1.rows = [mkRow("ACOS"), mkRow("ДРР")];
const g2 = mkGrp("Логистика"); g2.rows = [mkRow("Хранение"), mkRow("Комиссия")];
const hrs = [{ style: { display: "" } }, { style: { display: "" } }];
PANELS["#marginFunnelViewPanel"] = mkPanel(rows, [g1, g2], hrs);

const cf = (q) => setColViewFilter("margin-funnel", q);

// пустой фильтр — всё видно, разделители на месте, «ничего не найдено» скрыто
cf("");
if (!rows.every(vis)) colfail("пустой фильтр: скрыты строки");
if (!g1.rows.every(vis) || !g2.rows.every(vis)) colfail("пустой фильтр: скрыты группы");
if (!hrs.every((h) => h.style.display === "")) colfail("пустой фильтр: спрятаны разделители");
if (PANELS["#marginFunnelViewPanel"].empty.hidden !== true) colfail("пустой фильтр: видна плашка «Ничего не найдено»");

// substring + «*», регистр не важен
cf("ворон*wb");
if (vis(rows[0]) || !vis(rows[1]) || vis(rows[2])) colfail("ворон*wb: " + JSON.stringify(rows.map((r) => [r.dataset.lbl, r.style.display])));

// совпадение заголовка группы открывает все её строки, соседняя — уходит целиком
cf("ЛОГИСТИКА");
if (!g2.rows.every(vis)) colfail("ЛОГИСТИКА: группа не раскрыта целиком");
if (vis(g1.rows[0]) || vis(g1.rows[1])) colfail("ЛОГИСТИКА: чужая группа видна");
if (g1.style.display !== "none") colfail("ЛОГИСТИКА: чужая группа не скрыта");
if (g2.style.display !== "") colfail("ЛОГИСТИКА: своя группа скрыта");

// частичное совпадение внутри группы: группа остаётся, строки фильтруются
cf("acos");
if (g1.style.display !== "") colfail("acos: группа с совпадением скрыта");
if (!vis(g1.rows[0]) || vis(g1.rows[1])) colfail("acos: строки группы отфильтрованы неверно");
if (g2.style.display !== "none") colfail("acos: группа без совпадений осталась");

// ничего не найдено → все строки скрыты, плашка показана, разделители спрятаны
cf("zzz*");
if (rows.some(vis) || g1.rows.some(vis) || g2.rows.some(vis)) colfail("zzz*: что-то осталось видимым");
if (PANELS["#marginFunnelViewPanel"].empty.hidden !== false) colfail("zzz*: не показана плашка «Ничего не найдено»");
if (!hrs.every((h) => h.style.display === "none")) colfail("zzz*: разделители остались");

// возврат к пустому фильтру восстанавливает всё
cf("");
if (!rows.every(vis) || !g1.rows.every(vis)) colfail("сброс: не всё восстановилось");
if (!hrs.every((h) => h.style.display === "")) colfail("сброс: разделители не вернулись");
if (PANELS["#marginFunnelViewPanel"].empty.hidden !== true) colfail("сброс: плашка осталась");

// фильтр живёт по вкладке: запись для соседнего таба не трогает панель
PANELS["#wbCardsViewPanel"] = mkPanel([mkRow("Прибыльность")], [], [{ style: { display: "" } }]);
cf("ворон*wb");
setColViewFilter("wb-cards", "zzz");
if (vis(rows[0]) || !vis(rows[1])) colfail("изоляция по вкладкам: соседний таб перетёр фильтр");
cf("");

// статика: поле реально собирается в buildColViewMenu и подключено к сеттеру
const CSS_PATH = process.argv[5];const cssSrc = fs.readFileSync(CSS_PATH, "utf8");
const needJs = [
  ['className = "colview-filter"', "в панель не добавляется поле фильтра"],
  ["setColViewFilter(tab, e.target.value)", "input не вызывает setColViewFilter"],
  ['placeholder = "Фильтр колонок… * = любая часть"', "нет подсказки про «*» в поле фильтра"],
  ["row.dataset.lbl = label", "у строки нет data-lbl"],
  ["grp.dataset.lbl = g.title", "у группы нет data-lbl"],
  ["row.dataset.lbl = o.label", "у подстроки группы нет data-lbl"],
];
for (const [needle, msg] of needJs) if (!jsSrc.includes(needle)) colfail(msg);
if ((jsSrc.match(/applyColViewFilter\(tab\)/g) || []).length < 2) {
  colfail("фильтр не применяется после перестройки панели");
}
if (!/\.colview-filter\s*\{/.test(cssSrc)) {
  colfail("нет CSS-правила для .colview-filter");
}
if (colviewFail) throw new Error(`${colviewFail} ошибок фильтра «Вид таблицы»`);

console.log("COLVIEW_FILTER_OK");

// --- «Сравнения» в «Детализации Продаж WB»: поля × периоды ---
const normObj = (o) => JSON.parse(JSON.stringify(o));
lsStore["cmpPeriodState"] = JSON.stringify({
  "margin-detail": {
    fields: ["margin", "sells"],
    periods: [{ mode: "prev" }, { mode: "year", year: "2025" }],
  },
});
assert.deepStrictEqual(normObj(sandbox.cmpQuery("margin-detail")), {
  compare: 1, compare_fields: "sells,margin",
  compare_periods: "prev,year:2025",
}, "cmpQuery margin-detail: поля не в порядке справочника или периоды потеряны");
assert.ok(sandbox.cmpButtonLabel("margin-detail").indexOf("2 поля · 2 периода") >= 0,
  "кнопка не показывает количество полей/периодов: " + sandbox.cmpButtonLabel("margin-detail"));

lsStore["cmpPeriodState"] = JSON.stringify({
  "margin-detail": { mode: "custom", from: "2025-01-01", to: "2025-03-31" },
});
assert.deepStrictEqual(normObj(sandbox.cmpQuery("margin-detail")), {
  compare: 1, compare_fields: "margin_gross,margin",
  compare_periods: "custom:2025-01-01:2025-03-31",
}, "старое состояние {mode,from,to} не мигрировало в один период");

lsStore["cmpPeriodState"] = JSON.stringify({
  "margin-detail": { fields: ["margin"], periods: [{ mode: "custom" }] },
});
assert.deepStrictEqual(normObj(sandbox.cmpQuery("margin-detail")), {},
  "произвольный период без дат не должен включать сравнение");

lsStore["cmpPeriodState"] = JSON.stringify({ "margin-detail": { mode: "" } });
assert.deepStrictEqual(normObj(sandbox.cmpQuery("margin-detail")), {},
  "выключенное сравнение не должно давать параметров");
assert.strictEqual(sandbox.cmpButtonLabel("margin-detail"), "Сравнения ▾");

// панель собирается без DOM-ошибок: 13 полей и строки периодов
lsStore["cmpPeriodState"] = JSON.stringify({
  "margin-detail": { fields: ["margin"], periods: [{ mode: "prev" }, { mode: "year", year: "2025" }] },
});
let capPanel = null;
doc.getElementById = (id) => {
  const e = el();
  if (id === "marginDetailComparePanel") capPanel = e;
  return e;
};
sandbox.initMarginDetailCompare();
assert.ok(capPanel, "панель «Сравнения» не найдена");
assert.strictEqual(capPanel.children.length, 6, "ожидались блоки: поля, разделитель, периоды, кнопки, разделитель, подсказка");
assert.strictEqual(capPanel.children[0].children.length, 13, "должно быть 13 чекбоксов полей");
assert.strictEqual(capPanel.children[2].children.length, 2, "должно быть 2 строки периодов");
assert.strictEqual(capPanel.children[2].children[0].children.length, 4,
  "в строке периода: режим, год, удаление, даты");
const acts = capPanel.children[3];
assert.strictEqual(acts.children.length, 2, "ожидались кнопки «+ Добавить период» и «Не сравнивать»");
assert.strictEqual(acts.children[0].disabled, false, "«+ Добавить период» доступна при 2 периодах");

// --- Колонки сравнения в «Вид таблицы» ---
// Рендер регистрирует их как динамические: они попадают в порядок/экспорт,
// а скрытие галочкой убирает колонку из таблицы и выгрузки.
const dynHeaders = [
  { k: "cmp1_margin", label: "Прибыль · пред. период" },
  { k: "cmp2_margin", label: "Прибыль · 2025" },
];
const baseMH = [{ k: "article", label: "Артикул" }, { k: "margin", label: "Прибыль" }];
sandbox.setColViewDyn("margin-detail", dynHeaders);
const withDyn = baseMH.concat(dynHeaders);
let hv = sandbox.colViewHeaders("margin-detail", withDyn);
assert.ok(hv.some((h) => h.k === "cmp1_margin"), "колонка сравнения не попала в заголовки таблицы");
assert.ok(sandbox.colViewParam("margin-detail").includes("cmp1_margin"),
  "колонка сравнения не попала в cols экспорта");
lsStore["marginDetailCols"] = JSON.stringify({ cmp1_margin: false });
hv = sandbox.colViewHeaders("margin-detail", withDyn);
assert.ok(!hv.some((h) => h.k === "cmp1_margin"), "скрытая колонка сравнения осталась в таблице");
assert.ok(!sandbox.colViewParam("margin-detail").includes("cmp1_margin"),
  "скрытая колонка сравнения осталась в экспорте");
assert.ok(sandbox.colViewParam("margin-detail").includes("cmp2_margin"),
  "вторая колонка сравнения должна остаться");
delete lsStore["marginDetailCols"];
// секция «Сравнения» в панели «Вид таблицы»
let capV = null;
doc.querySelector = (sel) => {
  if (sel === "#marginDetailViewPanel") {
    if (!capV) capV = el();
    return capV;
  }
  return el();
};
sandbox.buildColViewMenu("margin-detail");
assert.ok(capV, "панель «Вид таблицы» не собралась");
const dynGrp = capV.children.filter((c) => c.className === "colview-grp").pop();
assert.ok(dynGrp, "в «Вид таблицы» нет секции динамических колонок");
assert.strictEqual(dynGrp.children[0].textContent, "Сравнения", "секция сравнения подписана неверно");
assert.strictEqual(dynGrp.children[1].children.length, 2, "в секции сравнения должны быть обе колонки");
// без сравнения секция не нужна
capV.children.length = 0;
sandbox.setColViewDyn("margin-detail", []);
sandbox.buildColViewMenu("margin-detail");
assert.ok(!capV.children.some((c) => c.className === "colview-grp"),
  "без сравнения секции «Сравнения» быть не должно");
assert.ok(jsSrc.includes('setColViewDyn("margin-detail"'),
  "renderMarginDetail не регистрирует динамические колонки");

// --- «Сравнения» в «Воронке Продаж WB» (T-56) ---
lsStore["cmpPeriodState"] = JSON.stringify({
  "margin-funnel": {
    fields: ["margin", "orders", "views"],
    periods: [{ mode: "prev" }, { mode: "year", year: "2025" }],
  },
});
assert.deepStrictEqual(normObj(sandbox.cmpQuery("margin-funnel")), {
  compare: 1, compare_fields: "views,orders,margin",
  compare_periods: "prev,year:2025",
}, "cmpQuery margin-funnel: поля не в порядке справочника или периоды потеряны");
assert.ok(sandbox.cmpButtonLabel("margin-funnel").indexOf("3 поля · 2 периода") >= 0,
  "кнопка воронки не показывает количество полей/периодов: " + sandbox.cmpButtonLabel("margin-funnel"));

lsStore["cmpPeriodState"] = JSON.stringify({
  "margin-funnel": { fields: ["margin"], periods: [{ mode: "custom" }] },
});
assert.deepStrictEqual(normObj(sandbox.cmpQuery("margin-funnel")), {},
  "произвольный период без дат не должен включать сравнение воронки");
assert.strictEqual(sandbox.cmpButtonLabel("margin-funnel"), "Сравнения ▾");

// панель воронки: 14 кураторских полей и строки периодов
lsStore["cmpPeriodState"] = JSON.stringify({
  "margin-funnel": { fields: ["margin"], periods: [{ mode: "prev" }, { mode: "year", year: "2025" }] },
});
let capFunnel = null;
doc.getElementById = (id) => {
  const e = el();
  if (id === "marginFunnelComparePanel") capFunnel = e;
  return e;
};
sandbox.initCmpPanel("margin-funnel");
assert.ok(capFunnel, "панель «Сравнения» воронки не найдена");
assert.strictEqual(capFunnel.children.length, 6, "ожидались блоки: поля, разделитель, периоды, кнопки, разделитель, подсказка");
assert.strictEqual(capFunnel.children[0].children.length, 14, "должно быть 14 чекбоксов полей воронки");
assert.strictEqual(capFunnel.children[2].children.length, 2, "должно быть 2 строки периодов");
assert.strictEqual(capFunnel.children[2].children[0].children.length, 4,
  "в строке периода: режим, год, удаление, даты");

// колонки сравнения воронки в «Вид таблицы» и экспорте
const funnelDyn = [
  { k: "cmp1_orders", label: "Заказы · пред. период" },
  { k: "cmp2_orders", label: "Заказы · 2025" },
];
const baseFH = [{ k: "article", label: "Артикул" }, { k: "orders", label: "Заказы" }];
sandbox.setColViewDyn("margin-funnel", funnelDyn);
const withFunnelDyn = baseFH.concat(funnelDyn);
let hv2 = sandbox.colViewHeaders("margin-funnel", withFunnelDyn);
assert.ok(hv2.some((h) => h.k === "cmp1_orders"), "колонка сравнения воронки не попала в заголовки");
assert.ok(sandbox.colViewParam("margin-funnel").includes("cmp1_orders"),
  "колонка сравнения воронки не попала в cols экспорта");
lsStore["marginFunnelCols"] = JSON.stringify({ cmp1_orders: false });
hv2 = sandbox.colViewHeaders("margin-funnel", withFunnelDyn);
assert.ok(!hv2.some((h) => h.k === "cmp1_orders"), "скрытая колонка сравнения воронки осталась в таблице");
assert.ok(!sandbox.colViewParam("margin-funnel").includes("cmp1_orders"),
  "скрытая колонка сравнения воронки осталась в экспорте");
assert.ok(sandbox.colViewParam("margin-funnel").includes("cmp2_orders"),
  "вторая колонка сравнения воронки должна остаться");
delete lsStore["marginFunnelCols"];

let capVF = null;
doc.querySelector = (sel) => {
  if (sel === "#marginFunnelViewPanel") {
    if (!capVF) capVF = el();
    return capVF;
  }
  return el();
};
sandbox.buildColViewMenu("margin-funnel");
assert.ok(capVF, "панель «Вид таблицы» воронки не собралась");
const dynGrpF = capVF.children.filter((c) => c.className === "colview-grp").pop();
assert.ok(dynGrpF, "в «Вид таблицы» воронки нет секции динамических колонок");
assert.strictEqual(dynGrpF.children[0].textContent, "Сравнения",
  "секция сравнения воронки подписана неверно");
assert.strictEqual(dynGrpF.children[1].children.length, 2,
  "в секции сравнения воронки должны быть обе колонки");
sandbox.setColViewDyn("margin-funnel", []);

assert.ok(/const FUNNEL_CMP_FIELDS = \[/.test(jsSrc), "нет справочника FUNNEL_CMP_FIELDS");
assert.ok(jsSrc.includes("marginFunnelComparePanel"), "нет панели сравнения воронки");
assert.ok(jsSrc.includes('cmpQuery("margin-funnel")'), "loadTab не передаёт сравнение воронки в запрос");
assert.ok(jsSrc.includes('setColViewDyn("margin-funnel"'),
  "renderMarginFunnel не регистрирует динамические колонки");

// --- Inline-сравнение периодов (T-75) ---
// Прошлые значения — вторая строка той же ячейки, отдельных колонок нет.
const cmpMeta = {
  columns: [
    { k: "cmp1_margin", label: "Прибыль · пред. период", kind: "money",
      period_label: "01.10–31.10.2026", totals: "sum" },
    { k: "cmp2_margin", label: "Прибыль · 365 дней", kind: "money",
      period_label: "01.10.2025–30.09.2026", totals: "sum" },
  ],
};
const cmpBase = [
  { k: "article", label: "Артикул" },
  { k: "margin", label: "Прибыль", num: true,
    render: (v) => v == null ? "\u2014" : String(v) },
];
const cmpHdrs = sandbox.cmpInlineHeaders(cmpBase, cmpMeta);
assert.strictEqual(cmpHdrs.length, 2, "inline-сравнение не должно добавлять колонок");
assert.ok(!cmpHdrs[0].cmp, "колонка без сравнения помечена ошибочно");
assert.ok(cmpHdrs[1].cmp && cmpHdrs[1].cmp.field === "margin",
  "поле сравнения не помечено в заголовке");
const cmpPrevLine = (h) =>
  h.slice(h.lastIndexOf("\">") + 2, h.lastIndexOf("</span>"));
const grown = sandbox.cmpInlineHtml("margin", cmpHdrs[1].cmp.cols, 150, "150",
  { margin: 150, cmp1_margin: 100, cmp2_margin: 90 });
assert.ok(grown.cur.indexOf("cmp-cur pos") >= 0, "рост не зелёный");
assert.ok(grown.cur.indexOf("\u25B2") >= 0, "у роста нет треугольника вверх");
assert.ok(grown.prev.indexOf("cmp-prev") >= 0 && grown.prev.indexOf("100") >= 0,
  "прошлое значение не показано второй строкой");
assert.strictEqual(cmpPrevLine(grown.prev), "100 \u20BD",
  "вторая строка — только значение предыдущего периода");
assert.ok(grown.prev.indexOf("%") < 0 && grown.prev.indexOf("cmp-delta") < 0,
  "процентов во второй строке быть не должно");
assert.ok(grown.prev.indexOf("\u00B7") < 0,
  "третье (более давнее) значение во второй строке не показываем");
const fallen = sandbox.cmpInlineHtml("margin", cmpHdrs[1].cmp.cols, 50, "50",
  { cmp1_margin: 100 });
assert.ok(fallen.cur.indexOf("cmp-cur neg") >= 0, "падение не красное");
assert.ok(fallen.cur.indexOf("\u25BC") >= 0, "у падения нет треугольника вниз");
assert.strictEqual(cmpPrevLine(fallen.prev), "100 \u20BD",
  "падение: вторая строка — только прошлое значение");
const pctField = sandbox.cmpInlineHtml("margin_pct",
  [{ k: "cmp1_margin_pct", kind: "pct" }], 12, "12%", { cmp1_margin_pct: 10 });
assert.strictEqual(cmpPrevLine(pctField.prev), "10.0%",
  "для процентного поля вторая строка — только прошлое значение");
const noPrev = sandbox.cmpInlineHtml("margin", cmpHdrs[1].cmp.cols, 50, "50", {});
assert.ok(noPrev.cur.indexOf("cmp-cur") >= 0 && noPrev.cur.indexOf("\u25BC") < 0,
  "без прошлого значения треугольник не рисуется");
const badUp = sandbox.cmpInlineHtml("cancelled", [{ k: "cmp1_cancelled", kind: "int" }],
  5, "5", { cmp1_cancelled: 2 });
assert.ok(badUp.cur.indexOf("cmp-cur neg") >= 0, "рост отмен должен краснеть");
const flatCmp = sandbox.cmpInlineHtml("margin", [{ k: "cmp1_margin", kind: "money" }],
  7, "7", { cmp1_margin: 7 });
assert.ok(flatCmp.cur.indexOf("cmp-cur") >= 0
  && flatCmp.cur.indexOf("\u25B2") < 0, "при равенстве треугольник не нужен");
// «Итого»: пересчёт по видимым строкам не теряет итоги прошлых периодов
const cmpFootHdrs = [{ k: "article", label: "Артикул" },
  { k: "margin", label: "Прибыль", num: true,
    cmp: { field: "margin", cols: [{ k: "cmp1_margin", kind: "money" }] } }];
const rf = sandbox.recomputeFooters(cmpFootHdrs, { margin: 300, cmp1_margin: 200 },
  [{ margin: 150, cmp1_margin: 100 }, { margin: 150, cmp1_margin: 120 }]);
assert.strictEqual(rf.margin, 300, "итог текущего периода");
assert.strictEqual(rf.cmp1_margin, 220,
  "итог прошлого периода не пересчитан по видимым строкам");
const totHtml = sandbox.totalsRowHtml(cmpFootHdrs, { margin: 300, cmp1_margin: 220 });
assert.ok(totHtml.indexOf("cmp-cur") >= 0 && totHtml.indexOf("cmp-prev") >= 0,
  "в «Итого» нет второй строки прошлого периода");
assert.strictEqual(
  JSON.stringify(sandbox.cmpExportKeys([{ k: "article" }, { k: "margin" }], cmpMeta)),
  JSON.stringify(["cmp1_margin", "cmp2_margin"]),
  "колонки сравнения пропали из выгрузки");
assert.strictEqual(JSON.stringify(sandbox.cmpExportKeys([{ k: "article" }], cmpMeta)),
  JSON.stringify([]), "скрытое поле не должно уходить в выгрузку");
assert.ok(jsSrc.includes("cmpInlineHeaders(headers, data.compare_meta)")
  || jsSrc.includes("cmpInlineHeaders(headers, meta)"),
  "рендер прибыльности не применяет inline-сравнение");
assert.ok(cssSrc.includes(".cmp-prev"), "нет CSS для прошлого значения");
assert.ok(cssSrc.includes(".cmp-cur"), "нет CSS для текущего значения");

// Перетаскивание колонок: ручка живёт в шапке (текст заголовка остаётся
// выделяемым), после drop таблица перерисовывается через st.repaint.
assert.ok(jsSrc.includes('className = "th-grip"'), "нет ручки перетаскивания в шапке");
assert.ok(jsSrc.includes("st.repaint = paint"), "paint не доступен обработчику drag");
assert.ok(jsSrc.includes("container._pt.repaint"), "drop не вызывает перерисовку таблицы");
assert.ok(cssSrc.includes(".th-grip"), "нет CSS для ручки перетаскивания");
const dragTh = el();
dragTh.dataset = { k: "article" };
dragTh.insertBefore = (c) => { dragTh.children.push(c); };
dragTh.querySelector = () => null;
const dragBox = el();
dragBox._pt = { colviewTab: "margin-funnel" };
dragBox.querySelectorAll = (sel) => (sel.includes("thead") ? [dragTh] : []);
sandbox._initHeaderColumnDrag(dragBox);
const dragGrip = dragTh.children.find((c) => c.className === "th-grip");
assert.ok(dragGrip, "ручка перетаскивания не добавлена в заголовок");
assert.strictEqual(dragGrip.draggable, true, "ручка перетаскивания не draggable");
assert.strictEqual(dragTh.draggable, undefined,
  "сам th не должен быть draggable (иначе ломается выделение текста)");

// T-69: «0 строк» при двух фильтрах объясняется, а не выглядит сбоем.
const { artsEmptyReason } = sandbox;
assert.strictEqual(artsEmptyReason("", null), "", "без фильтров причины нет");
const bothWhy = artsEmptyReason("^S*MUTON$", { tokens: 3, matched: 2, unmatched: ["X"] });
assert.ok(bothWhy.includes("поиск «^S*MUTON$»") && bothWhy.includes("2 из 3"),
  "в причине должны быть оба условия: " + bothWhy);
assert.ok(bothWhy.includes("пересечение пусто"),
  "оба фильтра — «пересечение пусто»: " + bothWhy);
const lostWhy = artsEmptyReason("", { tokens: 2, matched: 0 });
assert.ok(lostWhy.includes("ни одно значение списка"),
  "нераспознанный список назван: " + lostWhy);
assert.ok(artsEmptyReason("zzz", null).includes("ничего не найдено"),
  "один поиск — «ничего не найдено»");

// T-69: подсказка к полям поиска — про «^», «$», «*», пример и «И» со списком.
const mkTipInput = (ph, pane) => ({
  getAttribute: () => ph, title: "", closest: () => pane,
});
const tipArtsPane = {
  querySelector: (sel) => (sel === 'button[id$="Arts"]' ? { id: "btnXArts" } : null),
};
const tipPlainPane = { querySelector: () => null };
const tipArts = mkTipInput("Поиск: товар, артикул…", tipArtsPane);
const tipPlain = mkTipInput("Артикул содержит…", tipPlainPane);
const tipOther = mkTipInput("Цена", tipArtsPane);
doc.querySelectorAll = (sel) => (sel === "input[placeholder]"
  ? [tipArts, tipPlain, tipOther] : []);
sandbox.initSearchTips();
assert.ok(tipArts.title.includes("^S*MUTON$") && tipArts.title.includes("с конца"),
  "подсказка про якоря: " + tipArts.title);
assert.ok(tipArts.title.includes("Артикулы") && tipArts.title.includes("через «И»"),
  "в разделах со списком подсказка про «И»: " + tipArts.title);
assert.ok(!tipPlain.title.includes("через «И»"),
  "без списка «Артикулы» фразы про «И» быть не должно");
assert.strictEqual(tipOther.title, "", "не поисковое поле не трогаем");

// Автопилот цен: список «Артикулы ▾» уходит на сервер и в выгрузки, а не
// фильтруется на клиенте сырыми значениями (T-69).
assert.ok(!jsSrc.includes("pricingArtsSet("),
  "клиентский pricingArtsSet должен быть удалён");
assert.strictEqual(
  (jsSrc.match(/if \(artsParam\) s\.articles = artsParam;/g) || []).length, 4,
  "articles должны уходить в расчёт, выгрузку и файл на диск (WB и Ozon)");
assert.ok(jsSrc.includes("artsEmptyReason(qRaw, data.articles)"),
  "пустая таблица автопилота объясняет фильтры");
assert.ok(jsSrc.includes("articles: wbDetailArtsMenu.param() || undefined"),
  "сырые строки WB должны учитывать список «Артикулы»");
assert.ok(jsSrc.includes("articles: ozDetailArtsMenu.param() || undefined"),
  "сырые строки Ozon должны учитывать список «Артикулы»");
assert.ok(jsSrc.includes('hint.textContent = "Складывается с поиском через «И»'),
  "в панели «Артикулы» нет подсказки про «И»");
assert.ok(cssSrc.includes(".margin-arts-hint"), "нет CSS для подсказки списка");

console.log("JS_TESTS_OK");
"""


@pytest.fixture()
def node_bin():
    return shutil.which("node")


def test_js_syntax(node_bin):
    if not node_bin:
        pytest.skip("node недоступен")
    res = subprocess.run([node_bin, "--check", str(APP_JS)],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_js_helpers(node_bin, tmp_path):
    if not node_bin:
        pytest.skip("node недоступен")
    assert APP_JS.exists(), str(APP_JS)
    html_path = Path(__file__).resolve().parents[2] / "app" / "static" / "index.html"
    assert html_path.exists(), str(html_path)
    api_dir = Path(__file__).resolve().parents[2] / "app" / "api"
    assert api_dir.is_dir(), str(api_dir)
    # Один временный файл из всех модулей пакета: границы-сентинелы, чтобы
    # тело роута не сливалось с шапкой соседнего модуля (как в api_source()).
    api_path = tmp_path / "api_all.py"
    api_path.write_text(
        "\n__API_FILE_BOUNDARY__ = None\n".join(
            p.read_text(encoding="utf-8") for p in sorted(api_dir.glob("*.py"))),
        encoding="utf-8")
    css_path = Path(__file__).resolve().parents[2] / "app" / "static" / "style.css"
    assert css_path.exists(), str(css_path)
    columns_path = Path(__file__).resolve().parents[2] / "app" / "static" / "columns.json"
    assert columns_path.exists(), str(columns_path)
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    res = subprocess.run([node_bin, str(harness), str(APP_JS), str(html_path),
                          str(api_path), str(css_path), str(columns_path)],
                         capture_output=True, text=True)
    assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
    assert "JS_TESTS_OK" in res.stdout
    assert "COLVIEW_FILTER_OK" in res.stdout


def test_responsive_css_manifest():
    css_path = Path(__file__).resolve().parents[2] / "app" / "static" / "style.css"
    css = css_path.read_text(encoding="utf-8")
    marker = "@media (max-width: 1000px)"
    assert marker in css
    start = css.index(marker)
    depth = 0
    end = None
    for pos in range(css.index("{", start), len(css)):
        if css[pos] == "{":
            depth += 1
        elif css[pos] == "}":
            depth -= 1
            if depth == 0:
                end = pos
                break
    assert end is not None
    block = css[start:end + 1]
    for selector in (
        ".menu-btn",
        ".navbar .links.open",
        ".navbar-right { display: none;",
        ".navbar .links.open + .navbar-right",
        "#headerMsg",
        ".dash-xyz-cols",
        ".ticket-menu-btn",
        ".ticket-actions-menu.open",
        "#ticketsBoard .ticket-col.ticket-col-selected",
        "#draftModal .modal-box",
        "#draftModal .modal-actions .btn",
        "#draftModal #draftText",
        ".tickets-board",
        ".ticket-close-form input",
    ):
        assert selector in block, "нет адаптивного правила: " + selector
    assert "#draftModal .ticket-form label > span" in block, (
        "в мобильном правиле скрывается весь label вместе с textarea")
    assert "#draftModal .ticket-form label, #draftModal #draftModalCancel" not in block, (
        "вернулось старое правило, прячущее поле заметки")
    assert "#draftModalCancel" not in block, (
        "в мобильной версии кнопка «Отмена» должна быть доступна")
    assert "#draftModal .modal-actions .btn" in block, (
        "мобильные кнопки «Отмена» и «Ок» должны стоять в один ряд")
    html = css_path.with_name("index.html").read_text(encoding="utf-8")
    assert "<label><span>Текст задачи</span>" in html, (
        "подпись поля должна быть отдельным span, иначе её скрытие спрячет textarea")
    assert "style.css?v=" in html
    for ident in ("ticketMenuBtn", "ticketActions", "ticketSectionSelect"):
        assert 'id="' + ident + '"' in html, "нет элемента: " + ident
    assert ">Ок</button>" in html
    js = APP_JS.read_text(encoding="utf-8")
    assert "ticket-col-selected" in js
    assert "ticketSectionSelect" in js


def test_crop_cutout_mode_ui():
    """«Кроп изображений»: выбор режима и запас поля для вырезания модели."""
    html = APP_JS.with_name("index.html").read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="autoCropMode"' in html, "нет выбора режима кропа"
    assert 'value="cutout"' in html, "нет варианта «вырезать модель»"
    assert 'value="center"' in html, "нет варианта «обрезать от центра»"
    assert 'id="autoCropMargin"' in html, "нет поля запаса"
    assert 'id="autoCropMarginTop"' in html, "нет поля запаса сверху"
    assert 'id="autoCropMarginBottom"' in html, "нет поля запаса снизу"
    assert 'id="autoCropMarginWrap"' in html, "нет обёртки поля запаса"
    assert 'id="autoCropMarginYWrap"' in html, "нет обёртки поля запаса сверху"
    assert 'id="autoCropMarginBottomWrap"' in html, "нет обёртки поля запаса снизу"
    assert 'fd.append("mode", mode)' in js, "UI не отправляет режим"
    assert 'fd.append("margin"' in js, "UI не отправляет запас"
    assert 'fd.append("margin_top"' in js, "UI не отправляет запас сверху"
    assert 'fd.append("margin_bottom"' in js, "UI не отправляет запас снизу"
    assert "autoCropMarginBottomWrap" in js, "нижнее поле не переключается по режиму"
    assert "syncAutoCropMode" in js, "поле запаса не переключается по режиму"
    assert 'id="autoCropWhiteSensTop"' in html, "нет поля чувствительности к белому сверху"
    assert 'id="autoCropWhiteSensBottom"' in html, "нет поля чувствительности к белому снизу"
    assert 'id="autoCropWhiteSensWrap"' in html, "нет обёртки чувствительности к белому"
    assert 'fd.append("white_sens_top"' in js, "UI не отправляет чувствительность сверху"
    assert 'fd.append("white_sens_bottom"' in js, "UI не отправляет чувствительность снизу"
    assert "autoCropWhiteSensWrap" in js, "пороги белого не переключаются по режиму"
    assert 'id="autoCropMarginInfo"' in html, "нет подписи «сколько займёт модель»"
    assert "updateAutoCropMarginInfo" in js, "подпись запаса не обновляется"
    assert 'initMenuSelect("autoCropMode")' in js, "селект режима не стилизован"
    assert "Вырезаю модель нейросетью" in js, "нет статуса для режима вырезания"
    assert "Ищу силуэт от центра" in js, "нет статуса для эвристики от центра"


def test_names_rename_ui():
    """«Размножить имена»: переименование фото в папке (T-113)."""
    html = APP_JS.with_name("index.html").read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="autoNamesFolder"' in html, "нет поля папки с фото"
    assert 'id="autoNamesCheck"' in html, "нет кнопки «Проверить»"
    assert 'id="autoNamesRename"' in html, "нет кнопки «Переименовать»"
    assert 'id="autoNamesUndo"' in html, "нет кнопки «Отменить последнее»"
    assert 'id="autoRenameBox"' in html, "нет таблицы «было → станет»"
    assert 'id="autoRenameReport"' in html, "нет строки отчёта"
    assert 'disabled title="Сначала «Проверить»' in html, (
        "переименование должно быть выключено до проверки")
    assert "/api/automation/names/rename/preview" in js, "UI не проверяет папку"
    assert "/api/automation/names/rename/apply" in js, "UI не переименовывает"
    assert "/api/automation/names/rename/undo" in js, "UI не отменяет"
    assert '"renamePhotosFolder"' in js, "папка не запоминается"
    assert "window.confirm(" in js, "нет подтверждения переименования"
    assert "Было" in js and "Станет" in js, "нет колонок предпросмотра"
