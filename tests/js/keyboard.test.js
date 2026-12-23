// The page by keyboard, and its menu by the right button (#66): the one
// stop of Tab among the tasks, what the keys do on a task, N, / and ?,
// the menu at the pointer, and where the focus goes (markTabStop,
// taskKey, tickTask, singleKey, showContextMenu, placeMenu,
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
        "standsForTask",
        "markTabStop",
        "tasksIn",
        "tasksAround",
        "tasksNear",
        "taskAcross",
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
