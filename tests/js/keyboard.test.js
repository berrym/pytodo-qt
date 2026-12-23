// The page by keyboard, and its menu by the right button (#66): the one
// stop of Tab among the tasks, what the keys do on a task of the list,
// the board or the calendar, the buttons over the calendar's hours, N, /
// and ?, the menu at the pointer, and where the focus goes (markTabStop,
// taskKey, tickTask, _layBars, singleKey, showContextMenu, placeMenu,
// attachRightClick and what they call in
// src/pytodo_qt/web/static/app.js). Run by tests/test_web_pwa.py with
// `node --test`.
//
// The functions are taken out of the page's script as text and run
// against stand-ins for the page and the server.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { makePage, same } = require("./stand_in_page.js");

// Lines end in a line feed here whatever the checkout gave them.
const source = fs
  .readFileSync(
    path.join(
      __dirname,
      "..",
      "..",
      "src",
      "pytodo_qt",
      "web",
      "static",
      "app.js",
    ),
    "utf8",
  )
  .replace(/\r\n/g, "\n");

function functionText(name) {
  let start = source.indexOf("  function " + name + "(");
  if (start === -1) start = source.indexOf("  async function " + name + "(");
  assert.notEqual(start, -1, name + " is in app.js");
  const end = source.indexOf("\n  }\n", start);
  assert.notEqual(end, -1, "the end of " + name + " is found");
  return source.slice(start, end + 5);
}

// The page's own part of a statement, from its first line to its end.
function statementText(start, end) {
  const at = source.indexOf(start);
  assert.notEqual(at, -1, start + " is in app.js");
  const until = source.indexOf(end, at);
  assert.notEqual(until, -1, "the end of it is found");
  return source.slice(at, until + end.length);
}

const LIST = ["seeds", "bed", "soil", "report"];
// The board's columns; one is empty, and the last has one low down.
const BOARD = { todo: ["a1", "a2", "a3"], doing: [], done: ["c1", "c2"] };

// options:
//   narrow   the window is less than 1024 px wide
//   view     "home", "search" or "settings"
//   keys     what the browser keeps for the switch in Settings
//   lays     the page's own drawing of the calendar runs, around the
//            buttons this gives for a view, in the form drawCal takes
function page(options) {
  const env = Object.assign(
    { calls: [], timers: [], view: "home", kept: {}, width: 1000, height: 800 },
    options,
  );
  const doc = makePage();
  env.doc = doc;
  const put = (parent, tag, className, id) => {
    const el = parent.appendChild(doc.createElement(tag));
    if (className) el.className = className;
    if (id) el.id = id;
    return el;
  };
  env.put = put;
  const main = put(doc.body, "main", "", "main");
  const shown = (name) => "view" + (env.view === name ? " active" : "");
  env.home = put(main, "section", shown("home"), "view-home");
  env.rows = put(env.home, "div", "", "items-container");
  env.board = put(env.home, "div", "", "board-container");
  env.cal = put(env.home, "div", "", "cal-container");
  env.search = put(main, "section", shown("search"), "view-search");
  env.input = put(env.search, "input", "", "search-input");
  env.input.select = () => env.calls.push("text selected");
  env.results = put(env.search, "div", "", "search-results");
  env.outside = put(doc.body, "button", "", "outside");
  const sheet = (id) => {
    const el = put(doc.body, "div", "sheet hidden", id);
    put(el, "div", "sheet-backdrop");
    put(el, "button", "sheet-close", id + "-close");
    return el;
  };
  ["keys", "add", "list", "sort", "detail"].forEach((name) => {
    env[name + "Sheet"] = sheet(name + "-sheet");
  });
  env.addInput = put(env.addSheet, "textarea", "", "add-input");
  // The menu's size, which the stand-in page does not work out.
  const create = doc.createElement;
  doc.createElement = (tag) =>
    Object.assign(create(tag), { offsetWidth: 200, offsetHeight: 300 });
  // What lies at a point, the topmost first.
  doc.elementsFromPoint = () => env.atPoint || [];

  const p = new Function(
    "env",
    "document",
    [
      "var window = { get innerWidth() { return env.width; }, get innerHeight() { return env.height; }, listeners: {}, matchMedia: function () { return { matches: !env.moves }; }, addEventListener: function (type, run) { (this.listeners[type] = this.listeners[type] || []).push(run); }, removeEventListener: function () {} };",
      "var setTimeout = function (run, wait) { env.timers.push({ run: run, wait: wait }); return env.timers.length; };",
      "var clearTimeout = function (timer) { if (timer) env.timers[timer - 1].cleared = true; };",
      "var MouseEvent = function (type, fields) { this.type = type; this.fields = fields; };",
      "var localStorage = { getItem: function (key) { return key in env.kept ? env.kept[key] : null; }, setItem: function (key, value) { env.kept[key] = String(value); } };",
      "var location = { set hash(to) { env.calls.push('to ' + to); } };",
      "var wideWindow = { matches: !env.narrow };",
      statementText("  var NOT_TYPED_IN =\n", ";\n"),
      functionText("isTypedIn"),
      statementText("  var SINGLE_KEYS_KEY =", ";\n"),
      "var keysSheet = env.keysSheet, addSheet = env.addSheet, listSheet = env.listSheet, sortSheet = env.sortSheet, detailSheet = env.detailSheet;",
      "var boardContainer = env.board, searchInput = env.input;",
      "var appReady = true, pinScreenUp = false, moveMode = null, _METRIC_INFO_OPEN = null, activeContextMenu = null, tappedTask = null;",
      "var lastWasKey = false;",
      statementText('  var lastPointer = "mouse";\n', "\n  );\n"),
      "function haptic() {}",
      "function shownView() { return env.view; }",
      "function openTaskId() { return env.opened || null; }",
      "var calContainer = env.cal, calFocus = null, calDate = null, calDateChosen = false;",
      "var cachedItems = env.items || [], deletingHere = {};",
      "function calShowsToday() { return false; }",
      "function keepingPageScroll(draw) { draw(); }",
      "function renderCalendar() { env.calls.push('drawn'); if (env.drawn) env.drawn(); }",
      "function _openCalendarDay(day) { env.calls.push('day ' + day); }",
      "var calSubView = 'month', calDraws = 0, calDrawnFrom = '', calToolbar = null, calToday = null, CAL_VIEW_KEY = 'view', viewMode = 'calendar';",
      "var hourGridShown = {}, hourGridLoading = 0, hourGridRefreshes = 0;",
      "function calIsNarrow() { return false; }",
      "function calShownFrom() { return ''; }",
      "function keepPlace() {}",
      "function markCalTab() {}",
      "function layView() { env.layCal(env.lays(calSubView)); }",
      "function renderMonthView() { calContainer.replaceChildren(); layView(); }",
      "function renderWeekView() { _renderHourGrid(calDate, 7); }",
      "function renderDayView() { _renderHourGrid(calDate, 1); }",
      "function _buildHourGrid() { calContainer.replaceChildren(); return { wrap: env.put(calContainer, 'div'), scroll: {} }; }",
      "function _paintPinnedAndHours() { layView(); }",
      "function _hourGridKey() { return ''; }",
      "function _fetchSegments() { return env.answer || Promise.resolve([]); }",
      "function _openHoursAt() {}",
      "function _fitHourGridWidth() {}",
      "function _outlineOpenTask() {}",
      "function fingerprint(what) { return JSON.stringify(what); }",
      "function _renderHourGrid() {}",
      "function _replaceHourGrid() {}",
      functionText("calShowsHourGrid"),
      (env.lays
        ? [
            "renderCalendar",
            "_openCalendarDay",
            "_renderHourGrid",
            "_replaceHourGrid",
          ]
        : []
      )
        .map(functionText)
        .join("\n"),
      statementText("  var _HOUR_LABEL_WIDTH =", ";\n"),
      statementText("  var _LANE_MIN_WIDTH =", ";\n"),
      "function navigateTo(view) { env.calls.push('to ' + view); }",
      "function openAddSheet() { env.calls.push('add'); addSheet.classList.remove('hidden'); trapFocus(addSheet); env.addInput.focus(); }",
      "function onToggle(id) { env.calls.push('tick ' + id); return Promise.resolve().then(function () { if (env.ticked) env.ticked(id); }); }",
      "function onDelete(id, name, el) { env.calls.push('delete ' + id + ' (' + name + ')'); el.classList.add('item-exit'); }",
      "function buildItemContextActions(item) { return env.actions(item); }",
      "var NEEDS_SERVER = 'Needs the server';",
      "function needsServer() {}",
      "function stopDiscardingClick() {}",
      functionText("discardNextClick"),
      "var discardedClick = null;",
      [
        "isSheetOpen",
        "focusStops",
        "holdFocus",
        "trapFocus",
        "releaseFocusTrap",
        "focusInPlace",
        "isOnScreen",
        "noteFocus",
        "giveFocusBack",
        "animateSheetClose",
        "showContextMenu",
        "placeMenu",
        "menuKey",
        "askBehindMenu",
        "renderContextActions",
        "closeContextMenu",
        "attachLongPress",
        "askedByTouch",
        "mousePlace",
        "attachRightClick",
        "openItemContextMenu",
        "onScreenIn",
        "taskOnScreen",
        "focusedTask",
        "taskDrawnAgain",
        "focusTaskAgain",
        "spotOf",
        "isAtSpot",
        "taskById",
        "taskOf",
        "standsForTask",
        "markTabStop",
        "tasksIn",
        "tasksAround",
        "tasksNear",
        "columnsBeside",
        "daysBeside",
        "taskAcross",
        "markIfOpen",
        "focusCalendarAgain",
        "selectCalendarDay",
        "standsForCalTask",
        "standsForMore",
        "_dayInWords",
        "_calLabel",
        "_layBars",
        "_barTime",
        "_barReach",
        "_putBarsBack",
        "goToTask",
        "tickTask",
        "menuPlaceAt",
        "isViewCovered",
        "taskKey",
        "singleKeysOn",
        "goToSearchField",
        "openKeysSheet",
        "closeKeysSheet",
        "singleKey",
      ]
        .map(functionText)
        .join("\n"),
      statementText("  var TASK =\n", ";\n"),
      statementText("  var TASK_PLACES =\n", ";\n"),
      "var tabStops = {}, searchFieldAwaited = false;",
      statementText(
        '  document.getElementById("main").addEventListener("focusin"',
        "\n  });\n",
      ),
      statementText(
        '  document.addEventListener("keydown", function (e) {\n    if (e.defaultPrevented',
        "\n  });\n",
      ),
      statementText(
        '  window.addEventListener("resize", function () {\n    if (activeContextMenu',
        "\n  });\n",
      ),
      "return {",
      "  stands: standsForTask, mark: markTabStop, near: tasksNear, across: taskAcross,",
      "  focused: focusedTask, focusAgain: focusTaskAgain,",
      "  open: showContextMenu, close: closeContextMenu, openFor: openItemContextMenu,",
      "  rightClick: attachRightClick, longPress: attachLongPress, mousePlace: mousePlace,",
      "  menu: function () { return activeContextMenu; },",
      "  resize: function () { window.listeners.resize.forEach(function (run) { run(); }); },",
      "  key: function (yes) { lastWasKey = yes; },",
      // A press, by the window's own listener for it.
      "  pointer: function (kind) { window.listeners.pointerdown.forEach(function (run) { run({ pointerType: kind }); }); },",
      "  arrive: goToSearchField,",
      "  set: function (name, value) { eval(name + ' = value'); },",
      "  tapped: function () { return tappedTask; },",
      "  awaited: function () { return searchFieldAwaited; },",
      "  closeKeys: closeKeysSheet,",
      "  shownFor: taskOnScreen,",
      "  calAgain: focusCalendarAgain, calFocus: function (what) { calFocus = what; },",
      "  chooseDay: selectCalendarDay,",
      "  drawView: function (view) { calSubView = view; renderCalendar(); },",
      "  replaceHours: function () { _replaceHourGrid([], 7); },",
      "  calTask: standsForCalTask, more: standsForMore, label: _calLabel,",
      "  layBars: _layBars, barTime: _barTime, barReach: _barReach,",
      "  barsBack: _putBarsBack, deleting: deletingHere,",
      "};",
    ].join("\n"),
  )(env, doc);

  env.actions = (item) => [
    { label: "Edit", onTap: () => env.calls.push("edit " + item.id) },
    { divider: true },
    { label: "Priority", submenu: [{ label: "High", onTap: () => {} }] },
    { label: "Delete", danger: true, onTap: () => {} },
  ];
  // A task as the page draws it, at its height on screen.
  env.task = (parent, id, className, top) => {
    const el = put(parent, "div", className);
    el.dataset.id = id;
    el.rect = { top: top, bottom: top + 60, left: 100, height: 60 };
    p.stands(el, { id: id, reminder: "Task " + id });
    put(el, "input", "item-checkbox").type = "checkbox";
    put(el, "button", "delete");
    return el;
  };
  env.drawList = (ids, into) => {
    const place = into || env.rows;
    place.replaceChildren();
    ids.forEach((id, at) => env.task(place, id, "item", at * 70));
    p.mark(place);
  };
  env.drawBoard = (columns) => {
    env.board.replaceChildren();
    Object.keys(columns).forEach((name) => {
      const column = put(env.board, "div", "board-column");
      columns[name].forEach((id, at) =>
        env.task(column, id, "board-card", at * 70),
      );
    });
    p.mark(env.board);
  };
  // The calendar's buttons in the order given: a day, a task ("" for
  // the rest of the day) and a height.
  env.drawCal = (buttons) => {
    env.cal.replaceChildren();
    env.layCal(buttons);
    p.mark(env.cal);
  };
  env.layCal = (buttons) => {
    buttons.forEach(([day, id, top]) => {
      const el = put(env.cal, "button", id ? "cal-bar" : "cal-item-more");
      Object.assign(el.dataset, { id: id, day: day });
      el.rect = { top: top, bottom: top + 24, left: 100, height: 24 };
      if (id) p.calTask(el, { id: id, reminder: "Task " + id }, id);
      else p.more(el, "+2 more");
    });
  };
  env.drawList(LIST);
  return Object.assign(p, { env: env, doc: doc });
}

const task = (p, id) =>
  p.doc.querySelectorAll("[data-id]").find((el) => el.dataset.id === id);
const press = (p, key, fields) =>
  p.doc.activeElement.send("keydown", Object.assign({ key: key }, fields));
const standsAt = (p, id) => same(p.doc.activeElement, task(p, id));
const at = (p, id) => {
  task(p, id).focus();
  return p;
};
const settle = () => new Promise((resolve) => setImmediate(resolve));
const stops = (p, place) =>
  place
    .querySelectorAll("[tabindex]")
    .filter((el) => el.tabIndex === 0)
    .map((el) => (el.dataset.id || "") + (el.classList[0] || ""));

// --- One stop of Tab ---

test("Tab stops at the first task and at its own controls, no other's", () => {
  const p = page();
  assert.deepEqual(stops(p, p.env.rows), [
    "seedsitem",
    "item-checkbox",
    "delete",
  ]);
  same(task(p, "seeds").children[0].closest("[data-id]"), task(p, "seeds"));
  assert.equal(task(p, "seeds").children[0].tabIndex, 0);
  assert.equal(task(p, "bed").children[0].tabIndex, -1);
  assert.equal(task(p, "bed").children[1].tabIndex, -1);
});

test("the stop goes with the focus, to a task or to a control of it", () => {
  const p = page();
  at(p, "soil");
  assert.equal(task(p, "soil").tabIndex, 0);
  assert.equal(task(p, "seeds").tabIndex, -1);
  assert.equal(task(p, "seeds").children[0].tabIndex, -1);
  task(p, "bed").children[1].focus();
  assert.deepEqual(stops(p, p.env.rows), [
    "beditem",
    "item-checkbox",
    "delete",
  ]);
});

test("drawn again the stop is at the same task, or at the first where it is gone", () => {
  const p = page();
  at(p, "soil");
  p.env.outside.focus();
  p.env.drawList(["report", "soil", "bed"]);
  assert.equal(stops(p, p.env.rows)[0], "soilitem");
  p.env.drawList(["report", "bed"]);
  assert.equal(stops(p, p.env.rows)[0], "reportitem");
});

test("each place has a stop of its own", () => {
  const p = page();
  p.env.drawBoard(BOARD);
  at(p, "bed");
  at(p, "a2");
  assert.equal(stops(p, p.env.rows)[0], "beditem");
  assert.equal(stops(p, p.env.board)[0], "a2board-card");
});

test("a task that waits to be added is no stop, and its button stays one", () => {
  const p = page();
  const waiting = p.env.put(p.env.rows, "div", "item queued-add");
  const button = p.env.put(waiting, "button", "queued-add-remove");
  p.mark(p.env.rows);
  assert.equal(waiting.tabIndex, undefined);
  assert.equal(button.tabIndex, undefined);
});

test("a subtask folded away on its card is no stop; its card's controls are not its", () => {
  const p = page();
  p.env.drawBoard({ todo: ["a1"] });
  const card = task(p, "a1");
  const folded = p.env.put(card, "div", "board-card-subtasks hidden");
  const sub = p.env.task(folded, "s1", "board-card-subtask-row", 30);
  p.mark(p.env.board);
  assert.equal(card.tabIndex, 0);
  assert.equal(sub.tabIndex, -1);
  assert.equal(sub.children[0].tabIndex, -1);
  assert.equal(card.children[0].tabIndex, 0);
  // Unfolded and used, it is the stop, and the card is none.
  folded.classList.remove("hidden");
  sub.focus();
  assert.equal(sub.tabIndex, 0);
  assert.equal(sub.children[0].tabIndex, 0);
  assert.equal(card.tabIndex, -1);
  assert.equal(card.children[0].tabIndex, -1);
  // Folded again with the stop in it: back to the card.
  folded.classList.add("hidden");
  p.mark(p.env.board);
  assert.equal(card.tabIndex, 0);
});

test("a task is named for a screen reader", () => {
  const p = page();
  assert.equal(task(p, "bed").getAttribute("role"), "group");
  assert.equal(task(p, "bed").getAttribute("aria-label"), "Task bed");
});

// --- The arrows ---

test("Up, Down, Home and End go through the list and stop at its ends", () => {
  const p = at(page(), "seeds");
  assert.equal(press(p, "ArrowDown").prevented, true);
  standsAt(p, "bed");
  press(p, "End");
  standsAt(p, "report");
  // The page does not scroll away from under the last one.
  assert.equal(press(p, "ArrowDown").prevented, true);
  standsAt(p, "report");
  press(p, "ArrowUp");
  standsAt(p, "soil");
  press(p, "Home");
  standsAt(p, "seeds");
  press(p, "ArrowUp");
  standsAt(p, "seeds");
  assert.deepEqual(p.doc.sight.at(-1), ["seeds", "nearest"]);
});

test("the arrows go from a task's controls as well; its other keys are its own", () => {
  const p = page();
  task(p, "bed").children[0].focus();
  ["Enter", " ", "Delete", "Backspace"].forEach((key) =>
    assert.equal(press(p, key).prevented, false, key),
  );
  assert.deepEqual(p.env.calls, []);
  press(p, "ArrowDown");
  standsAt(p, "soil");
});

test("in the list Left and Right are the browser's", () => {
  const p = at(page(), "bed");
  assert.equal(press(p, "ArrowRight").prevented, false);
  assert.equal(press(p, "ArrowLeft").prevented, false);
  standsAt(p, "bed");
});

test("on the board Up and Down keep to the column, Left and Right change it", () => {
  const p = page();
  p.env.drawBoard(BOARD);
  at(p, "a3");
  press(p, "ArrowDown");
  standsAt(p, "a3");
  // Past the empty column, to the card nearest in height.
  press(p, "ArrowRight");
  standsAt(p, "c2");
  assert.equal(press(p, "ArrowRight").prevented, true);
  standsAt(p, "c2");
  press(p, "Home");
  standsAt(p, "c1");
  press(p, "ArrowLeft");
  standsAt(p, "a1");
  press(p, "ArrowLeft");
  standsAt(p, "a1");
});

test("the arrows with Ctrl, Cmd, Alt or Shift are the browser's", () => {
  const p = at(page(), "bed");
  ["ctrlKey", "metaKey", "altKey", "shiftKey"].forEach((held) => {
    assert.equal(press(p, "ArrowDown", { [held]: true }).prevented, false);
    assert.equal(press(p, "Delete", { [held]: true }).prevented, false);
    standsAt(p, "bed");
  });
  assert.deepEqual(p.env.calls, []);
});

// --- Enter, Space, Delete ---

test("Enter opens the task, as a tap does", () => {
  const p = at(page(), "bed");
  assert.equal(press(p, "Enter").prevented, true);
  assert.deepEqual(p.env.calls, ["to #/item/bed"]);
  assert.equal(p.tapped(), "bed");
});

test("Space ticks: the task goes to the end, the next one has the focus", async () => {
  const p = at(page(), "bed");
  p.env.ticked = () => {
    const had = p.focused();
    p.env.drawList(["seeds", "soil", "report", "bed"]);
    p.focusAgain(had);
  };
  assert.equal(press(p, " ").prevented, true);
  await settle();
  assert.deepEqual(p.env.calls, ["tick bed"]);
  standsAt(p, "soil");
});

test("Space on a task that keeps its place: the focus stays", async () => {
  const p = at(page(), "bed");
  p.env.ticked = () => {
    const had = p.focused();
    p.env.drawList(LIST);
    p.focusAgain(had);
  };
  press(p, " ");
  await settle();
  standsAt(p, "bed");
  // The last one too, which has none after it.
  at(p, "report");
  press(p, " ");
  await settle();
  standsAt(p, "report");
});

test("gone on meanwhile by an arrow, the focus is not taken back", async () => {
  const p = at(page(), "seeds");
  p.env.ticked = () => {
    const had = p.focused();
    p.env.drawList(["bed", "soil", "report", "seeds"]);
    p.focusAgain(had);
  };
  press(p, " ");
  press(p, "End");
  await settle();
  standsAt(p, "report");
});

test("Delete and Backspace delete, and the next task has the focus at once", () => {
  ["Delete", "Backspace"].forEach((key) => {
    const p = at(page(), "bed");
    assert.equal(press(p, key).prevented, true);
    assert.deepEqual(p.env.calls, ["delete bed (Task bed)"]);
    standsAt(p, "soil");
    // Drawn without it, the focus is where it was.
    const had = p.focused();
    p.env.drawList(["seeds", "soil", "report"]);
    p.focusAgain(had);
    standsAt(p, "soil");
  });
});

test("the last one deleted: the one before it; one on its way out is passed over", () => {
  const p = at(page(), "report");
  press(p, "Delete");
  standsAt(p, "soil");
  press(p, "Delete");
  standsAt(p, "bed");
  press(p, "ArrowDown");
  standsAt(p, "bed");
});

test("the only card of a column deleted: one of another column", () => {
  const p = page();
  p.env.drawBoard({ todo: ["a1"], doing: ["b1", "b2"] });
  at(p, "a1");
  press(p, "Delete");
  standsAt(p, "b1");
});

test("a key held down does its work once", () => {
  const p = at(page(), "bed");
  ["Delete", "Backspace", " ", "Enter"].forEach((key) =>
    assert.equal(press(p, key, { repeat: true }).prevented, true, key),
  );
  assert.deepEqual(p.env.calls, []);
  // An arrow held down goes on.
  press(p, "ArrowDown", { repeat: true });
  standsAt(p, "soil");
});

test("a task deleted elsewhere: the one next to it has the focus, or the view", () => {
  const p = at(page(), "bed");
  let had = p.focused();
  p.env.drawList(["seeds", "report"]);
  p.focusAgain(had);
  standsAt(p, "report");
  had = p.focused();
  p.env.drawList(["seeds"]);
  p.focusAgain(had);
  standsAt(p, "seeds");
  had = p.focused();
  p.env.drawList([]);
  p.focusAgain(had);
  same(p.doc.activeElement, p.env.home);
});

// --- The calendar ---

// A week as it is laid: the chips of all its days first, then the bars
// by the hour. "trip" is a task of two days.
const MON = "2026-12-21";
const TUE = "2026-12-22";
const THU = "2026-12-24";
const WEEK = [
  [MON, "trip", 10],
  [TUE, "trip", 10],
  [TUE, "chip", 36],
  [MON, "early", 100],
  [MON, "late", 400],
  [TUE, "noon", 240],
  [THU, "am", 120],
  [THU, "pm", 380],
  [THU, "", 420],
];
const bar = (p, day, id) =>
  p.env.cal.children.find(
    (el) => el.dataset.day === day && el.dataset.id === id,
  );
const calendar = (day, id, options) => {
  const p = page(options);
  p.env.drawCal(WEEK);
  if (day) bar(p, day, id).focus();
  return p;
};
const isAt = (p, day, id) => same(p.doc.activeElement, bar(p, day, id));

test("the calendar's tasks are one stop, at the task and the day last used", () => {
  const p = calendar();
  const stop = () => p.env.cal.children.filter((el) => el.tabIndex === 0);
  assert.equal(stop().length, 1);
  same(stop()[0], bar(p, MON, "trip"));
  bar(p, TUE, "trip").focus();
  assert.equal(stop().length, 1);
  same(stop()[0], bar(p, TUE, "trip"));
  p.env.outside.focus();
  p.env.drawCal(WEEK);
  same(stop()[0], bar(p, TUE, "trip"));
  // The rest of a day is known by its day.
  bar(p, THU, "").focus();
  p.env.outside.focus();
  p.env.drawCal([[MON, "", 10]].concat(WEEK));
  same(stop()[0], bar(p, THU, ""));
});

test("Up, Down, Home and End keep to the day", () => {
  const p = calendar(MON, "trip");
  press(p, "ArrowDown");
  isAt(p, MON, "early");
  press(p, "End");
  isAt(p, MON, "late");
  assert.equal(press(p, "ArrowDown").prevented, true);
  isAt(p, MON, "late");
  press(p, "Home");
  isAt(p, MON, "trip");
  press(p, "ArrowUp");
  isAt(p, MON, "trip");
});

test("Left and Right go to the next day with tasks, at the nearest height", () => {
  const p = calendar(MON, "late");
  press(p, "ArrowRight");
  isAt(p, TUE, "noon");
  // Past the Wednesday, which has none.
  press(p, "ArrowRight");
  isAt(p, THU, "am");
  assert.equal(press(p, "ArrowRight").prevented, true);
  isAt(p, THU, "am");
  press(p, "ArrowLeft");
  isAt(p, TUE, "chip");
  press(p, "ArrowLeft");
  isAt(p, MON, "trip");
  press(p, "ArrowLeft");
  isAt(p, MON, "trip");
});

test("the days follow each other by date, not as they were laid", () => {
  // The Monday has nothing among the chips, which are laid first.
  const p = page();
  p.env.drawCal([
    [TUE, "chip", 10],
    [THU, "whole", 10],
    [MON, "early", 100],
    [TUE, "noon", 240],
  ]);
  bar(p, MON, "early").focus();
  press(p, "ArrowRight");
  isAt(p, TUE, "chip");
  press(p, "ArrowRight");
  isAt(p, THU, "whole");
});

test("what is overdue comes before every day", () => {
  const overdue = source.match(/ {2}var _OVERDUE = "(.*)";\n/)[1];
  const p = page();
  p.env.drawCal([
    [overdue, "old", 10],
    [MON, "a", 60],
    [TUE, "b", 110],
  ]);
  bar(p, TUE, "b").focus();
  press(p, "ArrowLeft");
  press(p, "ArrowLeft");
  isAt(p, overdue, "old");
  press(p, "ArrowRight");
  isAt(p, MON, "a");
});

test("Enter opens and Delete deletes, as in the list", () => {
  const p = calendar(TUE, "chip");
  assert.equal(press(p, "Enter").prevented, true);
  assert.equal(press(p, "Delete").prevented, true);
  assert.deepEqual(p.env.calls, ["to #/item/chip", "delete chip (Task chip)"]);
  isAt(p, TUE, "noon");
});

test("Space ticks the task, and is not a press of its button", async () => {
  const p = calendar(TUE, "trip");
  p.env.ticked = () => {
    const had = p.focused();
    p.env.drawCal(WEEK);
    p.focusAgain(had);
  };
  assert.equal(press(p, " ").prevented, true);
  await settle();
  assert.deepEqual(p.env.calls, ["tick trip"]);
  isAt(p, TUE, "trip");
  // Where the day lists what is done last, the next one has the focus.
  const at = (order) => order.map((id, n) => [TUE, id, n * 50]);
  p.env.drawCal(at(["a", "b", "c"]));
  bar(p, TUE, "a").focus();
  p.env.ticked = () => {
    const had = p.focused();
    p.env.drawCal(at(["b", "c", "a"]));
    p.focusAgain(had);
  };
  press(p, " ");
  await settle();
  isAt(p, TUE, "b");
});

test("a task of several days deleted: none of its own bars has the focus", () => {
  const p = page();
  p.env.drawCal([
    [MON, "old", 10],
    [TUE, "trip", 10],
    [THU, "trip", 10],
    ["2026-12-25", "next", 10],
  ]);
  bar(p, TUE, "trip").focus();
  press(p, "Delete");
  isAt(p, "2026-12-25", "next");
  // None after it: the day before.
  const q = page();
  q.env.drawCal([
    ["2026-12-20", "older", 10],
    [MON, "old", 10],
    [TUE, "trip", 10],
  ]);
  bar(q, TUE, "trip").focus();
  press(q, "Delete");
  isAt(q, MON, "old");
});

test("what stands for the rest of a day has the arrows, and its own press", () => {
  const p = calendar(THU, "");
  ["Enter", " ", "Delete", "Backspace", "ContextMenu"].forEach((key) =>
    assert.equal(press(p, key).prevented, false, key),
  );
  assert.equal(press(p, "F10", { shiftKey: true }).prevented, false);
  assert.equal(p.menu(), null);
  assert.deepEqual(p.env.calls, []);
  p.doc.activeElement.click();
  assert.deepEqual(p.env.calls, ["day " + THU]);
  press(p, "ArrowUp");
  isAt(p, THU, "pm");
});

test("a button of the calendar opens its task, has its menu and says what it is", () => {
  const p = calendar(null, null, { opened: "noon" });
  const el = bar(p, TUE, "chip");
  el.click();
  assert.deepEqual(p.env.calls, ["to #/item/chip"]);
  assert.equal(el.getAttribute("aria-label"), "chip");
  assert.equal(el.getAttribute("aria-current"), null);
  assert.equal(bar(p, TUE, "noon").getAttribute("aria-current"), "true");
  const e = el.send("contextmenu", { clientX: 7, clientY: 8 });
  assert.equal(e.prevented, true);
  assert.notEqual(p.menu(), null);
});

test("the menu and the keys have the task as the list knows it now", () => {
  const seen = [];
  const p = calendar(TUE, "chip", {
    items: [{ id: "chip", reminder: "Renamed" }],
  });
  p.env.actions = (item) => {
    seen.push(item.reminder);
    return [{ label: "Edit", onTap: () => {} }];
  };
  press(p, "F10", { shiftKey: true });
  p.close();
  bar(p, TUE, "chip").send("contextmenu", { clientX: 7, clientY: 8 });
  p.close();
  // One the list does not have is as the server gave it with its bar.
  bar(p, TUE, "noon").send("contextmenu", { clientX: 7, clientY: 8 });
  p.close();
  assert.deepEqual(seen, ["Renamed", "Renamed", "Task noon"]);
  bar(p, TUE, "chip").focus();
  press(p, "Delete");
  assert.deepEqual(p.env.calls, ["delete chip (Renamed)"]);
});

test("a delete undone or refused: the bar can be used again", () => {
  const p = calendar(TUE, "chip");
  press(p, "Delete");
  press(p, "ArrowUp");
  isAt(p, TUE, "trip");
  // Deleted, it is not in the list; being deleted, it still is.
  p.barsBack();
  press(p, "ArrowDown");
  isAt(p, TUE, "noon");
  p.set("cachedItems", [{ id: "chip", reminder: "Task chip" }]);
  p.deleting.chip = true;
  p.barsBack();
  press(p, "ArrowUp");
  isAt(p, TUE, "trip");
  delete p.deleting.chip;
  p.barsBack();
  press(p, "ArrowDown");
  isAt(p, TUE, "chip");
});

test("a task is found under the day asked for, or where it was last used", () => {
  const p = calendar(TUE, "trip");
  same(p.shownFor("trip", MON), bar(p, MON, "trip"));
  same(p.shownFor("trip"), bar(p, TUE, "trip"));
  same(p.shownFor("trip", THU), bar(p, TUE, "trip"));
  // Not used yet: the first of them. And another day's rest is none.
  same(p.shownFor("noon"), bar(p, TUE, "noon"));
  assert.ok(p.shownFor("", MON) === undefined);
});

test("after a draw the calendar's focus is where it was", () => {
  const p = calendar(TUE, "trip");
  p.calFocus(p.focused());
  p.env.drawCal(WEEK);
  p.calAgain();
  isAt(p, TUE, "trip");
  // Gone from that day only: its bar of another. Gone from all: the one
  // next to it on its day.
  p.calFocus(p.focused());
  p.env.drawCal(WEEK.filter(([day, id]) => day !== TUE || id !== "trip"));
  p.calAgain();
  isAt(p, MON, "trip");
  p.calFocus(p.focused());
  p.env.drawCal(WEEK.filter(([, id]) => id !== "trip"));
  p.calAgain();
  isAt(p, MON, "early");
  // It is done once.
  p.doc.activeElement.blur();
  p.calAgain();
  same(p.doc.activeElement, p.doc.body);
});

test("a day that was opened gives the focus to its first task", () => {
  const p = calendar();
  p.key(true);
  p.calFocus("first");
  p.calAgain();
  isAt(p, MON, "trip");
  assert.deepEqual(p.doc.sight, [["trip", "nearest"]]);
  // By a press of the pointer nothing is scrolled.
  const q = calendar();
  q.calFocus("first");
  q.calAgain();
  isAt(q, MON, "trip");
  assert.deepEqual(q.doc.sight, []);
  // A focus that has gone elsewhere meanwhile stays there.
  const r = calendar();
  r.env.outside.focus();
  r.calFocus("first");
  r.calAgain();
  same(r.doc.activeElement, r.env.outside);
  // A day without tasks: the view.
  const s = page();
  s.env.drawCal([]);
  s.calFocus("first");
  s.calAgain();
  same(s.doc.activeElement, s.env.home);
});

// The page's own drawing, which sees to the stop and the focus itself.
const calStops = (p) => p.env.cal.children.filter((el) => el.tabIndex === 0);

test("the month drawn anew has its stop, and the focus where it was", () => {
  const p = page({ lays: () => WEEK });
  p.drawView("month");
  assert.equal(calStops(p).length, 1);
  bar(p, TUE, "noon").focus();
  p.drawView("month");
  isAt(p, TUE, "noon");
  assert.equal(calStops(p).length, 1);
});

test("a week drawn anew has them once its answer is there", async () => {
  const p = page({ lays: () => WEEK });
  p.drawView("week");
  await settle();
  assert.equal(calStops(p).length, 1);
  bar(p, TUE, "noon").focus();
  p.drawView("week");
  same(p.doc.activeElement, p.doc.body);
  await settle();
  isAt(p, TUE, "noon");
  // Replaced after a refresh, with the answer in hand.
  p.replaceHours();
  isAt(p, TUE, "noon");
  assert.equal(calStops(p).length, 1);
});

test("a week that cannot be fetched gives the focus to the view", async () => {
  const p = page({ lays: () => WEEK });
  p.drawView("week");
  await settle();
  bar(p, TUE, "noon").focus();
  p.env.answer = Promise.reject(new Error("no server"));
  p.drawView("week");
  await settle();
  same(p.doc.activeElement, p.env.home);
});

test("the rest of a day pressed: the day opens at its first task", async () => {
  const p = page({
    lays: (view) =>
      view === "day" ? WEEK.filter(([day, id]) => day === THU && id) : WEEK,
  });
  p.drawView("month");
  bar(p, THU, "").focus();
  p.key(true);
  p.doc.activeElement.click();
  await settle();
  isAt(p, THU, "am");
});

test("a day chosen in the narrow month keeps the focus", () => {
  const p = page();
  const draw = () => {
    p.env.cal.replaceChildren();
    p.env.put(p.env.cal, "button", "cal-mini-day");
    p.env.put(p.env.cal, "button", "cal-mini-day selected");
  };
  draw();
  p.env.drawn = draw;
  p.env.cal.children[0].focus();
  p.chooseDay(new Date(2026, 11, 23));
  same(p.doc.activeElement, p.env.cal.children[1]);
  // Chosen without it, the focus stays where it is.
  p.env.outside.focus();
  p.chooseDay(new Date(2026, 11, 24));
  same(p.doc.activeElement, p.env.outside);
});

const inWords = (day) =>
  new Date(day + "T00:00:00").toLocaleDateString(undefined, {
    weekday: "long",
    day: "numeric",
    month: "long",
  });

test("a task's name in the calendar says its day, its time and that it is done", () => {
  const p = page();
  const item = { reminder: "Call Ann", complete: false };
  assert.equal(
    p.label(item, TUE, "09:00"),
    "Call Ann, " + inWords(TUE) + ", 09:00",
  );
  item.complete = true;
  assert.equal(
    p.label(item, TUE, "All day"),
    "Call Ann, " + inWords(TUE) + ", All day, done",
  );
  const more = p.env.put(p.env.cal, "button", "cal-item-more");
  more.dataset.day = TUE;
  p.more(more, "+2 more");
  assert.equal(more.getAttribute("aria-label"), "+2 more on " + inWords(TUE));
});

test("a bar says its hours, and what only its color says", () => {
  const p = page();
  const time = (fields) =>
    p.barTime(
      Object.assign(
        { start_minute: 545, end_minute: 1440, state: "future" },
        fields,
      ),
    );
  assert.equal(time({}), "09:05 to 24:00");
  assert.equal(time({ state: "overdue_active" }), "09:05 to 24:00, overdue");
  assert.equal(time({ is_all_day: true }), "All day");
  assert.equal(
    time({ is_all_day: true, state: "overdue_active" }),
    "All day, overdue",
  );
  // The mark of one overdue since another day is in the row of all day.
  assert.equal(
    time({
      is_all_day: true,
      is_marker: true,
      marker_label: "3d overdue",
      state: "overdue_active",
    }),
    "3d overdue",
  );
});

test("a button lies over every bar of the picture, day by day and by the hour", () => {
  const p = page();
  const seg = { start_minute: 540, end_minute: 600, state: "future" };
  const canvas = p.env.put(p.env.cal, "canvas");
  const after = p.env.put(p.env.cal, "div", "after");
  Object.assign(canvas, { offsetLeft: 8, offsetTop: 5 });
  // Two days of 100, after the 50 of the hours' names.
  canvas._hitRects = [
    { x: 152, y: 300, w: 96, h: 30, item_id: "b", seg: seg },
    { x: 152, y: 30, w: 47, h: 30, item_id: "c", seg: seg },
    { x: 201, y: 30, w: 47, h: 30, item_ids: ["d", "e", "f"], day: TUE },
    { x: 52, y: 60, w: 96, h: 30, item_id: "a", seg: seg },
  ];
  const items = {};
  ["a", "b", "c"].forEach((id) => {
    items[id] = { id: id, reminder: "Task " + id };
  });
  p.layBars(
    canvas,
    { days: [{ date: MON }, { date: TUE }], items: items },
    { colWidth: 100 },
    720,
  );
  const laid = p.env.cal.children.slice(1, -1);
  same(p.env.cal.children.at(-1), after);
  assert.deepEqual(
    laid.map((el) => [el.dataset.day, el.dataset.id, el.className]),
    [
      [MON, "a", "cal-bar"],
      [TUE, "c", "cal-bar"],
      [TUE, "", "cal-bar"],
      [TUE, "b", "cal-bar"],
    ],
  );
  assert.deepEqual(laid[0].style, {
    left: "60px",
    top: "65px",
    width: "96px",
    height: "30px",
  });
  assert.equal(
    laid[0].getAttribute("aria-label"),
    "Task a, " + inWords(MON) + ", 09:00 to 10:00",
  );
  assert.equal(
    laid[2].getAttribute("aria-label"),
    "+3 more on " + inWords(TUE),
  );
});

test("a low bar can be pressed on the free room under it", () => {
  const p = page();
  const low = { x: 0, y: 100, w: 50, h: 5 };
  const reach = (...others) => p.barReach(low, [low].concat(others), 720);
  assert.equal(reach(), 24);
  // To the next bar under it, not to one beside it or above.
  assert.equal(reach({ x: 40, y: 115, w: 50, h: 9 }), 15);
  assert.equal(reach({ x: 50, y: 115, w: 50, h: 9 }), 24);
  assert.equal(reach({ x: 0, y: 80, w: 50, h: 9 }), 24);
  assert.equal(p.barReach(low, [low], 110), 10);
  const high = { x: 0, y: 100, w: 50, h: 60 };
  assert.equal(p.barReach(high, [high], 720), 60);
});

// --- The menu buttons of the board's columns ---

test("a board drawn again gives the focus to the same column's button", () => {
  const p = page();
  const draw = (count) => {
    p.env.board.replaceChildren();
    for (let n = 0; n < count; n++) {
      const button = p.env.put(p.env.board, "button", "board-column-menu");
      button.dataset.column = String(n);
    }
  };
  draw(3);
  // The first one too, whose place is 0.
  [0, 2].forEach((n) => {
    p.env.board.children[n].focus();
    const had = p.focused();
    draw(3);
    p.focusAgain(had);
    same(p.doc.activeElement, p.env.board.children[n]);
  });
  // Its column is gone: the view.
  const had = p.focused();
  draw(2);
  p.focusAgain(had);
  same(p.doc.activeElement, p.env.home);
});

// --- N, / and ? ---

test("N adds a task, / searches, ? lists the keys", () => {
  const p = at(page(), "bed");
  assert.equal(press(p, "n").prevented, true);
  assert.deepEqual(p.env.calls, ["add"]);
  const q = page();
  assert.equal(press(q, "/").prevented, true);
  assert.deepEqual(q.env.calls, ["to search"]);
  assert.equal(q.awaited(), true);
  // Once there, a later way to the search does not take the focus.
  q.arrive();
  assert.equal(q.awaited(), false);
  const r = at(page(), "bed");
  assert.equal(press(r, "?", { shiftKey: true }).prevented, true);
  assert.equal(r.env.keysSheet.classList.contains("hidden"), false);
  r.closeKeys();
  standsAt(r, "bed");
  // With Caps Lock on.
  const s = page();
  press(s, "N");
  assert.deepEqual(s.env.calls, ["add"]);
});

test("/ in the search itself goes to its field", () => {
  const p = page({ view: "search" });
  press(p, "/");
  same(p.doc.activeElement, p.env.input);
  assert.deepEqual(p.env.calls, ["text selected"]);
  assert.equal(p.awaited(), false);
});

test("with Ctrl, Cmd or Alt they are the browser's, and Shift+N is no key", () => {
  const p = page();
  ["n", "/", "?"].forEach((key) =>
    ["ctrlKey", "metaKey", "altKey"].forEach((held) =>
      assert.equal(press(p, key, { [held]: true }).prevented, false),
    ),
  );
  assert.equal(press(p, "N", { shiftKey: true }).prevented, false);
  assert.equal(press(p, "n", { repeat: true }).prevented, false);
  assert.equal(press(p, "n", { isComposing: true }).prevented, false);
  assert.equal(press(p, "x").prevented, false);
  assert.deepEqual(p.env.calls, []);
});

test("in a field they are text, and in a list to choose from too", () => {
  const p = page({ view: "search" });
  p.env.input.focus();
  const select = p.env.put(p.env.search, "select");
  [p.env.input, select].forEach((field) => {
    field.focus();
    ["n", "/", "?"].forEach((key) =>
      assert.equal(press(p, key).prevented, false),
    );
  });
  assert.deepEqual(p.env.calls, []);
  // A checkbox is not typed in.
  const q = page();
  task(q, "bed").children[0].focus();
  press(q, "n");
  assert.deepEqual(q.env.calls, ["add"]);
});

test("nothing happens under a menu, a sheet, the sign-in or a card being moved", () => {
  const covers = {
    "a menu": (p) => p.set("activeContextMenu", {}),
    "a card being moved": (p) => p.set("moveMode", {}),
    "an explanation": (p) => p.set("_METRIC_INFO_OPEN", {}),
    "the sign-in": (p) => p.set("pinScreenUp", true),
    "a page still starting": (p) => p.set("appReady", false),
  };
  ["keys", "add", "list", "sort"].forEach((name) => {
    covers["the sheet " + name] = (p) =>
      p.env[name + "Sheet"].classList.remove("hidden");
  });
  Object.keys(covers).forEach((what) => {
    const p = at(page(), "bed");
    covers[what](p);
    ["n", "/", "?", "ArrowDown", "Enter", " ", "Delete"].forEach((key) =>
      assert.equal(press(p, key).prevented, false, what + ": " + key),
    );
    standsAt(p, "bed");
    assert.deepEqual(p.env.calls, [], what);
  });
  // A sheet on its way out covers nothing.
  const p = page();
  p.env.addSheet.className = "sheet closing";
  press(p, "?");
  assert.equal(p.env.keysSheet.classList.contains("hidden"), false);
});

test("a task open beside the view leaves the keys to it; over it, it does not", () => {
  const wide = at(page(), "bed");
  wide.env.detailSheet.classList.remove("hidden");
  press(wide, "ArrowDown");
  standsAt(wide, "soil");
  const narrow = at(page({ narrow: true }), "bed");
  narrow.env.detailSheet.classList.remove("hidden");
  press(narrow, "ArrowDown");
  standsAt(narrow, "bed");
});

test("switched off, only the single keys are gone", () => {
  const p = at(page({ kept: { pytodo_single_keys: "off" } }), "bed");
  ["n", "/", "?"].forEach((key) =>
    assert.equal(press(p, key).prevented, false),
  );
  assert.deepEqual(p.env.calls, []);
  press(p, "ArrowDown");
  standsAt(p, "soil");
  press(p, "Enter");
  assert.deepEqual(p.env.calls, ["to #/item/soil"]);
  // Switched on again, and never touched, they are there.
  const q = page({ kept: { pytodo_single_keys: "on" } });
  press(q, "n");
  assert.deepEqual(q.env.calls, ["add"]);
});

test("a key another part of the page has taken is left", () => {
  const p = at(page(), "bed");
  task(p, "bed").addEventListener("keydown", (e) => e.preventDefault());
  press(p, "ArrowDown");
  press(p, "n");
  standsAt(p, "bed");
  assert.deepEqual(p.env.calls, []);
});

// --- The menu ---

const content = (p) => p.menu().querySelector(".context-menu-content");
const placed = (p) => [content(p).style.left, content(p).style.top];
const entries = (p) =>
  p
    .menu()
    .querySelectorAll("button")
    .map((el) => el.children.map((part) => part.textContent)[0] || "Cancel");

test("the menu's corner is where it was asked for", () => {
  const p = page();
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 120, y: 90 });
  assert.equal(p.menu().classList.contains("at-pointer"), true);
  assert.deepEqual(placed(p), ["120px", "90px"]);
  assert.deepEqual(entries(p), ["Edit", "Priority", "Delete"]);
});

test("near an edge the whole of it is in the window, 8 px from it", () => {
  const p = page();
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 990, y: 790 });
  assert.deepEqual(placed(p), ["792px", "492px"]);
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 2, y: 3 });
  assert.deepEqual(placed(p), ["8px", "8px"]);
  // In a window smaller than the menu its top is what is seen.
  p.env.height = 200;
  p.resize();
  assert.deepEqual(placed(p), ["8px", "8px"]);
});

test("a window made smaller under the menu takes it along", () => {
  const p = page();
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 700, y: 400 });
  p.env.width = 600;
  p.resize();
  assert.deepEqual(placed(p), ["392px", "400px"]);
  p.close();
  p.resize();
  // The sheet of a finger has no place to be kept at.
  p.open("Bed", p.env.actions({ id: "bed" }));
  p.resize();
  assert.equal(content(p).style.left, undefined);
});

test("without a place it is the sheet, with its Cancel", () => {
  const p = page();
  p.open("Bed", p.env.actions({ id: "bed" }));
  assert.equal(p.menu().classList.contains("at-pointer"), false);
  assert.deepEqual(entries(p), ["Edit", "Priority", "Delete", "Cancel"]);
});

test("a submenu opens at the same place", () => {
  const p = at(page(), "bed");
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 120, y: 90 });
  p.menu().querySelectorAll("button")[1].click();
  assert.deepEqual(entries(p), ["High"]);
  assert.deepEqual(placed(p), ["120px", "90px"]);
  p.close();
  standsAt(p, "bed");
});

test("opened by key the menu is at the task, and closing gives it the focus", () => {
  ["ContextMenu", "F10"].forEach((key) => {
    const p = at(page(), "bed");
    p.key(true);
    assert.equal(press(p, key, { shiftKey: key === "F10" }).prevented, true);
    assert.deepEqual(placed(p), ["124px", "110px"]);
    same(p.doc.activeElement, p.menu().querySelectorAll("button")[0]);
    assert.equal(p.doc.focused.focusVisible, true);
    p.close();
    standsAt(p, "bed");
  });
  // F10 alone is the browser's.
  const p = at(page(), "bed");
  assert.equal(press(p, "F10").prevented, false);
  assert.equal(p.menu(), null);
});

test("closed after a draw the focus is at the same task, drawn again", () => {
  const p = at(page(), "bed");
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 1, y: 1 });
  p.env.drawList(LIST);
  p.close();
  standsAt(p, "bed");
  // Gone meanwhile: the next one.
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 1, y: 1 });
  p.env.drawList(["seeds", "soil"]);
  p.close();
  standsAt(p, "soil");
});

test("Up, Down, Home and End go round the menu's entries", () => {
  const p = page();
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 1, y: 1 });
  const all = p.menu().querySelectorAll("button");
  const goes = (key, to) => {
    assert.equal(press(p, key).prevented, true);
    same(p.doc.activeElement, all[to]);
  };
  goes("ArrowDown", 1);
  goes("End", 2);
  goes("ArrowDown", 0);
  goes("ArrowUp", 2);
  goes("Home", 0);
  assert.equal(press(p, "x").prevented, false);
});

test("the right button opens the menu at the pointer, not the browser's", () => {
  const p = page();
  const asked = [];
  p.rightClick(task(p, "bed"), (place) => asked.push(place));
  const above = [];
  p.env.rows.addEventListener("contextmenu", () => above.push(1));
  const e = task(p, "bed").send("contextmenu", { clientX: 33, clientY: 44 });
  assert.equal(e.prevented, true);
  assert.deepEqual(asked, [{ x: 33, y: 44 }]);
  // A card around a subtask does not open a menu of its own.
  assert.deepEqual(above, []);
});

test("asked for by key it is at the element, whatever place the browser gives", () => {
  const p = page();
  const asked = [];
  p.rightClick(task(p, "bed"), (place) => asked.push(place));
  p.key(true);
  task(p, "bed").send("contextmenu", { clientX: 0, clientY: 0 });
  assert.deepEqual(asked, [{ x: 124, y: 110 }]);
});

test("a finger held down and a field keep what they had", () => {
  const p = page();
  const asked = [];
  p.rightClick(task(p, "bed"), (place) => asked.push(place));
  p.pointer("touch");
  assert.equal(task(p, "bed").send("contextmenu").prevented, false);
  p.pointer("mouse");
  const field = p.env.put(task(p, "bed"), "input");
  assert.equal(field.send("contextmenu").prevented, false);
  assert.deepEqual(asked, []);
  // Keys on a device that is also touched.
  p.pointer("touch");
  p.key(true);
  task(p, "bed").send("contextmenu");
  assert.equal(asked.length, 1);
});

test("Ctrl and a click: the press that asked for the menu opens no second one", () => {
  const p = page();
  const held = [];
  p.longPress(task(p, "bed"), () => held.push(1));
  const down = { button: 0, clientX: 5, clientY: 5, pointerType: "mouse" };
  task(p, "bed").send("pointerdown", down);
  task(p, "bed").send("contextmenu");
  assert.equal(p.env.timers[0].cleared, true);
  // A finger's hold goes on: the browser sends the same event for it.
  p.pointer("touch");
  task(p, "bed").send("pointerdown", down);
  task(p, "bed").send("contextmenu");
  assert.equal(p.env.timers[1].cleared, undefined);
  p.env.timers[1].run();
  assert.deepEqual(held, [1]);
});

test("a mouse held down opens the menu at the pointer, a finger the sheet", () => {
  const p = page();
  const press = { clientX: 5, clientY: 6 };
  const place = (kind) => p.mousePlace({ ...press, pointerType: kind });
  assert.deepEqual(place("mouse"), { x: 5, y: 6 });
  assert.equal(place("touch"), undefined);
  assert.equal(place("pen"), undefined);
});

test("the right button beside the menu asks what is behind it for its own", () => {
  const p = page();
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 100, y: 100 });
  const menu = p.menu();
  const backdrop = menu.querySelector(".context-menu-backdrop");
  const sent = [];
  task(p, "soil").dispatchEvent = (e) => sent.push(e);
  p.env.atPoint = [backdrop, menu, task(p, "soil"), p.env.rows];
  const e = backdrop.send("contextmenu", { clientX: 7, clientY: 8 });
  assert.equal(e.prevented, true);
  assert.equal(p.menu(), null);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].type, "contextmenu");
  assert.deepEqual(
    [sent[0].fields.clientX, sent[0].fields.clientY, sent[0].fields.bubbles],
    [7, 8, true],
  );
});

test("on the menu itself it does nothing, and a finger does not close it", () => {
  const p = page();
  p.open("Bed", p.env.actions({ id: "bed" }), { x: 100, y: 100 });
  const entry = p.menu().querySelectorAll("button")[0];
  assert.equal(entry.send("contextmenu").prevented, true);
  assert.notEqual(p.menu(), null);
  p.pointer("touch");
  const backdrop = p.menu().querySelector(".context-menu-backdrop");
  assert.equal(backdrop.send("contextmenu").prevented, false);
  assert.notEqual(p.menu(), null);
});
