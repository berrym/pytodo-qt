// A task opens from whatever list it is in (#139): the search looks in
// every list, and an address can be of any (doSearch, columnsFor,
// otherListOf, openTaskOfAnotherList, chooseList, leaveDetailSheet and
// onRouteChange in src/pytodo_qt/web/static/app.js).
// Run by tests/test_web_pwa.py with `node --test`.
//
// The functions are taken out of the page's script as text and run
// against stand-ins for the page, the server and IndexedDB.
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

const settled = async () => {
  for (let i = 0; i < 30; i++) await Promise.resolve();
};

function element() {
  return {
    classes: new Set(),
    children: [],
    set innerHTML(text) {
      this.children = [];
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

// The lists on the server: "home" is the chosen one.
const LISTS = {
  home: { name: "Home", columns: ["To Do", "Done"], items: ["h1", "h2"] },
  garden: { name: "Garden", columns: ["Ideas", "Grown"], items: ["g1"] },
  work: { name: "Work", columns: ["To Do", "Done"], items: ["w1"] },
};

// options:
//   stored   the lists with a copy in IndexedDB, {id: [task ids]}
//   starting true while the page is starting
// env.answer holds the reads of a list back, once set: each waits in
// env.reads until it is called.
function page(options) {
  const env = Object.assign({ stored: {}, calls: [], toasts: [] }, options);
  env.element = element;
  env.lists = JSON.parse(JSON.stringify(LISTS));
  env.reads = [];
  env.timers = [];
  env.sheet = element();
  env.sheet.classes.add("hidden");
  env.results = element();
  env.nothing = element();
  env.input = { value: "" };
  env.location = { hash: "#/" };
  // The tab's store and the device's, as far as a list is kept in them.
  const store = () => {
    const kept = {};
    return {
      kept: kept,
      setItem: (key, value) => {
        kept[key] = value;
      },
    };
  };
  env.tab = store();
  env.device = store();
  env.items = (id) => env.lists[id].items.map((item) => ({ id: item }));
  env.read = (id) => {
    if (!env.slow) return Promise.resolve();
    return new Promise((resolve) => env.reads.push(resolve));
  };
  env.ask = async (url) => {
    const [, id, query] = /^\/lists\/(\w+)(?:\?q=(.*))?$/.exec(url);
    await env.read(id);
    if (env.fails === id) throw new Error("no answer");
    return {
      board_columns: env.lists[id].columns,
      items: env.items(id).filter((item) => item.id.startsWith(query || "")),
    };
  };
  return new Function(
    "env",
    [
      "var currentListId = 'home';",
      // The list a task brings with it is kept (chosen_list.test.js).
      "var CHOSEN_LIST_KEY = 'pytodo_chosen_list';",
      "var PLACE_STORES = ['sessionStorage', 'localStorage'];",
      "var window = { sessionStorage: env.tab, localStorage: env.device };",
      functionText("keepPlace"),
      "var tappedTask = null;",
      "var appReady = !env.starting;",
      "var location = env.location;",
      "var cachedLists = Object.keys(env.lists).map(function (id) { return { id: id, name: env.lists[id].name }; });",
      "var cachedItems = env.items('home');",
      "var cachedBoardData = { board_columns: env.lists.home.columns };",
      "var listPickerName = { textContent: 'Home' };",
      "var detailSheet = env.sheet;",
      "var detailBody = env.element();",
      "var setTimeout = function (run, wait) { env.timers.push(run); env.waited = wait; };",
      "function showToast(text) { env.toasts.push(text); }",
      "async function getCachedListRecord(id) { env.calls.push('stored copy of ' + id); return env.stored[id] ? { items: env.stored[id].map(function (item) { return { id: item }; }) } : null; }",
      // As the page's own: the stored copy at once, then the answer.
      "async function refreshCurrentList() {",
      "  var id = currentListId;",
      "  if (env.stored[id]) cachedItems = env.stored[id].map(function (item) { return { id: item }; });",
      "  await env.read(id);",
      "  if (id !== currentListId) return;",
      "  if (env.refused !== id) { cachedItems = env.items(id); return; }",
      // The server no longer has the list for this page, which the page
      // was not told of (private_lists.test.js).
      "  cachedItems = []; cachedLists = cachedLists.filter(function (lst) { return lst.id !== id; });",
      "  leaveList();",
      "}",
      "function closeContextMenu() {}",
      "function closeDetailSheet() { env.calls.push('closed'); detailSheet.classList.add('hidden'); }",
      "var openingIn = null;",
      // The header's title and the mark among the lists follow the
      // chosen list (wide_window.test.js). Here the window is narrow
      // and neither is on the page.
      "var wideWindow = { matches: false }, listSheetBody = null;",
      "var history = { state: null, replaceState: function (state) { history.state = state; } };",
      "function _fitCalendar() {}",
      functionText("navigateTo"),
      functionText("shownView"),
      functionText("showHeaderTitle"),
      functionText("markChosenList"),
      functionText("nameChosenList"),
      functionText("leaveList"),
      functionText("getRoute"),
      functionText("chooseList"),
      functionText("columnsFor"),
      "var foundTasks = {};",
      "var searchesBegun = 0;",
      "var searchFilters = { priority: null, status: 'all', due: null, tags: null };",
      "var searchInput = env.input;",
      "var searchResults = env.results;",
      "var searchEmpty = env.nothing;",
      "var document = { createElement: env.element, getElementById: env.element, querySelectorAll: function () { return []; } };",
      "function createItemCard(item) { var card = env.element(); card.id = item.id; return card; }",
      "function api(url) { return env.ask(url); }",
      // The search itself is tested in search.test.js: here the server
      // answers it, and nothing is stored to search in its place.
      "var SEARCH_STORED_AFTER = 1000, serverConnected = true, searchNote = null;",
      "var pressHeld = false, searchDrawWaiting = null;",
      "var searchDrawn = { search: 0, from: '', ids: {} };",
      "var fingerprint = JSON.stringify;",
      "var clearTimeout = function () {};",
      "async function storedList() { return null; }",
      // The focus across a draw is tested in task_panel.test.js.
      "function focusedTask() { return null; }",
      "function focusTaskAgain() {}",
      "function markTabStop() {}",
      "var searchFieldAwaited = false;",
      functionText("searchWanted"),
      functionText("searchAddress"),
      functionText("showSearch"),
      functionText("doSearch"),
      functionText("otherListOf"),
      "var STORED_TASK_SHOWN_AFTER = 1000;",
      functionText("openTaskOfAnotherList"),
      // The sheet itself: as far as it finds its task.
      "function openDetailSheet(itemId) {",
      "  if (!cachedItems.some(function (item) { return item.id === itemId; })) { openTaskOfAnotherList(itemId); return; }",
      "  env.opened = itemId; detailSheet.classList.remove('hidden');",
      "}",
      "function hideDetailSheet() { env.calls.push('closing'); detailSheet.classList.add('closing'); }",
      functionText("leaveDetailSheet"),
      "var prevView = 'home';",
      "var viewOrder = ['home', 'search', 'settings'];",
      "var bottomNav = { querySelectorAll: function () { return []; } };",
      "var viewToggle = null, headerTitle = null;",
      "function refreshSearch() {}",
      "function searchAgain() {}",
      "function refreshSettings() {}",
      functionText("showView"),
      functionText("onRouteChange"),
      "return {",
      "  env: env,",
      "  go: function (hash) { location.hash = hash; onRouteChange(); },",
      // As a tap on a task's card does it.
      "  tap: function (id) { tappedTask = id; location.hash = '#/item/' + id; onRouteChange(); },",
      "  tapWithout: function (id) { tappedTask = id; },",
      "  tapped: function () { return tappedTask; },",
      "  search: function (text) { env.input.value = text; return doSearch(); },",
      "  choose: chooseList,",
      "  dropList: function (id) { cachedLists = cachedLists.filter(function (lst) { return lst.id !== id; }); },",
      "  columnsFor: columnsFor,",
      "  list: function () { return currentListId; },",
      "  listName: function () { return listPickerName.textContent; },",
      "  found: function () { return env.results.children.map(function (group) { return group.children.slice(1).map(function (card) { return card.id; }); }); },",
      "};",
    ].join("\n"),
  )(env);
}

const open = (made) => !made.env.sheet.classes.has("hidden");

test("a task the search found in another list opens, in its list", async () => {
  const made = page();
  await made.search("g1");
  made.go("#/item/g1");
  await settled();
  assert.equal(made.env.opened, "g1");
  assert.equal(open(made), true);
  assert.equal(made.list(), "garden");
  assert.equal(made.listName(), "Garden");
  assert.equal(made.env.location.hash, "#/item/g1");
  assert.deepEqual(made.env.toasts, []);
  // The search knew the list: no stored copy is read for it.
  assert.deepEqual(made.env.calls, []);
});

// --- Which list is kept as the place to come back to (#140) ---

const keptList = (made) => [
  made.env.tab.kept.pytodo_chosen_list,
  made.env.device.kept.pytodo_chosen_list,
];

test("a task tapped in the page brings its list for the tab and the device", async () => {
  const made = page();
  await made.search("g1");
  made.tap("g1");
  await settled();
  assert.equal(made.list(), "garden");
  assert.deepEqual(keptList(made), ["garden", "garden"]);
});

test("a task opened by its address brings its list for the tab only", async () => {
  // At the start of a page, from a link, or with Back: found by the
  // search before or by the stored copies, the list was not chosen.
  for (const searched of [true, false]) {
    const made = page({ stored: { garden: ["g1"] } });
    if (searched) await made.search("g1");
    made.go("#/item/g1");
    await settled();
    assert.equal(made.list(), "garden");
    assert.deepEqual(keptList(made), ["garden", undefined]);
  }
});

test("a tap counts for the address it made, and for no later one", async () => {
  const made = page({ stored: { garden: ["g1"] } });
  made.tap("h2");
  assert.equal(made.tapped(), null);
  await settled();
  assert.equal(made.env.opened, "h2");
  // A task of the chosen list chooses none.
  assert.deepEqual(keptList(made), [undefined, undefined]);
  made.go("#/item/g1");
  await settled();
  assert.deepEqual(keptList(made), ["garden", undefined]);
});

test("a tap on one task does not make another task's list the device's", async () => {
  const made = page({ stored: { garden: ["g1"], work: ["w1"] } });
  // The address changes to another task than the one tapped, as it
  // can where two changes come close together.
  made.tapWithout("g1");
  made.go("#/item/w1");
  await settled();
  assert.equal(made.list(), "work");
  assert.deepEqual(keptList(made), ["work", undefined]);
});

test("a list left for the one before it: that one is the tab's again", async () => {
  const made = page({ stored: { garden: ["g1"] } });
  made.choose("work");
  await settled();
  assert.deepEqual(keptList(made), ["work", "work"]);
  made.env.refused = "garden";
  made.go("#/item/g1");
  await settled();
  assert.equal(made.list(), "work");
  assert.deepEqual(keptList(made), ["work", "work"]);
});

test("going back makes no choice for the device", async () => {
  // On the first list, which nobody chose: the tab's again, and the
  // device still has no choice of its own.
  const made = page({ stored: { garden: ["g1"] } });
  made.env.refused = "garden";
  made.go("#/item/g1");
  await settled();
  assert.equal(made.list(), "home");
  assert.deepEqual(keptList(made), ["home", undefined]);
});

test("a task of the chosen list opens as before", async () => {
  const made = page();
  made.go("#/item/h2");
  await settled();
  assert.equal(made.env.opened, "h2");
  assert.equal(made.list(), "home");
});

test("an address of another list's task opens it by the stored copies", async () => {
  const made = page({ stored: { garden: ["g1"], work: ["w1"] } });
  made.go("#/item/w1");
  await settled();
  assert.equal(made.env.opened, "w1");
  assert.equal(made.list(), "work");
  // The chosen list is on screen: the task is not in it.
  assert.deepEqual(made.env.calls, [
    "stored copy of garden",
    "stored copy of work",
  ]);
});

for (const starting of [false, true]) {
  test(
    "a task in no list: " + (starting ? "nothing said at the start" : "said"),
    async () => {
      const made = page({ starting: starting, stored: { garden: ["g1"] } });
      made.go("#/item/gone");
      await settled();
      assert.equal(open(made), false);
      assert.equal(made.list(), "home");
      assert.equal(made.env.location.hash, "#/");
      assert.deepEqual(
        made.env.toasts,
        starting ? [] : ["That task could not be found"],
      );
    },
  );
}

test("a task deleted since it was found is said to be gone", async () => {
  const made = page();
  await made.search("g1");
  made.env.lists.garden.items = [];
  made.go("#/item/g1");
  await settled();
  assert.equal(open(made), false);
  assert.equal(made.env.location.hash, "#/");
  assert.deepEqual(made.env.toasts, ["That task could not be found"]);
});

test("a task of a list that was deleted since is said to be gone", async () => {
  const made = page({ stored: { garden: ["g1"] } });
  await made.search("g1");
  made.dropList("garden");
  made.go("#/item/g1");
  await settled();
  assert.equal(made.list(), "home");
  assert.deepEqual(made.env.toasts, ["That task could not be found"]);
});

test("a slow server: the stored task is shown after a second", async () => {
  const made = page({ stored: { garden: ["g1"] } });
  made.env.slow = true;
  made.go("#/item/g1");
  await settled();
  assert.equal(open(made), false);
  assert.equal(made.env.waited, 1000);
  made.env.timers.forEach((run) => run());
  await settled();
  assert.equal(made.env.opened, "g1");
});

test("a list the server refuses is never opened from its stored copy", async () => {
  // Made private, or deleted, and the page not told yet.
  for (const searched of [true, false]) {
    const made = page({ stored: { garden: ["g1"] } });
    if (searched) await made.search("g1");
    made.choose("work");
    await settled();
    made.env.refused = "garden";
    made.go("#/item/g1");
    await settled();
    assert.equal(made.env.opened, undefined);
    assert.equal(open(made), false);
    assert.equal(made.env.location.hash, "#/");
    // Back to the list chosen before, not to the first.
    assert.equal(made.list(), "work");
    assert.deepEqual(made.env.toasts, ["That task could not be found"]);
  }
});

test("refused after it was shown for want of an answer: it is closed", async () => {
  const made = page({ stored: { garden: ["g1"] } });
  made.env.slow = true;
  made.env.refused = "garden";
  made.go("#/item/g1");
  await settled();
  made.env.timers.forEach((run) => run());
  await settled();
  assert.equal(open(made), true);
  made.env.reads.splice(0).forEach((answer) => answer());
  await settled();
  assert.equal(open(made), false);
  assert.deepEqual(made.env.calls.slice(-1), ["closed"]);
  assert.equal(made.list(), "home");
  assert.deepEqual(made.env.toasts, ["That task could not be found"]);
});

test("a list that goes after a task was opened in it is left as any other", async () => {
  const made = page();
  await made.search("g1");
  made.go("#/item/g1");
  await settled();
  made.env.refused = "garden";
  made.choose("garden");
  await settled();
  assert.deepEqual(made.env.toasts, [
    "The list you had open is no longer available",
  ]);
  assert.equal(made.list(), null);
});

test("a list chosen by hand meanwhile, and gone, is left as any other", async () => {
  const made = page({ stored: { garden: ["g1"] } });
  made.env.slow = true;
  made.go("#/item/g1");
  await settled();
  made.env.slow = false;
  made.env.refused = "work";
  made.choose("work");
  await settled();
  assert.equal(made.list(), null);
  assert.deepEqual(made.env.toasts, [
    "The list you had open is no longer available",
  ]);
});

test("of two tasks opened one after the other the later one's list counts", async () => {
  const made = page({ stored: { garden: ["g1"], work: ["w1"] } });
  made.env.slow = true;
  made.env.refused = "work";
  made.go("#/item/g1");
  await settled();
  made.go("#/item/w1");
  await settled();
  // The first is answered, then the second refused.
  for (const answer of made.env.reads.splice(0)) {
    answer();
    await settled();
  }
  assert.equal(made.list(), "garden");
  assert.deepEqual(made.env.toasts, ["That task could not be found"]);
});

test("a slow server and no stored copy: the answer is waited for", async () => {
  const made = page();
  await made.search("g1");
  made.env.slow = true;
  made.go("#/item/g1");
  await settled();
  made.env.timers.forEach((run) => run());
  await settled();
  assert.equal(open(made), false);
  assert.deepEqual(made.env.toasts, []);
  made.env.reads.forEach((answer) => answer());
  await settled();
  assert.equal(made.env.opened, "g1");
});

test("the person went elsewhere meanwhile: nothing opens", async () => {
  const made = page();
  await made.search("g1");
  made.env.slow = true;
  made.go("#/item/g1");
  await settled();
  made.go("#/settings");
  made.env.reads.forEach((answer) => answer());
  await settled();
  assert.equal(open(made), false);
  assert.equal(made.env.location.hash, "#/settings");
  assert.deepEqual(made.env.toasts, []);
});

test("left before its list was known: the chosen list stays", async () => {
  const made = page({ stored: { garden: ["g1"] } });
  made.go("#/item/g1");
  made.go("#/settings");
  await settled();
  assert.equal(made.list(), "home");
});

test("another list was chosen meanwhile: the task is let go", async () => {
  const made = page();
  await made.search("g1");
  made.env.slow = true;
  made.go("#/item/g1");
  await settled();
  made.choose("work");
  made.env.reads.forEach((answer) => answer());
  await settled();
  assert.equal(made.list(), "work");
  assert.equal(open(made), false);
  // Not left in place: a second tap on the task is to be a change.
  assert.equal(made.env.location.hash, "#/");
  assert.deepEqual(made.env.toasts, []);
});

// --- The columns in a task's menu ---

test("a found task's columns are its own list's", async () => {
  const made = page();
  await made.search("");
  assert.deepEqual(made.columnsFor("g1"), ["Ideas", "Grown"]);
  assert.deepEqual(made.columnsFor("h1"), ["To Do", "Done"]);
  assert.deepEqual(made.columnsFor("not found"), ["To Do", "Done"]);
});

test("the chosen list's columns are those on screen, not those once found", async () => {
  const made = page();
  made.env.lists.home.columns = ["Old"];
  await made.search("");
  assert.deepEqual(made.columnsFor("h1"), ["To Do", "Done"]);
});

// --- Two searches at once ---

test("a search begun before the last is dropped", async () => {
  // The first is answered last.
  const made = page();
  made.env.slow = true;
  const first = made.search("g");
  await settled();
  const late = made.env.reads.splice(0);
  made.env.slow = false;
  await made.search("w");
  late.forEach((answer) => answer());
  await first;
  assert.deepEqual(made.found(), [["w1"]]);
});

test("what an earlier search found is not gone by", async () => {
  // The task has been moved to another list since.
  const made = page({ stored: { work: ["g1", "w1"] } });
  await made.search("g1");
  made.env.lists.garden.items = [];
  made.env.lists.work.items = ["g1", "w1"];
  await made.search("zzz");
  made.go("#/item/g1");
  await settled();
  assert.equal(made.env.opened, "g1");
  assert.equal(made.list(), "work");
});

test("a search replaces what the one before it found", async () => {
  const made = page();
  await made.search("g");
  await made.search("w");
  assert.deepEqual(made.found(), [["w1"]]);
  await made.search("zzz");
  assert.deepEqual(made.found(), []);
  assert.equal(made.env.nothing.classes.has("hidden"), false);
});

test("a list that cannot be read is left out, dropped searches included", async () => {
  const made = page();
  made.env.fails = "garden";
  await made.search("");
  assert.deepEqual(made.found(), [["h1", "h2"], ["w1"]]);
});

// --- Back from a task ---

for (const hash of ["#/", "#/search", "#/settings"]) {
  test("an open task is closed when the address goes to " + hash, async () => {
    const made = page();
    made.go("#/item/h1");
    made.go(hash);
    assert.deepEqual(made.env.calls, ["closing"]);
    assert.equal(made.env.location.hash, hash);
    // Closing already: the sheet's own close ends in the address "#/".
    made.go("#/");
    assert.deepEqual(made.env.calls, ["closing"]);
  });
}

test("with no task open nothing is closed", () => {
  const made = page();
  made.go("#/search");
  assert.deepEqual(made.env.calls, []);
});
