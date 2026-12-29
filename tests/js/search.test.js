// The search of the web page (#143): what it asks the server, what it
// finds by itself in the lists stored on the device, and what it says
// of where its results are from (searchAddress, searchMatches,
// storedList, searchStored, doSearch, showSearch, searchAgain,
// storedTags and forgetSearchAnswers in
// src/pytodo_qt/web/static/app.js).
// Run by tests/test_web_pwa.py with `node --test`.
//
// The rules of what a search finds are the server's. The cases in
// tests/data/search_cases.json are run here against the page and in
// tests/test_search_cases.py against the server.
//
// The functions are taken out of the page's script as text and run
// against stand-ins for the server, the stored lists and the page.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const QueueRules = require("../../src/pytodo_qt/web/static/offline-queue.js");
const { makePage } = require("./stand_in_page.js");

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

const TABLE = JSON.parse(
  fs.readFileSync(
    path.join(__dirname, "..", "data", "search_cases.json"),
    "utf8",
  ),
);

function functionText(name) {
  let start = source.indexOf("  function " + name + "(");
  if (start === -1) start = source.indexOf("  async function " + name + "(");
  assert.notEqual(start, -1, name + " is in app.js");
  const end = source.indexOf("\n  }\n", start);
  assert.notEqual(end, -1, "the end of " + name + " is found");
  return source.slice(start, end + 5);
}

const settled = async () => {
  for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
};

function element() {
  return {
    classes: new Set(),
    children: [],
    textContent: "",
    draws: 0,
    set innerHTML(text) {
      this.children = [];
      this.draws += 1;
    },
    appendChild(child) {
      this.children.push(child);
    },
    get classList() {
      const classes = this.classes;
      return {
        add: (...names) => names.forEach((name) => classes.add(name)),
        remove: (...names) => names.forEach((name) => classes.delete(name)),
        contains: (name) => classes.has(name),
        toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
      };
    },
  };
}

// ---------------------------------------------------------------------
// What a search finds: the cases the server is held to as well
// ---------------------------------------------------------------------

const rules = new Function(
  [
    functionText("_dayKey"),
    functionText("dueIsPast"),
    functionText("searchMatches"),
    functionText("searchAddress"),
    "return { matches: searchMatches, address: searchAddress, past: dueIsPast };",
  ].join("\n"),
)();

for (const example of TABLE.cases) {
  test("the page finds: " + example.name, () => {
    const now = new Date(example.now || TABLE.now);
    const found = TABLE.items
      .filter((item) => rules.matches(item, example.wanted, now))
      .map((item) => item.id);
    assert.deepEqual(found, example.expected);
  });
}

test("the page asks the server for each case by the address of the table", () => {
  for (const example of TABLE.cases) {
    // What the browser makes of the address is what the table has.
    const asked = new URL(
      "https://server.test/api" + rules.address("aa", example.wanted),
    );
    const meant = new URL(
      "https://server.test/api/lists/aa" +
        (example.address ? "?" + example.address : ""),
    );
    assert.equal(asked.pathname, "/api/lists/aa", example.name);
    assert.deepEqual(
      [...asked.searchParams],
      [...meant.searchParams],
      example.name,
    );
  }
});

test("a task's time is past by the device's clock, to the millisecond", () => {
  const item = { due_date: "2026-03-10", due_time: "14:30:00" };
  assert.equal(rules.past(item, new Date(2026, 2, 10, 14, 30, 0, 0)), false);
  assert.equal(rules.past(item, new Date(2026, 2, 10, 14, 30, 0, 1)), true);
  assert.equal(rules.past(item, new Date(2026, 2, 10, 9, 5, 0)), false);
  // A time the server wrote with a fraction of a second.
  const fine = { due_date: "2026-03-10", due_time: "14:30:00.250000" };
  assert.equal(rules.past(fine, new Date(2026, 2, 10, 14, 30, 0, 250)), false);
  assert.equal(rules.past(fine, new Date(2026, 2, 10, 14, 30, 0, 251)), true);
  // A time with seconds, and one the server wrote without them.
  const seconds = { due_date: "2026-03-10", due_time: "14:30:45" };
  assert.equal(rules.past(seconds, new Date(2026, 2, 10, 14, 30, 30)), false);
  assert.equal(rules.past(seconds, new Date(2026, 2, 10, 14, 30, 46)), true);
  const short = { due_date: "2026-03-10", due_time: "14:30" };
  assert.equal(rules.past(short, new Date(2026, 2, 10, 14, 30, 0)), false);
  assert.equal(rules.past(short, new Date(2026, 2, 10, 14, 30, 1)), true);
});

// The rows of the list and of the search, and the cards of the board,
// should agree with what the Overdue search finds (#172).
function duePage(now) {
  const document = makePage();
  class Clock extends Date {
    constructor(...args) {
      super(...(args.length ? args : [now]));
    }
  }
  return new Function(
    "document",
    "Date",
    [
      "function markIfOpen() {}",
      "function attachLongPress() {}",
      "function attachRightClick() {}",
      "function attachSwipe() {}",
      "function attachCardDrag() {}",
      functionText("standsForTask"),
      functionText("_dayKey"),
      functionText("dueIsPast"),
      functionText("formatDueDate"),
      functionText("setDueDate"),
      functionText("addDueDate"),
      functionText("refreshDueDates"),
      functionText("createItemCard"),
      functionText("createBoardCard"),
      "return { document, row: createItemCard, card: createBoardCard, refresh: refreshDueDates };",
    ].join("\n"),
  )(document, Clock);
}

for (const example of TABLE.cases) {
  if (example.wanted.due !== "overdue" || example.wanted.status !== "all")
    continue;
  test("the rows and cards mark what the search finds: " + example.name, () => {
    const p = duePage(new Date(example.now || TABLE.now));
    for (const item of TABLE.items) {
      const overdue = example.expected.includes(item.id);
      const row = p.row(item);
      assert.equal(row.classList.contains("overdue"), overdue, item.id);
      for (const el of [row, p.card(item)]) {
        const label = el.querySelector(".item-due");
        assert.equal(!!label, !!item.due_date, item.id);
        if (label) {
          assert.equal(label.classList.contains("overdue"), overdue, item.id);
          assert.equal(
            label.textContent.startsWith("Overdue"),
            overdue,
            item.id,
          );
        }
      }
    }
  });
}

test("the due marks change in place as the time and then the day pass", () => {
  const now = new Date("2026-03-10T14:30:00.250");
  const p = duePage(now);
  const item = {
    due_date: "2026-03-10",
    due_time: "14:30:00.250000",
    due_time_end: "16:00:00",
  };
  const row = p.row(item);
  const card = p.card(item);
  p.document.body.appendChild(row);
  p.document.body.appendChild(card);
  const labels = p.document.querySelectorAll(".item-due");
  assert.equal(labels.length, 2);
  const checkbox = row.querySelector("input");
  checkbox.focus();
  for (const label of labels) {
    assert.equal(label.textContent, "Today 14:30-16:00");
  }
  now.setMilliseconds(251);
  p.refresh();
  assert.ok(row.classList.contains("overdue"));
  assert.ok(p.document.activeElement === checkbox);
  for (const label of labels) {
    assert.ok(label.isConnected);
    assert.ok(label.classList.contains("overdue"));
    assert.equal(label.textContent, "Overdue 14:30-16:00");
  }
  now.setDate(11);
  p.refresh();
  for (const label of labels) {
    assert.equal(label.textContent, "Overdue (1d) 14:30-16:00");
  }
});

// The two local midnights are 23 hours apart in March and 25 in November.
for (const [today, due, expected] of [
  ["2026-03-08", "2026-03-09", "Tomorrow"],
  ["2026-11-02", "2026-11-01", "Overdue (1d)"],
]) {
  test("due marks count local days in New York on " + today, () => {
    const previous = process.env.TZ;
    try {
      process.env.TZ = "America/New_York";
      const p = duePage(new Date(today + "T12:00:00"));
      const item = { due_date: due };
      for (const el of [p.row(item), p.card(item)]) {
        assert.equal(el.querySelector(".item-due").textContent, expected);
      }
    } finally {
      if (previous === undefined) delete process.env.TZ;
      else process.env.TZ = previous;
    }
  });
}

test("a block only goes overdue today if the task has a time", () => {
  const p = duePage(new Date(TABLE.now));
  const item = { due_date: "2026-03-10", due_time_block: "early_morning" };
  const label = (task) => p.row(task).querySelector(".item-due").textContent;
  assert.equal(label(item), "Today (Early morning)");
  assert.equal(
    label({ ...item, due_time: "08:00" }),
    "Overdue (Early morning)",
  );
});

test("a copy of the card being dragged has no task to update", () => {
  const p = duePage(new Date(TABLE.now));
  const copy = p.card(TABLE.items[0]);
  delete copy.taskItem;
  p.document.body.appendChild(copy);
  p.refresh();
});

// ---------------------------------------------------------------------
// The search on the page
// ---------------------------------------------------------------------

const LISTS = [
  { id: "aa", name: "Home" },
  { id: "bb", name: "Garden" },
  { id: "cc", name: "Work" },
];

const task = (id, reminder, more) =>
  Object.assign(
    {
      id: id,
      reminder: reminder,
      priority: 2,
      complete: false,
      due_date: null,
      due_time: null,
      tags: [],
      board_column: "To Do",
    },
    more,
  );

// What the server has, and what the device has stored of it.
const TASKS = () => ({
  aa: [task("a1", "Call the bank"), task("a2", "Water the plants")],
  bb: [task("b1", "Order seeds", { tags: ["garden"] })],
  cc: [task("c1", "File the claim", { priority: 1 })],
});

const SAVED =
  "The server has not answered. Searched what is saved on this device.";

// options:
//   server   what the server has, {list id: [tasks]}
//   stored   what the device has stored, {list id: [tasks]}
//   away     true where the page knows the server to be away
//   fails    the lists whose read fails, or true for every list
//   slow     true: every read waits in env.reads until it is answered
//   queue    the changes that wait to be sent
//   view     the view on screen
function page(options) {
  const env = Object.assign(
    {
      server: TASKS(),
      stored: TASKS(),
      queue: [],
      view: "search",
      ready: true,
      asked: [],
      reads: [],
      timers: [],
      storedReads: [],
      now: new Date(2026, 2, 10, 14, 30, 0),
    },
    options,
  );
  env.element = element;
  env.results = element();
  env.nothing = element();
  env.nothing.classes.add("hidden");
  env.note = element();
  env.note.classes.add("hidden");
  env.input = { value: "" };
  env.matches = rules.matches;
  env.failing = (id) => env.fails === true || (env.fails || []).includes(id);
  env.api = (address, opts) => {
    env.asked.push({ address: address, cache: opts && opts.cache });
    const [, id] = /^\/lists\/(\w+)/.exec(address);
    const wanted = Object.assign({}, env.wantedNow);
    const answer = () => {
      if (env.failing(id)) throw new TypeError("Failed to fetch");
      return {
        board_columns: ["To Do", "Done"],
        items: (env.server[id] || []).filter((item) =>
          env.matches(item, wanted, env.now),
        ),
      };
    };
    if (!env.slow) return Promise.resolve().then(answer);
    return new Promise((resolve, reject) => {
      env.reads.push({
        id: id,
        answer: () => {
          try {
            resolve(answer());
          } catch (e) {
            reject(e);
          }
        },
      });
    });
  };
  return new Function(
    "env",
    "QueueRules",
    [
      "var cachedLists = env.lists || " + JSON.stringify(LISTS) + ";",
      "var serverConnected = !env.away, appReady = env.ready;",
      "var searchInput = env.input, searchResults = env.results;",
      "var searchEmpty = env.nothing, searchNote = env.note;",
      "var searchFilters = { priority: null, status: 'all', due: null, tags: null };",
      "var foundTasks = {}, searchesBegun = 0, allTags = [];",
      "var pressHeld = false, searchDrawWaiting = null;",
      // The end of a press is the page's own; the list's redraw that
      // may wait for it as well is counted.
      "var pressEndTimer = null, redrawWaiting = false;",
      "function showQueuedChanges() { env.listDraws = (env.listDraws || 0) + 1; }",
      functionText("endPress"),
      "var searchDrawn = { search: 0, from: '', ids: {} };",
      /\n  var SEARCH_STORED_AFTER = \d+;\n/.exec(source)[0],
      "var DATA_CACHE = 'pytodo-data';",
      "var caches = env.caches;",
      "var navigator = { serviceWorker: env.worker ? { controller: {} } : undefined };",
      "var fingerprint = JSON.stringify;",
      "var Date = function () { return env.now; };",
      "var setTimeout = function (run, wait) { env.timers.push({ run: run, wait: wait }); return env.timers.length; };",
      "var clearTimeout = function (timer) { if (timer) env.timers[timer - 1].cleared = true; };",
      "var document = { createElement: env.element };",
      "function shownView() { return env.view; }",
      // The focus on a result (task_panel.test.js): read before the
      // results are taken away, given back once they are drawn.
      "function focusedTask() { env.focus = ['read with ' + env.results.children.length]; return 'the focus'; }",
      "function focusTaskAgain(focused) { env.focus.push(focused + ' given back with ' + env.results.children.length); }",
      // The one stop of Tab among them (keyboard.test.js).
      "function markTabStop(place) { env.tabStopAmong = place.children.length; }",
      "function waitingChanges() { return env.queue; }",
      "function api(address, opts) { env.wantedNow = searchWanted(); return env.api(address, opts); }",
      "async function apiAnswer(address) { env.asked.push({ address: address, whole: true }); if (!env.workerHas) throw new TypeError('Failed to fetch'); var id = /lists\\/(\\w+)/.exec(address)[1]; if (!env.workerHas[id]) throw new TypeError('Failed to fetch'); return { data: { items: env.workerHas[id], board_columns: ['Ideas', 'Grown'] }, savedAt: 5 }; }",
      "async function getCachedListRecord(id) { env.storedReads.push(id); return env.stored[id] ? { items: env.stored[id], board_columns: ['To Do', 'Done'] } : null; }",
      "function createItemCard(item) { var card = env.element(); card.id = item.id; card.text = item.reminder; return card; }",
      "function createQueuedAddRow(row) { var card = env.element(); card.id = row.id; card.text = row.reminder; card.unsent = true; return card; }",
      "function renderSearchTagChips() { env.chips = allTags.slice(); }",
      functionText("_dayKey"),
      functionText("dueIsPast"),
      functionText("searchMatches"),
      functionText("searchWanted"),
      functionText("searchAddress"),
      functionText("storedList"),
      functionText("searchStored"),
      functionText("showSearch"),
      functionText("doSearch"),
      functionText("searchAgain"),
      functionText("refreshSearch"),
      functionText("fetchTags"),
      functionText("storedTags"),
      functionText("forgetSearchAnswers"),
      "return {",
      "  env: env,",
      "  search: function (text, filters) { env.input.value = text; Object.assign(searchFilters, filters); return doSearch(); },",
      "  again: searchAgain,",
      "  open: refreshSearch,",
      "  storedList: storedList,",
      "  forget: forgetSearchAnswers,",
      "  press: function (held) { if (held) pressHeld = true; else endPress(); },",
      "  listWaits: function () { redrawWaiting = true; },",
      "  waits: function () { return searchDrawWaiting !== null; },",
      "  foundTasks: function () { return foundTasks; },",
      "  tags: function () { return allTags; },",
      "};",
    ].join("\n"),
  )(env, QueueRules);
}

// What is on screen: the lists with their tasks, the note, and whether
// "No results found" is shown.
const groups = (made) =>
  made.env.results.children.map((group) => [
    group.children[0].textContent,
    ...group.children.slice(1).map((card) => card.id),
  ]);
const note = (made) =>
  made.env.note.classes.has("hidden") ? null : made.env.note.textContent;
const none = (made) => !made.env.nothing.classes.has("hidden");
const entering = (made) =>
  made.env.results.children.flatMap((group) =>
    group.children
      .slice(1)
      .filter((card) => card.classes.has("item-enter"))
      .map((card) => card.id),
  );
const timer = (made) => {
  const waiting = made.env.timers.filter((t) => !t.cleared && !t.ran);
  waiting.forEach((t) => {
    t.ran = true;
    t.run();
  });
  return waiting.length;
};
const answerAll = (made, ids) => {
  const reads = made.env.reads.filter(
    (read) => !read.done && (!ids || ids.includes(read.id)),
  );
  reads.forEach((read) => {
    read.done = true;
    read.answer();
  });
};

// --- The server answers ---

test("the server answers: its tasks, list by list, and nothing said of it", async () => {
  const made = page();
  await made.search("the");
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Work", "c1"],
  ]);
  assert.equal(note(made), null);
  assert.equal(none(made), false);
  // Drawn once, and no stored copy looked at.
  assert.equal(made.env.results.draws, 1);
  assert.deepEqual(made.env.storedReads, []);
});

test("every list is asked at once, for no stored answer", async () => {
  const made = page({ slow: true });
  made.search("seeds", { priority: "2" });
  await settled();
  assert.deepEqual(made.env.asked, [
    { address: "/lists/aa?q=seeds&priority=2", cache: "no-store" },
    { address: "/lists/bb?q=seeds&priority=2", cache: "no-store" },
    { address: "/lists/cc?q=seeds&priority=2", cache: "no-store" },
  ]);
});

test("the spaces typed around the text are not asked for", async () => {
  const made = page();
  await made.search("  seeds ");
  assert.equal(made.env.asked[0].address, "/lists/aa?q=seeds");
  assert.deepEqual(groups(made), [["Garden", "b1"]]);
});

test("the server answers with nothing: No results found", async () => {
  const made = page();
  await made.search("zebra");
  assert.deepEqual(groups(made), []);
  assert.equal(none(made), true);
  assert.equal(note(made), null);
});

test("a task found is known with its list and that list's columns", async () => {
  const made = page();
  await made.search("seeds");
  const found = made.foundTasks();
  assert.deepEqual(Object.keys(found), ["b1"]);
  assert.equal(found.b1.item.id, "b1");
  assert.equal(found.b1.listId, "bb");
  assert.equal(found.b1.listName, "Garden");
  assert.deepEqual(found.b1.columns, ["To Do", "Done"]);
});

test("the tasks of a first draw all come in", async () => {
  const made = page();
  await made.search("the");
  assert.deepEqual(entering(made), ["a1", "a2", "c1"]);
});

test("the timer of a search the server answered is not left running", async () => {
  const made = page();
  await made.search("the");
  assert.equal(made.env.timers.length, 1);
  assert.equal(made.env.timers[0].wait, 1000);
  assert.equal(made.env.timers[0].cleared, true);
});

// --- Without the server ---

test("the server known to be away: the stored lists are searched, and none is asked", async () => {
  const made = page({ away: true });
  await made.search("the");
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Work", "c1"],
  ]);
  assert.equal(note(made), SAVED);
  assert.deepEqual(made.env.asked, []);
  // At once: nothing is waited for.
  assert.equal(made.env.timers.length, 0);
});

test("every read fails: the stored lists are searched at once", async () => {
  // The server stopped, and the page has not come to know yet.
  const made = page({ fails: true });
  await made.search("seeds");
  assert.deepEqual(groups(made), [["Garden", "b1"]]);
  assert.equal(note(made), SAVED);
  assert.equal(none(made), false);
  // Without the second of waiting.
  assert.equal(made.env.timers[0].ran, undefined);
});

test("the filters hold for a stored list as for the server", async () => {
  const made = page({ away: true });
  await made.search("", { priority: "1" });
  assert.deepEqual(groups(made), [["Work", "c1"]]);
  await made.search("", { priority: null, tags: "garden" });
  assert.deepEqual(groups(made), [["Garden", "b1"]]);
});

test("nothing found in the stored lists: No results found, and where it looked", async () => {
  const made = page({ away: true });
  await made.search("zebra");
  assert.deepEqual(groups(made), []);
  assert.equal(none(made), true);
  assert.equal(note(made), SAVED);
});

test("a stored list's columns go with its tasks", async () => {
  const made = page({ away: true, stored: {}, worker: true });
  made.env.workerHas = { bb: TASKS().bb };
  await made.search("seeds");
  assert.equal(made.foundTasks().b1.listId, "bb");
  assert.deepEqual(made.foundTasks().b1.columns, ["Ideas", "Grown"]);
});

// --- A list that is neither answered nor stored ---

test("a list that is not stored is named as not searched", async () => {
  const stored = TASKS();
  delete stored.bb;
  const made = page({ away: true, stored: stored });
  await made.search("the");
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Work", "c1"],
  ]);
  assert.equal(
    note(made),
    "The server has not answered for Home, Work. Searched what is saved of" +
      " it on this device. Not searched: Garden. The server has not answered," +
      " and nothing of it is saved on this device.",
  );
});

test("nothing found is not said while a list was not searched", async () => {
  const stored = TASKS();
  delete stored.bb;
  const made = page({ away: true, stored: stored });
  await made.search("seeds");
  assert.deepEqual(groups(made), []);
  assert.equal(none(made), false);
  assert.ok(note(made).includes("Not searched: Garden."));
});

test("nothing stored at all: every list is named", async () => {
  const made = page({ fails: true, stored: {} });
  await made.search("the");
  assert.deepEqual(groups(made), []);
  assert.equal(none(made), false);
  assert.equal(
    note(made),
    "Not searched: Home, Garden, Work. The server has not answered, and" +
      " nothing of it is saved on this device.",
  );
});

test("one list's read fails: the server's tasks for the others, the stored ones for it", async () => {
  const made = page({ fails: ["bb"] });
  made.env.server.aa = [task("a9", "Call the dentist")];
  await made.search("");
  assert.deepEqual(groups(made), [
    ["Home", "a9"],
    ["Garden", "b1"],
    ["Work", "c1"],
  ]);
  assert.equal(
    note(made),
    "The server has not answered for Garden. Searched what is saved of it" +
      " on this device.",
  );
  // Only the list without an answer was looked for in the store.
  assert.deepEqual(made.env.storedReads, ["bb"]);
});

test("no lists at all: No results found", async () => {
  for (const away of [false, true]) {
    const made = page({ lists: [], away: away });
    await made.search("the");
    assert.equal(none(made), true);
    assert.equal(note(made), null);
  }
});

// --- A server that is slow to answer ---

test("a slow server: nothing is shown for a second, then the stored lists", async () => {
  const made = page({ slow: true });
  const run = made.search("the");
  await settled();
  assert.equal(made.env.results.draws, 0);
  assert.equal(none(made), false);
  assert.equal(timer(made), 1);
  await settled();
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Work", "c1"],
  ]);
  assert.equal(note(made), SAVED);
  answerAll(made);
  await run;
});

test("its answers take the stored lists' place, and the note goes", async () => {
  const made = page({ slow: true });
  made.env.server.aa = [task("a9", "Call the dentist")];
  const run = made.search("the");
  await settled();
  timer(made);
  await settled();
  assert.deepEqual(groups(made)[0], ["Home", "a1", "a2"]);
  answerAll(made);
  await run;
  assert.deepEqual(groups(made), [
    ["Home", "a9"],
    ["Work", "c1"],
  ]);
  assert.equal(note(made), null);
  // Only the task that was not there comes in.
  assert.deepEqual(entering(made), ["a9"]);
});

test("answers that are the same as what was stored draw no task again", async () => {
  const made = page({ slow: true });
  const run = made.search("the");
  await settled();
  timer(made);
  await settled();
  const cards = made.env.results.children.slice();
  answerAll(made);
  await run;
  assert.equal(note(made), null);
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Work", "c1"],
  ]);
  // The note changed, so the results were drawn; no task comes in.
  assert.deepEqual(entering(made), []);
  assert.notEqual(made.env.results.children[0], cards[0]);
});

test("answers that come one by one: each list's own takes its place", async () => {
  const made = page({ slow: true });
  const run = made.search("");
  await settled();
  timer(made);
  await settled();
  answerAll(made, ["bb"]);
  await settled();
  assert.equal(
    note(made),
    "The server has not answered for Home, Work. Searched what is saved of" +
      " it on this device.",
  );
  answerAll(made);
  await run;
  assert.equal(note(made), null);
});

test("answered before the second is over: the stored lists are never shown", async () => {
  const made = page({ slow: true });
  made.env.server.aa = [task("a9", "Call the dentist")];
  const run = made.search("the");
  await settled();
  answerAll(made);
  await run;
  assert.equal(made.env.results.draws, 1);
  assert.deepEqual(groups(made)[0], ["Home", "a9"]);
  assert.deepEqual(made.env.storedReads, []);
});

test("some answer in time and some do not: nothing is drawn before the second is over", async () => {
  const made = page({ slow: true });
  const run = made.search("");
  await settled();
  answerAll(made, ["aa"]);
  await settled();
  assert.equal(made.env.results.draws, 0);
  timer(made);
  await settled();
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Garden", "b1"],
    ["Work", "c1"],
  ]);
  assert.equal(
    note(made),
    "The server has not answered for Garden, Work. Searched what is saved" +
      " of it on this device.",
  );
  answerAll(made);
  await run;
});

test("a slow list that is not stored: neither nothing found nor not searched until it ends", async () => {
  const made = page({ slow: true, stored: {}, fails: ["bb"] });
  const run = made.search("zebra");
  await settled();
  timer(made);
  await settled();
  assert.equal(none(made), false);
  assert.equal(note(made), null);
  answerAll(made);
  await run;
  assert.equal(none(made), false);
  assert.equal(
    note(made),
    "Not searched: Garden. The server has not answered, and nothing of it" +
      " is saved on this device.",
  );
});

// --- One search after another ---

test("a search begun later drops the one before it, its timer and its answers", async () => {
  const made = page({ slow: true });
  const first = made.search("bank");
  await settled();
  made.env.slow = false;
  await made.search("seeds");
  assert.deepEqual(groups(made), [["Garden", "b1"]]);
  const draws = made.env.results.draws;
  // The first search's second is over, and then its answers come.
  made.env.timers[0].run();
  await settled();
  answerAll(made);
  await first;
  assert.equal(made.env.results.draws, draws);
  assert.deepEqual(groups(made), [["Garden", "b1"]]);
  // Nor does it read the stored lists for results nobody is shown.
  assert.deepEqual(made.env.storedReads, []);
});

test("a new search draws every task anew, the same ones as well", async () => {
  const made = page();
  await made.search("the");
  await made.search("the ");
  assert.equal(made.env.results.draws, 2);
  assert.deepEqual(entering(made), ["a1", "a2", "c1"]);
});

// --- A press on a task ---

test("answers that come during a press wait for its end", async () => {
  const made = page({ slow: true });
  made.env.server.aa = [task("a9", "Call the dentist")];
  const run = made.search("the");
  await settled();
  timer(made);
  await settled();
  made.press(true);
  answerAll(made);
  await run;
  // The stored tasks stay under the finger.
  assert.deepEqual(groups(made)[0], ["Home", "a1", "a2"]);
  assert.equal(made.waits(), true);
  made.press(false);
  assert.deepEqual(groups(made)[0], ["Home", "a9"]);
  assert.equal(note(made), null);
});

test("the first draw of a search is not held by a press", async () => {
  const made = page();
  made.press(true);
  await made.search("the");
  assert.equal(made.env.results.draws, 1);
  assert.equal(made.waits(), false);
});

test("a draw that waited for a search since replaced is dropped", async () => {
  const made = page({ slow: true });
  const first = made.search("the");
  await settled();
  timer(made);
  await settled();
  made.press(true);
  answerAll(made);
  await first;
  assert.equal(made.waits(), true);
  // The next search begins with the finger still down: its first draw
  // is not held, and the one that waited is of a search no longer on
  // screen.
  made.env.slow = false;
  await made.search("seeds");
  assert.deepEqual(groups(made), [["Garden", "b1"]]);
  made.press(false);
  assert.deepEqual(groups(made), [["Garden", "b1"]]);
  assert.equal(note(made), null);
});

// --- Changes that wait to be sent ---

const change = (method, address, body) => ({
  path: address,
  opts: { method: method, body: JSON.stringify(body || {}) },
  timestamp: 7,
  waiting: true,
});

test("a change that waits to be sent is in what a stored list has", async () => {
  const made = page({
    away: true,
    queue: [change("PUT", "/items/a2", { reminder: "Water the ferns" })],
  });
  await made.search("ferns");
  assert.deepEqual(groups(made), [["Home", "a2"]]);
  await made.search("plants");
  assert.deepEqual(groups(made), []);
});

test("a task deleted without the server is not found", async () => {
  const made = page({ away: true, queue: [change("DELETE", "/items/b1")] });
  await made.search("seeds");
  assert.deepEqual(groups(made), []);
  assert.equal(none(made), true);
});

test("a task ticked without the server is found as completed", async () => {
  const made = page({
    away: true,
    queue: [change("PATCH", "/items/c1/toggle")],
  });
  await made.search("", { status: "completed" });
  assert.deepEqual(groups(made), [["Work", "c1"]]);
  await made.search("", { status: "active" });
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Garden", "b1"],
  ]);
});

test("a task added without the server is found by its text, in its list, first", async () => {
  const made = page({
    away: true,
    queue: [change("POST", "/lists/bb/items", { reminder: "Buy seed trays" })],
  });
  await made.search("seed");
  assert.deepEqual(groups(made), [["Garden", "unsent-7", "b1"]]);
  const row = made.env.results.children[0].children[1];
  assert.equal(row.unsent, true);
  // It is no task of the server's yet: it has no place to open at.
  assert.deepEqual(Object.keys(made.foundTasks()), ["b1"]);
  // By its text, as any task: not by another.
  await made.search("bank");
  assert.deepEqual(groups(made), [["Home", "a1"]]);
});

test("a task added without the server is found by no filter of what the server has yet to read", async () => {
  const queue = [
    change("POST", "/lists/bb/items", { reminder: "Buy seed trays" }),
  ];
  for (const filters of [
    { priority: "2" },
    { due: "none" },
    { tags: "garden" },
    { status: "completed" },
  ]) {
    const made = page({ away: true, queue: queue });
    await made.search("seed", filters);
    const found = groups(made).flat();
    assert.equal(found.includes("unsent-7"), false, JSON.stringify(filters));
  }
  const made = page({ away: true, queue: queue });
  await made.search("seed", { status: "active" });
  assert.deepEqual(groups(made), [["Garden", "unsent-7", "b1"]]);
});

test("the server's own answer has no waiting change laid over it", async () => {
  const made = page({
    queue: [change("PUT", "/items/a2", { reminder: "Water the ferns" })],
  });
  await made.search("plants");
  assert.deepEqual(groups(made), [["Home", "a2"]]);
});

// --- The search made again by the page ---

test("the search on screen is made again, and takes the place of the one shown", async () => {
  const made = page({ away: true });
  await made.search("the");
  made.env.queue = [change("DELETE", "/items/a1")];
  made.again();
  await settled();
  assert.deepEqual(groups(made), [
    ["Home", "a2"],
    ["Work", "c1"],
  ]);
  // No task comes in: those shown were there before.
  assert.deepEqual(entering(made), []);
});

test("made again with nothing changed, nothing is drawn", async () => {
  const made = page({ away: true });
  await made.search("the");
  made.again();
  await settled();
  assert.equal(made.env.results.draws, 1);
});

test("made again when the server is back, its answers take the stored lists' place", async () => {
  const made = page({ away: true });
  made.env.server.aa = [task("a9", "Call the dentist")];
  await made.search("the");
  assert.equal(note(made), SAVED);
  made.env.away = false;
  const again = page(Object.assign({}, made.env, { away: false }));
  await again.search("the");
  assert.equal(note(again), null);
  assert.deepEqual(groups(again)[0], ["Home", "a9"]);
});

test("no search is made again on another view, or before the page has started", async () => {
  for (const options of [
    { view: "home" },
    { view: "item" },
    { ready: false },
  ]) {
    const made = page(Object.assign({ away: true }, options));
    made.again();
    await settled();
    assert.equal(made.env.results.draws, 0, JSON.stringify(options));
    assert.deepEqual(made.env.storedReads, []);
  }
});

test("a search made again during a press waits for its end", async () => {
  const made = page({ away: true });
  await made.search("the");
  made.env.queue = [change("DELETE", "/items/a1")];
  made.press(true);
  made.again();
  await settled();
  assert.deepEqual(groups(made)[0], ["Home", "a1", "a2"]);
  made.press(false);
  assert.deepEqual(groups(made)[0], ["Home", "a2"]);
  // Drawn then as it would have been: no task that was there comes in.
  assert.deepEqual(entering(made), []);
});

// --- The lists stored on the device ---

test("a list is taken from the page's own copy, and the worker is not asked", async () => {
  const made = page({ worker: true });
  const stored = await made.storedList("bb");
  assert.deepEqual(
    stored.items.map((item) => item.id),
    ["b1"],
  );
  assert.deepEqual(stored.columns, ["To Do", "Done"]);
  assert.deepEqual(made.env.asked, []);
});

test("without a copy of its own, the answer the service worker has stored", async () => {
  const made = page({ stored: {}, worker: true });
  made.env.workerHas = { bb: TASKS().bb };
  const stored = await made.storedList("bb");
  assert.deepEqual(
    stored.items.map((item) => item.id),
    ["b1"],
  );
  assert.deepEqual(made.env.asked, [{ address: "/lists/bb", whole: true }]);
  // A list the worker has nothing of either.
  assert.equal(await made.storedList("cc"), null);
});

test("without a copy and without a worker there is nothing, and nothing is asked", async () => {
  const made = page({ stored: {} });
  assert.equal(await made.storedList("bb"), null);
  assert.deepEqual(made.env.asked, []);
});

// --- The tags to filter by ---

test("the search is made before the tags are answered for", async () => {
  const made = page();
  made.env.api = ((api) => (address, opts) => {
    if (address === "/tags") return new Promise(() => {});
    return api(address, opts);
  })(made.env.api);
  made.open();
  await settled();
  assert.deepEqual(groups(made), [
    ["Home", "a1", "a2"],
    ["Garden", "b1"],
    ["Work", "c1"],
  ]);
});

test("the server's tags are the ones to filter by", async () => {
  const made = page();
  made.env.api = ((api) => (address, opts) => {
    if (address === "/tags") return Promise.resolve({ tags: ["x", "y"] });
    return api(address, opts);
  })(made.env.api);
  await made.open();
  assert.deepEqual(made.env.chips, ["x", "y"]);
});

test("without the server the tags are those of the stored tasks, sorted", async () => {
  const stored = TASKS();
  stored.aa[0].tags = ["money", "calls"];
  stored.cc[0].tags = ["calls", "Work"];
  const made = page({
    away: true,
    stored: stored,
    queue: [change("PUT", "/items/a2", { tags: ["ferns"] })],
  });
  made.env.api = () => Promise.reject(new TypeError("Failed to fetch"));
  await made.open();
  assert.deepEqual(made.env.chips, [
    "Work",
    "calls",
    "ferns",
    "garden",
    "money",
  ]);
});

// --- What earlier searches left with the service worker ---

function store(addresses) {
  const kept = new Set(addresses.map((a) => "https://server.test:8080" + a));
  return {
    kept: kept,
    open: async () => ({
      keys: async () => [...kept].map((url) => ({ url: url })),
      delete: async (request) => kept.delete(request.url),
    }),
  };
}

test("the stored answers of earlier searches are deleted, and nothing else", async () => {
  const caches = store([
    "/api/lists",
    "/api/lists/aa",
    "/api/lists/aa?q=seeds",
    "/api/lists/bb?status=active&due=today",
    "/api/lists/aa/board",
    "/api/tags",
    "/api/calendar/segments?start=2026-03-01&days=7",
    "/api/stats?list_id=aa",
  ]);
  const made = page({ caches: caches });
  await made.forget();
  assert.deepEqual(
    [...caches.kept].map((url) => url.slice("https://server.test:8080".length)),
    [
      "/api/lists",
      "/api/lists/aa",
      "/api/lists/aa/board",
      "/api/tags",
      "/api/calendar/segments?start=2026-03-01&days=7",
      "/api/stats?list_id=aa",
    ],
  );
});

test("a browser without such a store, or with a broken one, is left alone", async () => {
  await page({ caches: undefined }).forget();
  await page({
    caches: {
      open: async () => {
        throw new Error("no store");
      },
    },
  }).forget();
});

// --- Where the search is made again from ---

test("the page makes the search again where what it was made from changes", () => {
  for (const name of [
    "saveOfflineQueue",
    "showStoredQueue",
    "queueRunsEnded",
  ]) {
    assert.ok(functionText(name).includes("searchAgain();"), name);
  }
});

test("a press in the search's results is followed as one in a list is", () => {
  assert.ok(
    source.includes(
      '"#list-view, #board-view, #calendar-view, #search-results, #detail-body"',
    ),
  );
});

test("results drawn again give the focus back to the one that had it", async () => {
  const made = page({ away: true });
  await made.search("the");
  made.env.focus = null;
  // Nothing is drawn, and the focus is left where it is.
  made.again();
  await settled();
  assert.equal(made.env.focus, null);
  made.env.queue = [change("DELETE", "/items/a1")];
  made.again();
  await settled();
  assert.deepEqual(made.env.focus, [
    "read with 2",
    "the focus given back with 2",
  ]);
});

test("the end of a press makes the list's waiting redraw and the search's, each once", async () => {
  const made = page({ away: true });
  await made.search("the");
  made.env.queue = [change("DELETE", "/items/a1")];
  made.press(true);
  made.listWaits();
  made.again();
  await settled();
  made.press(false);
  assert.equal(made.env.listDraws, 1);
  assert.equal(made.env.results.draws, 2);
  assert.equal(made.waits(), false);
  // A press that ends with nothing waiting draws nothing.
  made.press(true);
  made.press(false);
  made.press(false);
  assert.equal(made.env.listDraws, 1);
  assert.equal(made.env.results.draws, 2);
});

test("the page deletes the earlier searches' answers when it starts", () => {
  assert.ok(functionText("init").includes("    forgetSearchAnswers();\n"));
});
