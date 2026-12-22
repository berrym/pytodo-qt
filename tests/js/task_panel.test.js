// An open task in a wide window is a panel beside the view, which stays
// in use (#66): how it opens, follows its task, is drawn again around a
// field in use, is marked in the view and closes; what Escape closes and
// where the focus goes (openDetailSheet, followShownTask, replaceTask,
// hideDetailSheet, markOpenTask, keepingTaskInPlace, giveFocusBack,
// onRouteChange and what they call in src/pytodo_qt/web/static/app.js).
// Run by tests/test_web_pwa.py with `node --test`.
//
// The functions are taken out of the page's script as text and run
// against stand-ins for the page and the server.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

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

// --- A page of elements, as far as these functions use one ---

// One step of a selector: a tag, an id, classes, attributes, :not().
function matchesStep(el, step) {
  if (step === "*") return true;
  const parts = step.match(
    /^[a-z0-9]+|#[\w-]+|\.[\w-]+|\[[^\]]+\]|:not\([^)]+\)/gi,
  );
  assert.equal(parts.join(""), step, "a selector the stand-in knows");
  return parts.every((part) => {
    if (part[0] === "#") return el.id === part.slice(1);
    if (part[0] === ".") return el.classList.contains(part.slice(1));
    if (part[0] === ":") return !matchesStep(el, part.slice(5, -1));
    if (part[0] === "[") {
      const [, name, value] = /^\[([\w-]+)(?:="(.*)")?\]$/.exec(part);
      const has = el.getAttribute(name);
      return value === undefined ? has !== null : has === value;
    }
    return el.tagName === part.toUpperCase();
  });
}

function matches(el, selector) {
  return selector.split(",").some((one) => {
    const steps = one.trim().split(/\s+/);
    let at = el;
    if (!matchesStep(at, steps.pop())) return false;
    while (steps.length > 0) {
      const child = steps[steps.length - 1] === ">";
      if (child) steps.pop();
      const step = steps.pop();
      at = at.parentElement;
      while (at && !child && !matchesStep(at, step)) at = at.parentElement;
      if (!at || !matchesStep(at, step)) return false;
    }
    return true;
  });
}

function makePage() {
  const doc = { listeners: {} };
  const below = (el) =>
    el.children.flatMap((child) => [child].concat(below(child)));

  function rise(el, type, fields) {
    const event = Object.assign(
      {
        target: el,
        prevented: false,
        preventDefault() {
          event.prevented = true;
        },
      },
      fields,
    );
    for (let at = el; at; at = at.parentElement) {
      (at.listeners[type] || []).slice().forEach((run) => run(event));
    }
    (doc.listeners[type] || []).slice().forEach((run) => run(event));
    return event;
  }

  doc.createElement = function (tag) {
    const classes = [];
    const el = {
      tagName: tag.toUpperCase(),
      id: "",
      type: tag === "input" ? "text" : "",
      children: [],
      parentElement: null,
      attributes: {},
      dataset: {},
      listeners: {},
      style: {},
      textContent: "",
      value: "",
      rect: { top: 0, bottom: 0 },
      scrollTop: 0,
      get isConnected() {
        return (
          el === doc.body ||
          (!!el.parentElement && el.parentElement.isConnected)
        );
      },
      get childNodes() {
        return el.children;
      },
      get firstChild() {
        return el.children[0] || null;
      },
      get lastChild() {
        return el.children[el.children.length - 1] || null;
      },
      classList: {
        add: (...names) =>
          names.forEach((name) => {
            if (!classes.includes(name)) classes.push(name);
          }),
        remove: (...names) =>
          names.forEach((name) => {
            if (classes.includes(name))
              classes.splice(classes.indexOf(name), 1);
          }),
        contains: (name) => classes.includes(name),
        toggle: (name, on) =>
          on ? el.classList.add(name) : el.classList.remove(name),
        get 0() {
          return classes[0];
        },
      },
      get className() {
        return classes.join(" ");
      },
      set className(text) {
        classes.length = 0;
        text.split(" ").forEach((name) => name && classes.push(name));
      },
      setAttribute: (name, value) => {
        el.attributes[name] = String(value);
      },
      getAttribute: (name) => {
        if (name === "data-id") return el.dataset.id || null;
        if (name === "tabindex" && el.tabIndex !== undefined) {
          return String(el.tabIndex);
        }
        return name in el.attributes ? el.attributes[name] : null;
      },
      removeAttribute: (name) => {
        delete el.attributes[name];
      },
      addEventListener: (type, run) => {
        (el.listeners[type] = el.listeners[type] || []).push(run);
      },
      removeEventListener: (type, run) => {
        el.listeners[type] = (el.listeners[type] || []).filter(
          (kept) => kept !== run,
        );
      },
      appendChild: (child) => el.insertBefore(child, null),
      insertBefore: (child, before) => {
        // An element that is moved loses the focus as one taken out.
        if (child.parentElement) child.remove();
        child.parentElement = el;
        const at = before ? el.children.indexOf(before) : el.children.length;
        assert.notEqual(at, -1, "what it goes before is there");
        el.children.splice(at, 0, child);
        return child;
      },
      remove: () => {
        if (!el.parentElement) return;
        if (el.contains(doc.activeElement)) doc.activeElement = doc.body;
        const from = el.parentElement.children;
        from.splice(from.indexOf(el), 1);
        el.parentElement = null;
      },
      replaceWith: (other) => {
        const parent = el.parentElement;
        parent.insertBefore(other, el);
        el.remove();
      },
      replaceChildren: (...children) => {
        el.children.slice().forEach((child) => child.remove());
        children.forEach((child) => el.appendChild(child));
      },
      contains: (other) => other === el || below(el).includes(other),
      matches: (selector) => matches(el, selector),
      closest: (selector) => {
        for (let at = el; at; at = at.parentElement) {
          if (matches(at, selector)) return at;
        }
        return null;
      },
      querySelectorAll: (selector) =>
        below(el).filter((child) => matches(child, selector)),
      querySelector: (selector) => el.querySelectorAll(selector)[0] || null,
      getElementsByClassName: (name) =>
        below(el).filter((child) => child.classList.contains(name)),
      // On screen: in the page, in no view but the one shown and in no
      // sheet that is hidden.
      getClientRects: () => {
        for (let at = el; at; at = at.parentElement) {
          if (at.classList.contains("hidden")) return [];
          if (at.classList.contains("view") && !at.classList.contains("active"))
            return [];
        }
        return el.isConnected ? [el.rect] : [];
      },
      getBoundingClientRect: () => el.rect,
      scrollIntoView: (how) => {
        doc.sight.push([el.dataset.id, how.block]);
      },
      focus: (how) => {
        const before = doc.activeElement;
        if (before === el || el.getClientRects().length === 0) return;
        doc.focused = how || null;
        doc.activeElement = el;
        if (before !== doc.body) {
          if (before.changed) before.changed();
          rise(before, "focusout");
        }
      },
      blur: () => {
        if (doc.activeElement !== el) return;
        doc.activeElement = doc.body;
        if (el.changed) el.changed();
        rise(el, "focusout");
      },
      send: (type, fields) => rise(el, type, fields),
      click: () => rise(el, "click"),
    };
    return el;
  };
  doc.sight = [];
  doc.addEventListener = (type, run) => {
    (doc.listeners[type] = doc.listeners[type] || []).push(run);
  };
  doc.body = doc.createElement("body");
  doc.activeElement = doc.body;
  doc.querySelectorAll = (selector) => doc.body.querySelectorAll(selector);
  doc.getElementById = (id) => doc.querySelectorAll("#" + id)[0] || null;
  return doc;
}

const TASKS = [
  { id: "seeds", reminder: "Order seeds", priority: 2, updated_at: 1 },
  { id: "bed", reminder: "Build a bed", priority: 2, updated_at: 1 },
  { id: "soil", reminder: "Soil", parent_id: "bed", updated_at: 1 },
  { id: "report", reminder: "Write the report", updated_at: 1 },
];

// options:
//   narrow   the window is less than 1024 px wide
//   hash     the address, "#/" where none is given
function page(options) {
  const env = Object.assign(
    { wide: true, hash: "#/", calls: [], toasts: [], timers: [], scrolled: 0 },
    options,
  );
  if (env.narrow) env.wide = false;
  const doc = makePage();
  env.doc = doc;
  const put = (parent, tag, className, id) => {
    const el = parent.appendChild(doc.createElement(tag));
    if (className) el.className = className;
    if (id) el.id = id;
    return el;
  };
  const header = put(doc.body, "header", "", "header");
  header.rect = { top: 0, bottom: 50 };
  env.side = put(doc.body, "button", "list-row-name");
  const main = put(doc.body, "main", "", "main");
  env.home = put(main, "section", "view active", "view-home");
  env.rows = put(env.home, "div", "", "items-container");
  env.calendar = put(env.home, "div", "", "cal-container");
  env.search = put(main, "section", "view", "view-search");
  env.results = put(env.search, "div", "", "search-results");
  put(main, "section", "view", "view-settings");
  const sheet = (id) => {
    const el = put(doc.body, "div", "sheet hidden", id);
    el.content = put(el, "div", "sheet-content");
    return el;
  };
  env.sheet = sheet("detail-sheet");
  env.close = put(env.sheet.content, "button", "sheet-close", "detail-close");
  env.body = put(env.sheet.content, "div", "", "detail-body");
  env.addSheet = sheet("add-sheet");
  env.addInput = put(env.addSheet.content, "input", "", "add-input");
  env.addButton = put(env.addSheet.content, "button", "add-button");
  env.listSheet = sheet("list-sheet");
  put(env.listSheet.content, "button", "sheet-close");
  env.sortSheet = sheet("sort-sheet");
  put(env.sortSheet.content, "button", "sheet-close");
  env.put = put;
  env.tasks = JSON.parse(JSON.stringify(TASKS));
  // A row for each task of the list, 60 px high.
  env.drawRows = (into, tasks) => {
    into.replaceChildren();
    tasks.forEach((task, at) => {
      const row = put(into, "div", "item");
      row.dataset.id = task.id;
      row.rect = { top: 60 + at * 60, bottom: 120 + at * 60 };
      put(row, "input", "item-checkbox").type = "checkbox";
      put(row, "button", "delete");
    });
  };
  env.drawRows(env.rows, env.tasks);

  return Object.assign(
    { env: env, doc: doc },
    new Function(
      "env",
      "document",
      [
        "var window = { innerHeight: 900, matchMedia: function () { return { matches: !!env.still }; }, scrollBy: function (x, y) { env.scrolled += y; } };",
        "var setTimeout = function (run, wait) { env.timers.push({ run: run, wait: wait }); };",
        "var location = { get hash() { return env.hash; }, set hash(to) { if (to === env.hash) return; env.hash = to; env.state = null; env.calls.push('to ' + to); } };",
        "var history = { get state() { return env.state || null; }, replaceState: function (state) { env.state = state; } };",
        "var wideWindow = { get matches() { return env.wide; } };",
        "var fingerprint = JSON.stringify;",
        /\n  var NOT_TYPED_IN =[\s\S]*?;\n/.exec(source)[0],
        functionText("isTypedIn"),
        "var detailSheet = env.sheet, detailClose = env.close, detailBody = env.body;",
        "var addSheet = env.addSheet, listSheet = env.listSheet, sortSheet = env.sortSheet;",
        "var calContainer = env.calendar;",
        "var lastWasKey = false;",
        // The keyboard and Escape.
        "function undoKey() { return null; }",
        "var activeContextMenu = null, moveMode = null, _METRIC_INFO_OPEN = null;",
        "function closeContextMenu() { env.calls.push('menu closed'); activeContextMenu = null; }",
        "function exitMoveMode() { env.calls.push('move left'); moveMode = null; }",
        "function _closeMetricInfoPopover() { env.calls.push('explanation closed'); _METRIC_INFO_OPEN = null; }",
        "function closeAddSheet() { animateSheetClose(addSheet); }",
        "function closeListSheet() { animateSheetClose(listSheet); }",
        "function closeSortSheet() { animateSheetClose(sortSheet); }",
        statementText(
          '  document.addEventListener("keydown", function (e) {\n    var asked',
          "\n  });\n",
        ),
        functionText("focusStops"),
        functionText("holdFocus"),
        functionText("trapFocus"),
        functionText("releaseFocusTrap"),
        functionText("focusInPlace"),
        functionText("isOnScreen"),
        functionText("noteFocus"),
        functionText("giveFocusBack"),
        functionText("animateSheetClose"),
        functionText("arrangeDetailSheet"),
        // The address and the views.
        functionText("getRoute"),
        functionText("navigateTo"),
        functionText("shownView"),
        "var viewOrder = ['home', 'search', 'settings'], prevView = 'home';",
        "var bottomNav = { querySelectorAll: function () { return []; } }, viewToggle = null, tappedTask = null;",
        "function showHeaderTitle() {}",
        "function markChosenList() {}",
        "function _fitCalendar() { env.calls.push('calendar fitted, room taken: ' + !env.sheet.classList.contains('hidden')); }",
        "function refreshSearch() { env.calls.push('searched'); }",
        "function searchAgain() { env.calls.push('searched again'); }",
        "function refreshSettings() {}",
        functionText("showView"),
        functionText("onRouteChange"),
        // The task and what is known of it.
        "var currentListId = 'home', shownListId = 'home', listIsServers = true;",
        "var cachedItems = env.tasks, cachedBoardData = { board_columns: ['To Do', 'Done'] };",
        "var QueueRules = {",
        "  queuedAdds: function (changes, list) { return list === 'home' ? env.queued || [] : []; },",
        "  withQueuedChanges: function (items) { return items; },",
        "  boardWithQueuedChanges: function (board) { return board; },",
        "};",
        "function waitingChanges() { return []; }",
        // The list drawn from what the server last sent.
        "var serverItems = env.tasks, serverBoardData = null, viewMode = 'list';",
        "function renderItems(items) { env.drawRows(env.rows, items); }",
        functionText("showQueuedChanges"),
        "var pressHeld = false;",
        "function redrawHeld() { return pressHeld; }",
        "function openTaskOfAnotherList(id) { env.calls.push('looked for ' + id); }",
        "function showToast(text) { env.toasts.push(text); }",
        "var pendingItemFields = {}, sentItemFields = {};",
        "var shownTask = null, deletingHere = {}, goneTask = null;",
        functionText("subtasksOf"),
        functionText("waitingSubtasksOf"),
        functionText("withEdits"),
        functionText("taskDrawnFrom"),
        functionText("openDetailSheet"),
        functionText("followShownTask"),
        statementText(
          '    detailBody.addEventListener("focusout", function () {',
          "\n    });\n",
        ),
        functionText("partName"),
        functionText("partOf"),
        functionText("partNamed"),
        functionText("replaceAround"),
        functionText("replaceTask"),
        // The sheet as drawTask makes it, with a few of its parts.
        "function drawTask(item) {",
        "  env.draws = (env.draws || 0) + 1;",
        "  item = withEdits(item);",
        "  var body = document.createElement('div');",
        "  var part = function (name) { var p = env.put(body, 'div', 'detail-field'); env.put(p, 'label').textContent = name; return p; };",
        "  env.put(part('Status'), 'button', 'btn-toggle').textContent = item.complete ? 'Completed' : 'Mark Complete';",
        "  var title = env.put(part('Task'), 'textarea');",
        "  title.value = item.reminder;",
        "  title.changed = function () { if (title.value !== item.reminder) env.calls.push('saved ' + item.id + ': ' + title.value); };",
        "  var priority = env.put(part('Priority'), 'div', 'detail-priority-btns');",
        "  [1, 2, 3].forEach(function (level) { env.put(priority, 'button', level === item.priority ? 'active' : '').textContent = level; });",
        "  var repeat = part('Recurrence');",
        "  env.put(env.put(repeat, 'div', 'detail-recurrence-row'), 'select').value = item.repeat || '';",
        "  if (item.repeat) env.put(env.put(repeat, 'div', 'detail-recurrence-end'), 'input').type = 'date';",
        "  if (item.pomodoros) env.put(body, 'div', 'detail-pomodoros').textContent = item.pomodoros;",
        "  if (!item.parent_id) {",
        "    var subtasks = part('Subtasks');",
        "    subtasksOf(item.id).forEach(function (sub) {",
        "      var line = env.put(subtasks, 'div', 'detail-subtask-row');",
        "      line.textContent = sub.reminder;",
        "      env.put(line, 'input').type = 'checkbox';",
        "    });",
        "    env.put(env.put(subtasks, 'div', 'detail-add-subtask'), 'input');",
        "  }",
        "  var said = env.put(body, 'div', 'detail-save-indicator');",
        "  if (item.unsent) env.put(said, 'span', 'item-unsent');",
        "  env.put(body, 'button', 'detail-delete');",
        "  return body;",
        "}",
        functionText("leaveDetailSheet"),
        functionText("closeDetailSheet"),
        functionText("hideDetailSheet"),
        functionText("openTaskId"),
        functionText("markIfOpen"),
        functionText("markOpenTask"),
        functionText("onScreenIn"),
        functionText("taskOnScreen"),
        functionText("keepingTaskInPlace"),
        functionText("focusedTask"),
        functionText("focusTaskAgain"),
        functionText("_outlineOpenTask"),
        "return {",
        // As the browser tells of a new address.
        "  go: function (hash) { env.hash = hash; env.state = null; onRouteChange(); },",
        "  tap: function (id) { tappedTask = id; env.hash = '#/item/' + id; env.state = null; onRouteChange(); },",
        "  back: function (hash, state) { env.hash = hash; env.state = state; onRouteChange(); },",
        "  route: onRouteChange,",
        "  follow: followShownTask,",
        "  drawn: function (tasks) { serverItems = tasks; showQueuedChanges(); },",
        "  closePanel: closeDetailSheet,",
        "  arrange: arrangeDetailSheet,",
        "  trap: trapFocus, letGo: releaseFocusTrap, closeSheet: animateSheetClose,",
        "  giveBack: giveFocusBack,",
        "  mark: markOpenTask, outline: _outlineOpenTask,",
        "  focused: focusedTask, focusAgain: focusTaskAgain,",
        "  shownView: shownView,",
        "  shown: function () { return shownTask; },",
        "  tasks: function (tasks) { cachedItems = tasks; },",
        "  chosen: function (id) { currentListId = id; },",
        "  readFor: function (id) { shownListId = id; },",
        "  fromServer: function (yes) { listIsServers = yes; },",
        "  press: function (held) { pressHeld = held; },",
        "  key: function (yes) { lastWasKey = yes; },",
        "  deleting: deletingHere,",
        "  gone: function () { return goneTask; },",
        "  pending: function () { return pendingItemFields; },",
        "  sent: function (id, fields) { sentItemFields[id] = fields; },",
        "  menu: function () { activeContextMenu = {}; },",
        "  moving: function () { moveMode = {}; },",
        "  explained: function () { _METRIC_INFO_OPEN = {}; },",
        "};",
      ].join("\n"),
    )(env, doc),
  );
}

// The same element. Named in a few words where it is not: an element leads
// to the whole page, and assert.equal would write all of it out.
const named = (el) =>
  el &&
  [el.tagName, el.id, el.className, el.dataset.id].filter(Boolean).join(" ");
const same = (el, expected) =>
  assert.ok(el === expected, named(el) + " is not " + named(expected));

const isOpen = (p) => !p.env.sheet.classList.contains("hidden");
const field = (p) => p.env.body.querySelector("textarea");
const button = (p, name) => p.env.body.querySelector("." + name);
const row = (p, id) =>
  p.env.rows.querySelectorAll(".item").find((el) => el.dataset.id === id);
const marked = (p) =>
  p.doc
    .querySelectorAll("#main .open-task")
    .filter((el) => el.getAttribute("aria-current") === "true")
    .map((el) => el.dataset.id);
const level = (p) => p.env.body.querySelector(".active").textContent;
const change = (p, id, fields) =>
  p.tasks(
    TASKS.map((task) =>
      task.id === id ? Object.assign({}, task, fields) : task,
    ),
  );
const later = (p) => {
  const due = p.env.timers;
  p.env.timers = [];
  due.forEach((timer) => timer.run());
};

// --- It opens ---

test("a task opens beside the view: the room is taken, then the calendar fitted, and the row marked", () => {
  const p = page();
  p.tap("bed");
  assert.equal(isOpen(p), true);
  assert.equal(field(p).value, "Build a bed");
  assert.deepEqual(marked(p), ["bed"]);
  assert.ok(p.env.calls.includes("calendar fitted, room taken: true"));
  same(p.doc.activeElement, p.env.close);
  // Tab goes in and out of it.
  assert.equal(p.env.sheet._focusTrapHandler || null, null);
});

test("another task opens in the same panel, from its top", () => {
  const p = page();
  p.tap("bed");
  p.env.sheet.content.scrollTop = 300;
  p.tap("seeds");
  assert.equal(field(p).value, "Order seeds");
  assert.deepEqual(marked(p), ["seeds"]);
  assert.equal(row(p, "bed").getAttribute("aria-current"), null);
  assert.equal(p.env.sheet.content.scrollTop, 0);
});

test("what was typed for a task left by the browser's Back is saved for that task", () => {
  const p = page();
  p.tap("bed");
  p.tap("seeds");
  field(p).focus();
  field(p).value = "Order more seeds";
  p.go("#/item/bed");
  assert.ok(p.env.calls.includes("saved seeds: Order more seeds"));
  assert.equal(field(p).value, "Build a bed");
});

test("a task of another list is looked for: the panel stays and takes no edits meanwhile", () => {
  const p = page();
  p.tap("bed");
  p.go("#/item/elsewhere");
  assert.ok(p.env.calls.includes("looked for elsewhere"));
  assert.equal(isOpen(p), true);
  assert.equal(p.env.body.inert, true);
  // Its list is read, and has it.
  p.tasks(TASKS.concat([{ id: "elsewhere", reminder: "Found" }]));
  p.route();
  assert.equal(p.env.body.inert, false);
  assert.equal(field(p).value, "Found");
});

test("in a narrow window the sheet does not wait open for a task of another list", () => {
  const p = page({ narrow: true });
  p.tap("bed");
  p.go("#/item/elsewhere");
  assert.equal(isOpen(p), false);
  assert.equal(p.shown(), null);
});

// --- It follows the task ---

test("a task that changed is drawn again, one that did not is left", () => {
  const p = page();
  p.tap("bed");
  assert.equal(p.env.draws, 1);
  p.follow();
  assert.equal(p.env.draws, 1);
  change(p, "bed", { complete: true });
  p.follow();
  assert.equal(button(p, "btn-toggle").textContent, "Completed");
  p.follow();
  assert.equal(p.env.draws, 2);
});

for (const [what, happens] of [
  ["a subtask of it", (p) => change(p, "soil", { complete: true })],
  [
    "a subtask that waits to be sent",
    (p) => (p.env.queued = [{ id: "q", parent_id: "bed" }]),
  ],
]) {
  test("a change to " + what + " is a change to what the panel shows", () => {
    const p = page();
    p.tap("bed");
    happens(p);
    p.follow();
    assert.equal(p.env.draws, 2);
  });
}

test("a change to another task is none", () => {
  const p = page();
  p.tap("bed");
  change(p, "seeds", { complete: true });
  p.env.queued = [{ id: "q", parent_id: "seeds" }];
  p.follow();
  assert.equal(p.env.draws, 1);
});

test("the panel drawn again stays where it was scrolled to", () => {
  for (const inUse of [false, true]) {
    const p = page();
    p.tap("bed");
    if (inUse) field(p).focus();
    // A browser scrolls to the top what is emptied, if only for a moment.
    const content = p.env.sheet.content;
    for (const name of ["replaceChildren", "insertBefore"]) {
      const puts = p.env.body[name];
      p.env.body[name] = (...what) => {
        content.scrollTop = 0;
        return puts(...what);
      };
    }
    content.scrollTop = 300;
    change(p, "bed", { complete: true });
    p.follow();
    assert.equal(button(p, "btn-toggle").textContent, "Completed");
    assert.equal(content.scrollTop, 300);
  }
});

test("an edit sent shows at once, and one refused goes back to what was", () => {
  const p = page();
  p.tap("bed");
  p.sent("bed", { priority: 1 });
  p.follow();
  assert.equal(level(p), 1);
  p.sent("bed", undefined);
  p.follow();
  assert.equal(level(p), 2);
});

test("an edit on its way is not taken back by a draw", () => {
  const p = page();
  p.tap("bed");
  p.sent("bed", { priority: 1 });
  change(p, "bed", { complete: true });
  p.follow();
  assert.equal(level(p), 1);
  // One that waits to be sent is the newer of two.
  p.pending().bed = { priority: 3 };
  change(p, "bed", {});
  p.follow();
  assert.equal(level(p), 3);
});

test("a redraw waits while the panel is pressed, and is made after it", () => {
  const p = page();
  p.tap("bed");
  p.press(true);
  change(p, "bed", { complete: true });
  p.follow();
  assert.equal(p.env.draws, 1);
  p.press(false);
  p.follow();
  assert.equal(p.env.draws, 2);
});

test("an edit refused as out of date waits for the person to choose", () => {
  const p = page();
  p.tap("bed");
  button(p, "detail-save-indicator").className =
    "detail-save-indicator detail-conflict";
  change(p, "bed", { complete: true });
  p.follow();
  assert.equal(p.env.draws, 1);
});

test("nothing is followed while another task is on its way, or with none open", () => {
  const p = page();
  p.follow();
  p.tap("bed");
  p.go("#/item/elsewhere");
  p.tasks([]);
  p.follow();
  assert.equal(isOpen(p), true);
  assert.deepEqual(p.env.toasts, []);
});

// --- A field in use stays in the page ---

test("the rest is drawn around a field in use, which keeps its text", () => {
  const p = page();
  p.tap("bed");
  const title = field(p);
  title.focus();
  title.value = "Build a bed and";
  change(p, "bed", { priority: 1, complete: true, pomodoros: "2 sessions" });
  p.follow();
  same(field(p), title);
  same(p.doc.activeElement, title);
  assert.equal(title.value, "Build a bed and");
  // What is before it and after it is new, in its order.
  assert.equal(button(p, "btn-toggle").textContent, "Completed");
  assert.equal(level(p), 1);
  assert.deepEqual(
    p.env.body.children.map((part) =>
      part.firstChild && part.firstChild.tagName === "LABEL"
        ? part.firstChild.textContent
        : part.className,
    ),
    [
      "Status",
      "Task",
      "Priority",
      "Recurrence",
      "detail-pomodoros",
      "Subtasks",
      "detail-save-indicator",
      "detail-delete",
    ],
  );
});

test("a field left is drawn as the others were", () => {
  // It showed what had been typed over, or an older value.
  const p = page();
  p.tap("bed");
  field(p).focus();
  change(p, "bed", { reminder: "Build two beds" });
  p.follow();
  assert.equal(field(p).value, "Build a bed");
  field(p).blur();
  assert.equal(field(p).value, "Build a bed");
  later(p);
  assert.equal(field(p).value, "Build two beds");
});

test("a choice that adds a part stays chosen, with the part under it", () => {
  const p = page();
  p.tap("bed");
  const select = p.env.body.querySelector("select");
  select.focus();
  select.value = "weekly";
  change(p, "bed", { repeat: "weekly" });
  p.follow();
  same(p.env.body.querySelector("select"), select);
  same(p.doc.activeElement, select);
  assert.notEqual(button(p, "detail-recurrence-end"), null);
});

test("the field for a subtask stays in use under the subtask it added", () => {
  const p = page();
  p.tap("bed");
  const adding = p.env.body.querySelector(".detail-add-subtask input");
  adding.focus();
  p.tasks(TASKS.concat([{ id: "nails", reminder: "Nails", parent_id: "bed" }]));
  p.follow();
  same(p.doc.activeElement, adding);
  assert.deepEqual(
    p.env.body
      .querySelectorAll(".detail-subtask-row")
      .map((sub) => sub.textContent),
    ["Soil", "Nails"],
  );
});

test("a subtask typed and not added is still there after a draw", () => {
  const p = page();
  p.tap("bed");
  p.env.body.querySelector(".detail-add-subtask input").value = "Nails";
  change(p, "bed", { complete: true });
  p.follow();
  assert.equal(
    p.env.body.querySelector(".detail-add-subtask input").value,
    "Nails",
  );
});

test("a field that the task no longer has stays until it is left", () => {
  const p = page();
  change(p, "bed", { repeat: "weekly" });
  p.tap("bed");
  const end = p.env.body.querySelector(".detail-recurrence-end input");
  end.focus();
  change(p, "bed", { complete: true });
  p.follow();
  same(p.doc.activeElement, end);
  assert.equal(button(p, "btn-toggle").textContent, "Completed");
  end.blur();
  later(p);
  same(button(p, "detail-recurrence-end"), null);
});

test("a field whose whole part is gone lets the focus go to the panel", () => {
  // Made a subtask elsewhere, the task takes no subtasks of its own.
  const p = page();
  p.tap("bed");
  p.env.body.querySelector(".detail-add-subtask input").focus();
  change(p, "bed", { parent_id: "seeds" });
  p.follow();
  same(button(p, "detail-add-subtask"), null);
  same(p.doc.activeElement, p.env.close);
});

test("a button that has the focus gives it to the one drawn in its place", () => {
  const p = page();
  p.tap("bed");
  const third = p.env.body.querySelectorAll(".detail-priority-btns button")[2];
  third.focus();
  change(p, "bed", { priority: 3 });
  p.follow();
  const now = p.doc.activeElement;
  assert.ok(now !== third, "it is another button");
  assert.equal(now.textContent, 3);
  assert.equal(now.isConnected, true);
});

test("one that has no other in its place gives it to the first of its part", () => {
  const p = page();
  const nails = { id: "nails", reminder: "Nails", parent_id: "bed" };
  p.tasks(TASKS.concat([nails]));
  p.tap("bed");
  p.env.body.querySelectorAll(".detail-subtask-row input")[1].focus();
  // Both subtasks deleted elsewhere: the field for a new one is left.
  p.tasks(TASKS.filter((task) => task.id !== "soil"));
  p.follow();
  same(
    p.doc.activeElement,
    p.env.body.querySelector(".detail-add-subtask input"),
  );
});

test("a panel drawn again takes no focus that is elsewhere", () => {
  const p = page();
  p.tap("bed");
  p.env.side.focus();
  change(p, "bed", { complete: true });
  p.follow();
  same(p.doc.activeElement, p.env.side);
});

test('"Saved" goes on being said after a draw, "Not sent" only while it is so', () => {
  const p = page();
  change(p, "bed", { unsent: true });
  p.tap("bed");
  assert.notEqual(button(p, "item-unsent"), null);
  button(p, "detail-save-indicator").textContent = "Not sent";
  change(p, "bed", {});
  p.follow();
  assert.equal(button(p, "detail-save-indicator").textContent, "");
  button(p, "detail-save-indicator").textContent = "Saved \u2713";
  change(p, "bed", { complete: true });
  p.follow();
  assert.equal(button(p, "detail-save-indicator").textContent, "Saved \u2713");
});

// --- The task is gone ---

test("a task deleted elsewhere closes its panel and is said to be", () => {
  const p = page();
  p.tap("bed");
  field(p).focus();
  field(p).value = "typed as it went";
  p.pending().bed = { priority: 1 };
  p.tasks([]);
  p.follow();
  assert.equal(isOpen(p), false);
  assert.deepEqual(p.env.toasts, ["That task was deleted"]);
  assert.equal(p.env.hash, "#/");
  // Nothing is left to be sent for it, and saveItemField takes no more.
  assert.deepEqual(p.pending(), {});
  assert.equal(p.gone(), "bed");
  // Until a task is opened again: it can come back by Undo.
  p.tasks(TASKS);
  p.tap("bed");
  assert.equal(p.gone(), null);
});

test("one deleted here closes it without a second word", () => {
  const p = page();
  p.tap("bed");
  p.deleting.bed = true;
  p.fromServer(false);
  p.tasks([]);
  p.follow();
  assert.equal(isOpen(p), false);
  assert.deepEqual(p.env.toasts, []);
});

test("only the server's own answer for the list says that a task is gone", () => {
  for (const older of [
    (p) => p.fromServer(false),
    (p) => p.readFor("garden"),
  ]) {
    const p = page();
    p.tap("bed");
    older(p);
    p.tasks([]);
    p.follow();
    assert.equal(isOpen(p), true);
    assert.deepEqual(p.env.toasts, []);
  }
});

test("the list of the task left for another closes it, and says nothing", () => {
  const p = page();
  p.tap("bed");
  p.chosen("garden");
  p.tasks([]);
  p.follow();
  assert.equal(isOpen(p), false);
  assert.deepEqual(p.env.toasts, []);
});

// --- It closes ---

test("closed: the room is given back at once, nothing marked, the address left", () => {
  const p = page();
  p.tap("bed");
  p.env.calls.length = 0;
  p.closePanel();
  assert.equal(isOpen(p), false);
  assert.equal(p.shown(), null);
  assert.deepEqual(marked(p), []);
  assert.deepEqual(p.env.calls, [
    "to #/",
    "calendar fitted, room taken: false",
  ]);
  assert.deepEqual(p.env.timers, []);
});

test("in a narrow window it closes with its animation, and opened meanwhile it stays open", () => {
  const p = page({ narrow: true });
  p.tap("bed");
  p.closePanel();
  assert.equal(p.env.sheet.classList.contains("closing"), true);
  p.tap("seeds");
  assert.equal(p.env.sheet.classList.contains("closing"), false);
  later(p);
  assert.equal(isOpen(p), true);
  assert.equal(p.env.hash, "#/item/seeds");
  p.closePanel();
  later(p);
  assert.equal(isOpen(p), false);
  assert.equal(p.env.hash, "#/");
});

test("a title being typed is saved as its panel closes", () => {
  const p = page();
  p.tap("bed");
  field(p).focus();
  field(p).value = "Build two beds";
  p.closePanel();
  assert.ok(p.env.calls.includes("saved bed: Build two beds"));
});

// --- The mark ---

test("a narrow window marks nothing: the sheet is over the view", () => {
  const p = page({ narrow: true });
  p.tap("bed");
  p.mark();
  assert.deepEqual(marked(p), []);
});

test("the bars of the open task are outlined over the picture of the hours", () => {
  const p = page();
  const scroll = p.env.put(p.env.calendar, "div", "cal-hour-grid-scroll");
  const canvas = p.env.put(scroll, "canvas");
  canvas.offsetLeft = 9;
  canvas.offsetTop = 2;
  canvas._hitRects = [
    { x: 10, y: 20, w: 30, h: 40, item_id: "bed" },
    { x: 50, y: 20, w: 30, h: 40, item_id: "seeds" },
    {
      x: 90,
      y: 20,
      w: 30,
      h: 40,
      day: "2030-06-15",
      item_ids: ["soil", "bed"],
    },
  ];
  const outlines = () =>
    scroll.querySelectorAll(".cal-open-task").map((el) => el.style);
  p.tap("bed");
  assert.deepEqual(outlines(), [
    { left: "19px", top: "22px", width: "30px", height: "40px" },
    { left: "99px", top: "22px", width: "30px", height: "40px" },
  ]);
  // Once each, however often it is drawn.
  p.outline();
  assert.equal(outlines().length, 2);
  p.tap("seeds");
  assert.equal(outlines().length, 1);
  p.closePanel();
  assert.equal(outlines().length, 0);
});

// --- The view keeps its place ---

test("the row stays at its height on screen as lines above it wrap anew", () => {
  const p = page();
  const bed = row(p, "bed");
  // Beside the panel the row above it takes another line.
  Object.defineProperty(bed, "rect", {
    get: () => ({ top: isOpen(p) ? 160 : 140, bottom: 200 }),
  });
  p.tap("bed");
  assert.equal(p.env.scrolled, 20);
  assert.deepEqual(p.doc.sight, [["bed", "nearest"]]);
  p.closePanel();
  assert.equal(p.env.scrolled, 0);
});

test("a task out of sight: what is in sight stays, and the task is brought there", () => {
  const p = page();
  row(p, "seeds").rect = { top: -60, bottom: 0 };
  row(p, "bed").rect = { top: 2000, bottom: 2060 };
  row(p, "report").rect = { top: 300, bottom: 360 };
  Object.defineProperty(row(p, "soil"), "rect", {
    get: () => ({ top: isOpen(p) ? 100 : 70, bottom: 130 }),
  });
  p.tap("bed");
  assert.equal(p.env.scrolled, 30);
  assert.deepEqual(p.doc.sight, [["bed", "nearest"]]);
});

test("a narrow window's view does not move for the sheet over it", () => {
  const p = page({ narrow: true });
  p.tap("bed");
  assert.equal(p.env.scrolled, 0);
  assert.deepEqual(p.doc.sight, []);
});

// --- Beside the results of a search ---

test("a result opens beside the results, which stay as they are", () => {
  const p = page();
  p.go("#/search");
  p.env.drawRows(p.env.results, TASKS);
  p.env.calls.length = 0;
  p.tap("report");
  assert.equal(p.shownView(), "search");
  assert.equal(p.env.search.classList.contains("active"), true);
  assert.equal(isOpen(p), true);
  assert.ok(!p.env.calls.includes("searched"));
  assert.ok(!p.env.calls.includes("searched again"));
  // Closed: the results again, brought up to date.
  p.closePanel();
  assert.equal(p.env.hash, "#/search");
  p.route();
  assert.ok(p.env.calls.includes("searched again"));
  assert.ok(!p.env.calls.includes("searched"));
});

test("a task come back to by its entry in the history is beside the results again", () => {
  const p = page();
  p.back("#/item/report", { over: "search" });
  assert.equal(p.shownView(), "search");
  assert.ok(p.env.calls.includes("searched"));
});

test("a task opened by its address, or from the list, lies beside the list", () => {
  const p = page();
  p.go("#/search");
  p.go("#/item/report");
  assert.equal(p.shownView(), "home");
  p.closePanel();
  assert.equal(p.env.hash, "#/");
  p.tap("bed");
  assert.equal(p.shownView(), "home");
});

test("in a narrow window a result opens over the tasks, as it did", () => {
  const p = page({ narrow: true });
  p.go("#/search");
  p.tap("report");
  assert.equal(p.env.state, null);
  assert.equal(p.shownView(), "home");
  // And so does one whose entry was made in a wide window.
  p.back("#/item/report", { over: "search" });
  assert.equal(p.shownView(), "home");
});

// --- Escape ---

const escape = (p) =>
  (p.doc.activeElement || p.doc.body).send("keydown", { key: "Escape" });

test("Escape closes one thing for each press, the topmost first", () => {
  const p = page();
  p.tap("bed");
  p.trap(p.env.addSheet);
  p.env.addSheet.classList.remove("hidden");
  p.explained();
  p.menu();
  p.env.calls.length = 0;
  assert.equal(escape(p).prevented, true);
  assert.deepEqual(p.env.calls, ["menu closed"]);
  escape(p);
  assert.deepEqual(p.env.calls, ["menu closed", "explanation closed"]);
  escape(p);
  assert.equal(p.env.addSheet.classList.contains("closing"), true);
  assert.equal(isOpen(p), true);
  // At once after it: the sheet that is going does not take the press.
  escape(p);
  assert.equal(isOpen(p), false);
  later(p);
  assert.equal(p.env.addSheet.classList.contains("hidden"), true);
  // Nothing is left to close, and the key is the browser's.
  assert.equal(escape(p).prevented, false);
});

// --- Where the focus goes ---

test("the panel closed: the focus is on the task's row, with a ring after a key only", () => {
  for (const key of [true, false]) {
    const p = page();
    p.env.side.focus();
    p.tap("bed");
    p.key(key);
    p.closePanel();
    same(p.doc.activeElement, row(p, "bed"));
    assert.equal(row(p, "bed").tabIndex, -1);
    assert.deepEqual(p.doc.focused, { preventScroll: true, focusVisible: key });
  }
});

test("beside the calendar it is on the task there, not on its row in the hidden list", () => {
  const p = page();
  const inMonth = p.env.put(p.env.calendar, "div", "cal-month-item");
  inMonth.dataset.id = "bed";
  p.env.rows.classList.add("hidden");
  p.env.side.focus();
  p.tap("bed");
  p.closePanel();
  same(p.doc.activeElement, inMonth);
});

test("the task's row gone: the focus is where it was before, or in the view", () => {
  for (const [kept, expected] of [
    [true, (p) => p.env.side],
    [false, (p) => p.env.home],
  ]) {
    const p = page();
    p.env.side.focus();
    p.tap("bed");
    if (!kept) p.env.side.remove();
    p.env.drawRows(p.env.rows, []);
    p.closePanel();
    same(p.doc.activeElement, expected(p));
  }
});

test("what had the focus is in a view no longer shown: the view on screen has it", () => {
  const p = page();
  row(p, "seeds").tabIndex = -1;
  row(p, "seeds").focus();
  p.env.addSheet.classList.remove("hidden");
  p.trap(p.env.addSheet);
  p.env.home.classList.remove("active");
  p.env.search.classList.add("active");
  p.closeSheet(p.env.addSheet);
  same(p.doc.activeElement, p.env.search);
});

test("a focus that has gone elsewhere stays there", () => {
  const p = page();
  p.tap("bed");
  p.env.side.focus();
  p.closePanel();
  same(p.doc.activeElement, p.env.side);
});

test("another sheet gives the focus back to what had it", () => {
  const p = page();
  p.env.side.focus();
  p.env.addSheet.classList.remove("hidden");
  p.trap(p.env.addSheet);
  same(p.doc.activeElement, p.env.addInput);
  p.closeSheet(p.env.addSheet);
  same(p.doc.activeElement, p.env.side);
});

test("Tab goes round in a sheet by what is in it at the press, and once", () => {
  const p = page({ narrow: true });
  p.tap("bed");
  const tab = (el, back) => {
    el.focus();
    return el.send("keydown", { key: "Tab", shiftKey: !!back }).prevented;
  };
  // Drawn again: what the sheet was opened with is gone.
  change(p, "bed", { complete: true });
  p.follow();
  const last = button(p, "detail-delete");
  assert.equal(tab(last), true);
  same(p.doc.activeElement, p.env.close);
  assert.equal(tab(p.env.close, true), true);
  same(p.doc.activeElement, last);
  assert.equal(tab(field(p)), false);
  // Held once, however often: one listener for each redraw was left.
  p.trap(p.env.sheet);
  p.trap(p.env.sheet);
  assert.equal(p.env.sheet.listeners.keydown.length, 1);
  p.letGo(p.env.sheet);
  assert.equal(p.env.sheet.listeners.keydown.length, 0);
});

test("a view drawn again gives the focus to the same control of the same task", () => {
  const p = page();
  const box = (id) => row(p, id).querySelector(".item-checkbox");
  box("bed").focus();
  let had = p.focused();
  p.env.drawRows(p.env.rows, TASKS);
  p.focusAgain(had);
  same(p.doc.activeElement, box("bed"));
  // The row itself.
  row(p, "seeds").tabIndex = -1;
  row(p, "seeds").focus();
  had = p.focused();
  p.env.drawRows(p.env.rows, TASKS);
  p.focusAgain(had);
  same(p.doc.activeElement, row(p, "seeds"));
  // The task gone: the view.
  had = p.focused();
  p.env.drawRows(p.env.rows, []);
  p.focusAgain(had);
  same(p.doc.activeElement, p.env.home);
});

test("the list drawn again: the panel follows its task, and the focus stays on its row", () => {
  const p = page();
  p.tap("bed");
  row(p, "seeds").tabIndex = -1;
  row(p, "seeds").focus();
  p.drawn(
    TASKS.map((task) =>
      task.id === "bed" ? Object.assign({}, task, { priority: 1 }) : task,
    ),
  );
  assert.equal(level(p), 1);
  same(p.doc.activeElement, row(p, "seeds"));
});

test("a draw moves no focus that is not on a task", () => {
  const p = page();
  assert.equal(p.focused(), null);
  p.env.side.focus();
  assert.equal(p.focused(), null);
  p.focusAgain(null);
  p.focusAgain({ id: "bed", control: "" });
  same(p.doc.activeElement, p.env.side);
});

// --- A window made wider or narrower ---

test("the sheet is a dialog in a narrow window, and a part of the page in a wide one", () => {
  const p = page();
  const says = () => [
    p.env.sheet.getAttribute("role"),
    p.env.sheet.getAttribute("aria-modal"),
    (p.env.sheet.listeners.keydown || []).length,
  ];
  p.tap("bed");
  p.arrange();
  assert.deepEqual(says(), ["region", null, 0]);
  // Made narrow with the focus on the page behind it.
  p.env.side.focus();
  p.env.wide = false;
  p.arrange();
  assert.deepEqual(says(), ["dialog", "true", 1]);
  same(p.doc.activeElement, p.env.close);
  // Made wide again it is no dialog; a field in use goes on being used.
  p.env.wide = true;
  p.arrange();
  assert.deepEqual(says(), ["region", null, 0]);
  field(p).focus();
  p.env.wide = false;
  p.arrange();
  same(p.doc.activeElement, field(p));
});

test("made narrow with no task open, nothing takes the focus", () => {
  const p = page({ narrow: true });
  p.env.side.focus();
  p.arrange();
  same(p.doc.activeElement, p.env.side);
  assert.equal(p.env.sheet.getAttribute("aria-modal"), "true");
  // Nor does the hidden sheet hold the Tab key.
  assert.equal((p.env.sheet.listeners.keydown || []).length, 0);
});
