// A list the server no longer has for the page, made private or
// deleted, leaves the screen and the device (#142): refreshLists,
// refreshCurrentList, leaveList, forgetListsNotIn and what they call in
// src/pytodo_qt/web/static/app.js.
// Run by tests/test_web_pwa.py with `node --test`.
//
// The functions are taken out of the page's script as text and run
// against stand-ins for the page, the server and the stores.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const QueueRules = require("../../src/pytodo_qt/web/static/offline-queue.js");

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

// Turns of the event loop, which the stand-ins below take as well, and
// no length of time: a timer of 0 ms takes about 16 on Windows.
const settled = async () => {
  for (let i = 0; i < 50; i++) await new Promise(setImmediate);
};

const BASE = "https://desktop.local:5364";

// options:
//   current   the id of the chosen list
//   open      "task" or "menu", where one of the two is open
//   view      the view on screen
//   answers   addresses the service worker has answers of
//   idb       false where IndexedDB cannot be had
//   caches    "none" without a service worker's store, "broken" for one
//             that cannot be opened
// env.server holds the lists as the server has them, by id; what it
// answers is env.silent: no answer, env.storedLists: the lists from the
// service worker's store.
function page(options) {
  const env = Object.assign(
    { current: "garden", view: "home", answers: [], toasts: [], calls: [] },
    options,
  );
  // The tab's store and the device's, each with the list that was
  // chosen in it.
  const store = (list) => {
    const kept = list ? { pytodo_chosen_list: list } : {};
    return {
      kept: kept,
      getItem: (key) => (key in kept ? kept[key] : null),
      setItem: (key, value) => {
        kept[key] = value;
      },
      removeItem: (key) => {
        delete kept[key];
      },
    };
  };
  env.tab = store(env.current);
  env.device = store(
    env.deviceList === undefined ? env.current : env.deviceList,
  );
  env.server = { home: ["h1"], garden: ["g1", "g2"], work: ["w1"] };
  env.kept = { home: ["h1"], garden: ["g1", "g2"], work: ["w1"] };
  env.drawn = [];
  env.addresses = new Set(env.answers.map((address) => BASE + address));
  env.api = async (address) => {
    env.calls.push(address);
    if (env.before) await env.before(address);
    if (env.silent) throw new TypeError("Failed to fetch");
    if (address === "/lists") {
      const ids = env.storedLists || Object.keys(env.server);
      return {
        data: { lists: ids.map((id) => ({ id: id, name: "List " + id })) },
        savedAt: env.storedLists ? 5 : null,
      };
    }
    const id = address.slice("/lists/".length);
    if (env.notTheServers || !env.server[id]) {
      const error = new Error("List not found");
      error.status = 404;
      error.notTheServers = Boolean(env.notTheServers);
      throw error;
    }
    return {
      data: {
        id: id,
        board_columns: ["To Do", "Done"],
        items: env.server[id].map((item) => ({ id: item })),
      },
      savedAt: null,
    };
  };
  // IndexedDB as far as it is used here: one walk over the copies.
  env.db =
    env.idb === false
      ? null
      : {
          transaction: () => {
            const tx = {
              objectStore: () => ({
                openCursor: () => {
                  const ids = Object.keys(env.kept);
                  const walk = { result: null };
                  let at = 0;
                  const step = () => {
                    walk.result =
                      at < ids.length
                        ? {
                            value: { listId: ids[at] },
                            delete: () => delete env.kept[ids[at]],
                            continue: () => {
                              at += 1;
                              setImmediate(step);
                            },
                          }
                        : null;
                    walk.onsuccess();
                    if (walk.result === null) {
                      setImmediate(() => tx.oncomplete());
                    }
                  };
                  setImmediate(step);
                  return walk;
                },
              }),
            };
            return tx;
          },
        };
  env.store = {
    open: async () => {
      if (env.caches === "broken") throw new Error("no store");
      return {
        keys: async () => [...env.addresses].map((url) => ({ url: url })),
        delete: async (request) => env.addresses.delete(request.url),
      };
    },
  };
  return new Function(
    "env",
    "QueueRules",
    [
      "var caches = env.caches === 'none' ? undefined : env.store;",
      "var DATA_CACHE = 'pytodo-data';",
      "var console = { error: function () {} };",
      "var currentListId = env.current, shownListId = env.current;",
      // No task is being opened in another list (other_list.test.js).
      "var openingIn = null;",
      "var cachedLists = [], lastListsFingerprint = '';",
      "var fingerprint = JSON.stringify;",
      "var serverItems = env.current ? env.server[env.current].map(function (id) { return { id: id }; }) : [];",
      "var serverBoardData = { board_columns: ['To Do', 'Done'] };",
      "var listNotStored = false, boardNotStored = false, listPending = false;",
      "var listIsServers = true, listReadsBegun = 0;",
      "var pinScreenUp = false, serverConnected = true;",
      "var storedCopies = env.copies === undefined ? { home: {}, garden: {}, work: {} } : env.copies;",
      "var listPickerName = { textContent: 'List ' + env.current };",
      "var listSheet = null;",
      // The header's title and the mark among the lists follow the
      // chosen list (wide_window.test.js). Here the window is narrow
      // and neither is on the page.
      "var wideWindow = { matches: false }, headerTitle = null, listSheetBody = null;",
      functionText("shownView"),
      functionText("showHeaderTitle"),
      functionText("markChosenList"),
      functionText("nameChosenList"),
      "var detailSheet = { classList: { contains: function () { return env.open !== 'task'; } } };",
      "function closeDetailSheet() { env.open = null; }",
      "function closeContextMenu() { if (env.open === 'menu') env.open = null; }",
      "function showToast(text) { env.toasts.push(text); }",
      "function apiAnswer(address) { return env.api(address); }",
      "async function openIDB() { return env.db; }",
      "function cacheListsData(lists) { env.listsKept = lists.map(function (lst) { return lst.id; }); }",
      "async function getCachedLists() { return null; }",
      "async function getCachedListRecord(id) { return env.kept[id] ? { items: env.kept[id].map(function (item) { return { id: item }; }), savedAt: 5 } : null; }",
      "function storeLists() {}",
      "function storeListAnswer() {}",
      "function sweepStoredData() {}",
      "function setDataSavedAt() {}",
      "function markSynced() {}",
      "function readListAgainSoon() { env.calls.push('again soon'); }",
      "function showQueuedChanges() { env.drawn.push({ list: currentListId, items: serverItems.map(function (item) { return item.id; }), board: serverBoardData !== null, notStored: listNotStored }); }",
      "function getRoute() { return { view: env.view }; }",
      "function refreshSearch() { env.calls.push('search again'); }",
      "function refreshTrash() { env.calls.push('trash again'); }",
      // The list that is left is no longer kept as the place to come
      // back to, in the tab or on the device (chosen_list.test.js).
      "var CHOSEN_LIST_KEY = 'pytodo_chosen_list';",
      "var PLACE_STORES = ['sessionStorage', 'localStorage'];",
      "var window = { sessionStorage: env.tab, localStorage: env.device };",
      functionText("placeKept"),
      functionText("keepPlace"),
      functionText("forgetChosenList"),
      functionText("renderLists"),
      functionText("leaveList"),
      functionText("forgetListsNotIn"),
      functionText("forgetCopiesNotIn"),
      functionText("listOfAddress"),
      functionText("forgetAnswersNotIn"),
      functionText("showStoredCopy"),
      functionText("refreshLists"),
      functionText("refreshCurrentList"),
      "return {",
      "  env: env,",
      "  told: refreshCurrentList,",
      "  refreshLists: refreshLists,",
      "  choose: function (id) { currentListId = id; },",
      "  list: function () { return currentListId; },",
      "  listName: function () { return listPickerName.textContent; },",
      "  copies: function () { return storedCopies; },",
      "  items: function () { return serverItems.map(function (item) { return item.id; }); },",
      "  listOfAddress: listOfAddress,",
      "};",
    ].join("\n"),
  )(env, QueueRules);
}

const GONE = "The list you had open is no longer available";

for (const open of [null, "task", "menu"]) {
  test(
    "the list on screen is left for another" +
      (open ? ", with a " + open + " open" : ""),
    async () => {
      const made = page({ open: open });
      delete made.env.server.garden;
      await made.told();
      await settled();
      assert.equal(made.list(), "home");
      assert.equal(made.listName(), "List home");
      assert.deepEqual(made.items(), ["h1"]);
      assert.equal(made.env.open, null);
      assert.deepEqual(made.env.toasts, [GONE]);
      // From the server's refusal on, nothing of it was drawn.
      assert.equal(
        made.env.drawn.some((drawn) => drawn.items.includes("g1")),
        false,
      );
      assert.deepEqual(Object.keys(made.env.kept), ["home", "work"]);
      assert.deepEqual(Object.keys(made.copies()), ["home", "work"]);
    },
  );
}

test("the board of it goes at once as well", async () => {
  const made = page();
  delete made.env.server.garden;
  await made.told();
  assert.deepEqual(made.env.drawn[0], {
    list: "garden",
    items: [],
    board: false,
    notStored: false,
  });
});

test("another list on screen stays, and nothing is said", async () => {
  const made = page({ current: "home", open: "task" });
  delete made.env.server.garden;
  await made.told();
  await settled();
  assert.equal(made.list(), "home");
  assert.equal(made.env.open, "task");
  assert.deepEqual(made.env.toasts, []);
  assert.deepEqual(Object.keys(made.env.kept), ["home", "work"]);
});

test("with no list left the page shows none, and asks again", async () => {
  const made = page();
  made.env.server = {};
  await made.told();
  await settled();
  assert.equal(made.list(), null);
  assert.equal(made.listName(), "No lists");
  assert.deepEqual(made.env.drawn.at(-1), {
    list: null,
    items: [],
    board: false,
    notStored: false,
  });
  assert.deepEqual(made.env.kept, {});
  // Once one is shared again the page has it.
  made.env.server = { work: ["w1"] };
  await made.told();
  assert.equal(made.list(), "work");
  assert.equal(made.listName(), "List work");
  assert.deepEqual(made.items(), ["w1"]);
});

// --- The list kept as the place to come back to (#140) ---

const keptList = (made) => [
  made.env.tab.kept.pytodo_chosen_list,
  made.env.device.kept.pytodo_chosen_list,
];

test("the list that is left is forgotten, in the tab and on the device", async () => {
  const made = page();
  assert.deepEqual(keptList(made), ["garden", "garden"]);
  delete made.env.server.garden;
  await made.told();
  await settled();
  assert.equal(made.list(), "home");
  // The first list is the tab's now; the device has no choice left.
  assert.deepEqual(keptList(made), ["home", undefined]);
});

test("the list last chosen on the device, still there, is the one gone to", async () => {
  const made = page({ deviceList: "work" });
  delete made.env.server.garden;
  await made.told();
  await settled();
  assert.equal(made.list(), "work");
  assert.equal(made.listName(), "List work");
  assert.deepEqual(keptList(made), ["work", "work"]);
});

test("a list kept on the device and gone is forgotten with another on screen", async () => {
  const made = page({ current: "home", deviceList: "garden" });
  delete made.env.server.garden;
  await made.refreshLists();
  await settled();
  assert.equal(made.list(), "home");
  assert.deepEqual(keptList(made), ["home", undefined]);
});

test("lists that are all there forget none", async () => {
  const made = page({ current: "home", deviceList: "garden" });
  await made.refreshLists();
  await settled();
  assert.deepEqual(keptList(made), ["home", "garden"]);
});

test("lists from the service worker's store forget no list", async () => {
  // Without the server a stored copy is all there is, and it can be
  // older than the choice.
  const made = page({ current: "home", deviceList: "garden" });
  made.env.storedLists = ["home", "work"];
  await made.refreshLists();
  await settled();
  assert.deepEqual(keptList(made), ["home", "garden"]);
});

test("a page that starts on stored lists shows the kept list, and keeps it", async () => {
  const made = page({ current: null });
  made.env.tab.kept.pytodo_chosen_list = "garden";
  made.env.device.kept.pytodo_chosen_list = "garden";
  made.env.storedLists = ["home", "garden", "work"];
  await made.refreshLists();
  await settled();
  assert.equal(made.list(), "garden");
  assert.deepEqual(keptList(made), ["garden", "garden"]);
});

test("stored lists without the kept one: the first is shown, the kept one stays", async () => {
  const made = page({ current: null });
  made.env.tab.kept.pytodo_chosen_list = "garden";
  made.env.device.kept.pytodo_chosen_list = "garden";
  made.env.storedLists = ["home", "work"];
  await made.refreshLists();
  await settled();
  assert.equal(made.list(), "home");
  assert.deepEqual(keptList(made), ["garden", "garden"]);
});

test("no answer and no stored lists: nothing is forgotten", async () => {
  const made = page({ current: null });
  made.env.tab.kept.pytodo_chosen_list = "garden";
  made.env.device.kept.pytodo_chosen_list = "garden";
  made.env.silent = true;
  await made.refreshLists();
  await settled();
  assert.equal(made.list(), null);
  assert.deepEqual(keptList(made), ["garden", "garden"]);
});

test("a list made on the page stays kept while an older answer comes", async () => {
  const made = page({ current: "home" });
  made.env.before = async () => {
    made.env.before = null;
    made.choose("new");
    made.env.tab.kept.pytodo_chosen_list = "new";
    made.env.device.kept.pytodo_chosen_list = "new";
  };
  await made.refreshLists();
  await settled();
  assert.equal(made.list(), "new");
  assert.deepEqual(keptList(made), ["new", "new"]);
});

// --- Where the server has not said so ---

test("without an answer the stored copy is shown, and kept", async () => {
  const made = page();
  made.env.silent = true;
  await made.told();
  await settled();
  assert.equal(made.list(), "garden");
  assert.deepEqual(made.items(), ["g1", "g2"]);
  assert.deepEqual(Object.keys(made.env.kept), ["home", "garden", "work"]);
  assert.ok(made.env.calls.includes("again soon"));
});

test("a 404 that is not the server's own is no answer", async () => {
  const made = page();
  made.env.notTheServers = true;
  await made.told();
  await settled();
  assert.equal(made.list(), "garden");
  assert.deepEqual(made.items(), ["g1", "g2"]);
});

test("lists from the service worker's store take nothing away", async () => {
  const made = page({ answers: ["/api/lists/garden"] });
  made.env.storedLists = ["home", "work"];
  await made.refreshLists();
  await settled();
  assert.equal(made.list(), "garden");
  assert.deepEqual(made.env.toasts, []);
  assert.deepEqual(Object.keys(made.env.kept), ["home", "garden", "work"]);
  assert.equal(made.env.addresses.size, 1);
});

test("a list made on the page while the lists were on their way is kept", async () => {
  for (const before of ["home", "garden"]) {
    const made = page({ current: before });
    delete made.env.server.garden;
    made.env.before = async () => {
      made.env.before = null;
      made.choose("new");
    };
    await made.refreshLists();
    await settled();
    assert.equal(made.list(), "new", before);
    assert.deepEqual(made.env.toasts, [], before);
  }
});

test("another list chosen before the refusal comes is not disturbed", async () => {
  const made = page();
  delete made.env.server.garden;
  made.env.before = async () => {
    made.env.before = null;
    made.choose("work");
  };
  await made.told();
  await settled();
  assert.equal(made.list(), "work");
  assert.deepEqual(made.env.toasts, []);
  assert.deepEqual(made.env.calls, ["/lists/garden"]);
});

// --- The stored answers ---

const ANSWERS = [
  "/api/lists",
  "/api/lists/home",
  "/api/lists/garden",
  "/api/lists/garden?q=seeds",
  "/api/lists/garden/board",
  "/api/calendar/segments?start=2026-12-14&days=7&list_id=home",
  "/api/calendar/segments?start=2026-12-14&days=7&list_id=garden",
  "/api/analytics/slip_rate?list_id=garden",
  "/api/tags",
  "/api/trash",
  "/api/undo-state",
];

test("its answers go, with those about all lists; other lists' stay", async () => {
  const made = page({ current: "home", answers: ANSWERS });
  delete made.env.server.garden;
  await made.refreshLists();
  await settled();
  assert.deepEqual(
    [...made.env.addresses].map((url) => url.slice(BASE.length)),
    [
      "/api/lists/home",
      "/api/calendar/segments?start=2026-12-14&days=7&list_id=home",
    ],
  );
});

test("with every list still there no answer goes", async () => {
  const made = page({ current: "home", answers: ANSWERS, view: "search" });
  await made.refreshLists();
  await settled();
  assert.equal(made.env.addresses.size, ANSWERS.length);
  assert.deepEqual(made.env.calls, ["/lists"]);
});

test("which list an address is about", () => {
  const made = page();
  const of = (address) => made.listOfAddress(BASE + address);
  assert.equal(of("/api/lists"), null);
  assert.equal(of("/api/lists/a-1"), "a-1");
  assert.equal(of("/api/lists/a-1?q=x"), "a-1");
  assert.equal(of("/api/lists/a-1/board"), "a-1");
  assert.equal(of("/api/calendar/segments?days=7&list_id=a-1"), "a-1");
  assert.equal(of("/api/tags"), null);
});

for (const [view, again] of [
  ["search", ["search again"]],
  ["settings", ["trash again"]],
  ["home", []],
]) {
  test("what " + view + " shows of all lists is read again", async () => {
    const made = page({ current: "home", view: view });
    delete made.env.server.garden;
    await made.refreshLists();
    await settled();
    assert.deepEqual(made.env.calls.slice(1), again);
  });
}

test("a store that is missing or broken does not keep the other", async () => {
  for (const broken of ["none", "broken"]) {
    const made = page({ current: "home", caches: broken, view: "search" });
    delete made.env.server.garden;
    await made.refreshLists();
    await settled();
    assert.deepEqual(Object.keys(made.env.kept), ["home", "work"], broken);
    assert.deepEqual(made.env.calls.slice(1), ["search again"], broken);
  }
  const made = page({
    current: "home",
    idb: false,
    answers: ANSWERS,
    copies: null,
    view: "search",
  });
  delete made.env.server.garden;
  await made.refreshLists();
  await settled();
  assert.equal(made.env.addresses.size, 2);
  assert.deepEqual(made.env.calls.slice(1), ["search again"]);
});
