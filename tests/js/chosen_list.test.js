// A page loaded again is where it was (#140): the chosen list and the
// kind of view are kept for the tab and for the device (placeKept,
// keepPlace, forgetChosenList, renderLists, chooseList and
// chooseViewMode in src/pytodo_qt/web/static/app.js).
// Run by tests/test_web_pwa.py with `node --test`.
//
// What forgets a list is tested where it happens: a list the server no
// longer has in private_lists.test.js, a device that is refused in
// connection.test.js, a task that brings its list in other_list.test.js.
//
// The functions are taken out of the page's script as text and run
// against stand-ins for the browser's two stores.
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
  const start = source.indexOf("  function " + name + "(");
  assert.notEqual(start, -1, name + " is in app.js");
  const end = source.indexOf("\n  }\n", start);
  assert.notEqual(end, -1, "the end of " + name + " is found");
  return source.slice(start, end + 5);
}

function lineOf(text) {
  const start = source.indexOf(text);
  assert.notEqual(start, -1, text + " is in app.js");
  return source.slice(start, source.indexOf("\n", start));
}

const LIST = "pytodo_chosen_list";
const VIEW = "pytodo_view_mode";
const LISTS = [
  { id: "home", name: "Home" },
  { id: "work", name: "Work" },
  { id: "garden", name: "Garden" },
];

// One of the browser's stores. `refuses` names what throws, as in a
// browser that keeps nothing for the page: "read", "write" or "all".
function store(kept, refuses) {
  kept = Object.assign({}, kept);
  const refused = (what) => {
    if (refuses === what || refuses === "all") {
      throw new Error("The operation is insecure.");
    }
  };
  return {
    kept: kept,
    getItem: (key) => {
      refused("read");
      return key in kept ? kept[key] : null;
    },
    setItem: (key, value) => {
      refused("write");
      kept[key] = String(value);
    },
    removeItem: (key) => {
      refused("write");
      delete kept[key];
    },
  };
}

// The page as far as its place goes. `tab` and `device` are what the
// two stores hold; `noTab` and `noDevice` make the browser refuse even
// to hand the store over.
function page(options) {
  const env = Object.assign({ tab: {}, device: {}, shown: [] }, options);
  env.tabStore = store(env.tab, env.tabRefuses);
  env.deviceStore = store(env.device, env.deviceRefuses);
  env.window = {
    get sessionStorage() {
      if (env.noTab) throw new Error("The operation is insecure.");
      return env.tabStore;
    },
    get localStorage() {
      if (env.noDevice) throw new Error("The operation is insecure.");
      return env.deviceStore;
    },
  };
  return new Function(
    "env",
    [
      "var window = env.window;",
      lineOf("var CHOSEN_LIST_KEY = "),
      lineOf("var VIEW_MODE_KEY = "),
      lineOf("var PLACE_STORES = "),
      functionText("placeKept"),
      functionText("keepPlace"),
      functionText("forgetChosenList"),
      "var currentListId = env.current === undefined ? null : env.current;",
      "var cachedLists = [], lastListsFingerprint = '';",
      "var fingerprint = JSON.stringify;",
      "var listPickerName = { textContent: '' };",
      "var listSheet = null;",
      // The header's title and the mark among the lists follow the
      // chosen list (wide_window.test.js). Here the window is narrow
      // and neither is on the page.
      "var wideWindow = { matches: false }, headerTitle = null, listSheetBody = null;",
      functionText("shownView"),
      functionText("showHeaderTitle"),
      functionText("markChosenList"),
      functionText("nameChosenList"),
      functionText("renderLists"),
      "function refreshCurrentList() { env.read = currentListId; return Promise.resolve(); }",
      functionText("chooseList"),
      "var viewMode = 'list';",
      "function setViewMode(mode) { viewMode = mode; env.shown.push(mode); }",
      functionText("chooseViewMode"),
      // A list is deleted: the server is asked, then the lists are read.
      "var confirm = function () { return true; };",
      "function withoutServer() { return false; }",
      "function getListUpdatedAt() { return undefined; }",
      "async function serverOnly(path, opts) { env.sent = opts.method + ' ' + path; if (env.refusesDelete) { var e = new Error('refused'); e.status = 500; throw e; } }",
      "function showToast(text) { env.toasts.push(text); }",
      "async function refreshLists() { cachedLists = env.listsAfter; renderLists(env.listsAfter); }",
      "function renderListSheetBody() {}",
      functionText("confirmDeleteList"),
      "return {",
      "  env: env,",
      "  remove: confirmDeleteList,",
      "  kept: placeKept, keep: keepPlace, forget: forgetChosenList,",
      "  draw: renderLists, choose: chooseList, view: chooseViewMode,",
      "  list: function () { return currentListId; },",
      "  listName: function () { return listPickerName.textContent; },",
      "};",
    ].join("\n"),
  )(env);
}

const tab = (made) => made.env.tabStore.kept;
const device = (made) => made.env.deviceStore.kept;

// ---------------------------------------------------------------------
// The two stores
// ---------------------------------------------------------------------

test("the tab's is read before the device's", () => {
  const made = page({ tab: { k: "tab" }, device: { k: "device" } });
  assert.equal(made.kept("k"), "tab");
});

test("the device's is read where the tab has none", () => {
  const made = page({ device: { k: "device" } });
  assert.equal(made.kept("k"), "device");
});

test("nothing kept is null", () => {
  assert.equal(page().kept("k"), null);
});

test("an empty text that is kept is the tab's own, and is read", () => {
  const made = page({ tab: { k: "" }, device: { k: "device" } });
  assert.equal(made.kept("k"), "");
});

test("what is kept goes to both stores", () => {
  const made = page();
  made.keep("k", "v");
  assert.deepEqual([tab(made), device(made)], [{ k: "v" }, { k: "v" }]);
});

test("for the tab only, the device's stays what it was", () => {
  const made = page({ device: { k: "chosen" } });
  made.keep("k", "shown", true);
  assert.deepEqual(
    [tab(made), device(made)],
    [{ k: "shown" }, { k: "chosen" }],
  );
});

for (const how of ["noTab", "tabRefuses"]) {
  test(
    "a tab's store the browser refuses (" + how + "): the device's serves",
    () => {
      const made = page({
        [how]: how === "noTab" ? true : "all",
        device: { k: "device" },
      });
      assert.equal(made.kept("k"), "device");
      made.keep("k", "new");
      assert.equal(device(made).k, "new");
      made.keep("k", "tab only", true);
      assert.equal(device(made).k, "new");
    },
  );
}

for (const how of ["noDevice", "deviceRefuses"]) {
  test(
    "a device's store the browser refuses (" + how + "): the tab's serves",
    () => {
      const made = page({ [how]: how === "noDevice" ? true : "all" });
      assert.equal(made.kept("k"), null);
      made.keep("k", "new");
      assert.equal(tab(made).k, "new");
      assert.equal(made.kept("k"), "new");
    },
  );
}

test("both stores refused: nothing is kept, and nothing fails", () => {
  const made = page({ noTab: true, noDevice: true });
  made.keep("k", "v");
  made.keep("k", "v", true);
  made.forget();
  assert.equal(made.kept("k"), null);
});

test("a store that is full takes nothing, and the other still does", () => {
  const made = page({ tabRefuses: "write" });
  made.keep("k", "v");
  assert.deepEqual([tab(made), device(made)], [{}, { k: "v" }]);
});

// ---------------------------------------------------------------------
// The list a page starts with
// ---------------------------------------------------------------------

test("a page loaded again shows the list the tab showed", () => {
  const made = page({ tab: { [LIST]: "garden" }, device: { [LIST]: "work" } });
  made.draw(LISTS);
  assert.equal(made.list(), "garden");
  assert.equal(made.listName(), "Garden");
  // The device's is another tab's choice, and stays.
  assert.equal(device(made)[LIST], "work");
});

test("a page opened anew shows the list last chosen on the device", () => {
  const made = page({ device: { [LIST]: "work" } });
  made.draw(LISTS);
  assert.equal(made.list(), "work");
  assert.equal(made.listName(), "Work");
});

test("and that list is the tab's own from then on", () => {
  const made = page({ device: { [LIST]: "work" } });
  made.draw(LISTS);
  assert.equal(tab(made)[LIST], "work");
  // Chosen elsewhere meanwhile: this tab, loaded again, is where it was.
  device(made)[LIST] = "garden";
  const again = page({ tab: tab(made), device: device(made) });
  again.draw(LISTS);
  assert.equal(again.list(), "work");
});

test("with nothing kept the first list is shown", () => {
  const made = page();
  made.draw(LISTS);
  assert.equal(made.list(), "home");
  assert.equal(made.listName(), "Home");
});

test("the first list is the tab's, and never the device's choice", () => {
  const made = page();
  made.draw(LISTS);
  assert.deepEqual([tab(made), device(made)], [{ [LIST]: "home" }, {}]);
});

test("a kept list that is not among them: the first is shown", () => {
  const made = page({ tab: { [LIST]: "gone" }, device: { [LIST]: "gone" } });
  made.draw(LISTS);
  assert.equal(made.list(), "home");
});

test("and what is kept stays: the lists can be an older stored copy", () => {
  const made = page({
    tab: { [LIST]: "garden" },
    device: { [LIST]: "garden" },
  });
  made.draw(LISTS.slice(0, 2));
  assert.equal(made.list(), "home");
  assert.deepEqual([tab(made)[LIST], device(made)[LIST]], ["garden", "garden"]);
});

test("the tab's list is the one looked for, whatever the device's is", () => {
  // Lists that are a stored copy forget nothing. Once the server's own
  // answer is without the tab's list, the tab's is forgotten and the
  // device's is the one kept (private_lists.test.js).
  const made = page({ tab: { [LIST]: "gone" }, device: { [LIST]: "work" } });
  made.draw(LISTS);
  assert.equal(made.list(), "home");
  assert.deepEqual([tab(made)[LIST], device(made)[LIST]], ["gone", "work"]);
});

test("a list that is chosen already is not changed by what is kept", () => {
  const made = page({ current: "work", tab: { [LIST]: "garden" } });
  made.draw(LISTS);
  assert.equal(made.list(), "work");
  assert.equal(made.listName(), "Work");
  assert.equal(tab(made)[LIST], "garden");
});

test("no lists: none is chosen and nothing is kept", () => {
  const made = page({ tab: { [LIST]: "garden" } });
  made.draw([]);
  assert.equal(made.list(), null);
  assert.equal(tab(made)[LIST], "garden");
});

test("stores the browser refuses: the first list, as before", () => {
  const made = page({ noTab: true, noDevice: true });
  made.draw(LISTS);
  assert.equal(made.list(), "home");
  assert.equal(made.listName(), "Home");
});

// ---------------------------------------------------------------------
// A list that is chosen
// ---------------------------------------------------------------------

test("a list the person chose is the tab's and the device's", async () => {
  const made = page({ current: "home" });
  await made.choose("garden");
  assert.equal(made.list(), "garden");
  assert.equal(made.env.read, "garden");
  assert.deepEqual([tab(made)[LIST], device(made)[LIST]], ["garden", "garden"]);
});

test("one that only came with an address is the tab's", async () => {
  const made = page({ current: "home", device: { [LIST]: "work" } });
  await made.choose("garden", true);
  assert.equal(made.list(), "garden");
  assert.deepEqual([tab(made)[LIST], device(made)[LIST]], ["garden", "work"]);
});

test("a list is chosen all the same where nothing can be kept", async () => {
  const made = page({ current: "home", noTab: true, noDevice: true });
  await made.choose("garden");
  assert.equal(made.list(), "garden");
  assert.equal(made.env.read, "garden");
});

// ---------------------------------------------------------------------
// Forgetting a list
// ---------------------------------------------------------------------

test("the chosen list is forgotten in both stores", () => {
  const made = page({
    tab: { [LIST]: "garden", [VIEW]: "board" },
    device: { [LIST]: "work", [VIEW]: "list" },
  });
  made.forget();
  // The kind of view is the person's, not the server's data.
  assert.deepEqual(
    [tab(made), device(made)],
    [{ [VIEW]: "board" }, { [VIEW]: "list" }],
  );
});

test("each store keeps a list that may stay, and loses one that may not", () => {
  const made = page({ tab: { [LIST]: "garden" }, device: { [LIST]: "work" } });
  made.forget((id) => id === "work");
  assert.deepEqual([tab(made), device(made)], [{}, { [LIST]: "work" }]);
});

test("a store that holds no list is not asked whether one may stay", () => {
  const made = page({ device: { [LIST]: "work" } });
  const asked = [];
  made.forget((id) => asked.push(id) && true);
  assert.deepEqual(asked, ["work"]);
});

const settled = () => new Promise((resolve) => setImmediate(resolve));
const both = { tab: { [LIST]: "garden" }, device: { [LIST]: "garden" } };

test("a list deleted here is forgotten at once, whatever lists are read next", async () => {
  // The lists that are read next can be a stored copy, with the
  // deleted list still in it.
  const made = page(
    Object.assign({ current: "garden", listsAfter: LISTS, toasts: [] }, both),
  );
  made.remove("garden", "Garden", 0);
  await settled();
  assert.equal(made.env.sent, "DELETE /lists/garden");
  assert.deepEqual(made.env.toasts, ["List deleted"]);
  assert.equal(made.list(), "home");
  assert.deepEqual([tab(made), device(made)], [{ [LIST]: "home" }, {}]);
});

test("another list deleted here: the kept list stays", async () => {
  const made = page(
    Object.assign(
      { current: "garden", listsAfter: [LISTS[0], LISTS[2]], toasts: [] },
      both,
    ),
  );
  made.remove("work", "Work", 0);
  await settled();
  assert.equal(made.list(), "garden");
  assert.deepEqual([tab(made)[LIST], device(made)[LIST]], ["garden", "garden"]);
});

test("a deletion the server refuses forgets nothing", async () => {
  const made = page(
    Object.assign(
      { current: "garden", refusesDelete: true, listsAfter: LISTS, toasts: [] },
      both,
    ),
  );
  made.remove("garden", "Garden", 0);
  await settled();
  assert.deepEqual(made.env.toasts, ["Failed to delete list"]);
  assert.equal(made.list(), "garden");
  assert.deepEqual([tab(made)[LIST], device(made)[LIST]], ["garden", "garden"]);
});

// ---------------------------------------------------------------------
// The kind of view
// ---------------------------------------------------------------------

test("a view the person chose is the tab's and the device's", () => {
  const made = page({
    tab: { [VIEW]: "list" },
    device: { [VIEW]: "calendar" },
  });
  made.view("board");
  assert.deepEqual(made.env.shown, ["board"]);
  assert.deepEqual([tab(made)[VIEW], device(made)[VIEW]], ["board", "board"]);
});

test("showing a view keeps nothing: only choosing one does", () => {
  const shows = functionText("setViewMode");
  assert.equal(shows.includes("keepPlace"), false);
  assert.equal(shows.includes("Storage"), false);
});

test("the page starts with the tab's view, else the device's, and makes it the tab's", () => {
  const start = source.indexOf(
    '  var viewMode = placeKept(VIEW_MODE_KEY) || "list";',
  );
  assert.notEqual(start, -1);
  const next = source.slice(start, start + 400);
  assert.ok(next.includes("  keepPlace(VIEW_MODE_KEY, viewMode, true);"));
});

test("the calendar's view likewise, once it is known to be a view", () => {
  const start = source.indexOf("  var calSubView = placeKept(CAL_VIEW_KEY);");
  assert.notEqual(start, -1);
  const next = source.slice(start, start + 300);
  const checked = next.indexOf('calSubView = "month";');
  const kept = next.indexOf("  keepPlace(CAL_VIEW_KEY, calSubView, true);");
  assert.ok(checked !== -1 && kept > checked);
});

test("the buttons and the key choose a view; the start of the page only shows one", () => {
  const chosen = source.split("chooseViewMode(").length - 1;
  // Its own definition, the three buttons' handler and the key's.
  assert.equal(chosen, 3);
  assert.ok(source.includes("      chooseViewMode(btn.dataset.view);"));
  assert.ok(source.includes("      chooseViewMode(modes[nextIdx]);"));
  assert.ok(source.includes("    setViewMode(viewMode);"));
});

test("no place is written to a store but through keepPlace", () => {
  for (const key of ["VIEW_MODE_KEY", "CAL_VIEW_KEY", "CHOSEN_LIST_KEY"]) {
    assert.equal(source.includes("Storage.setItem(" + key), false, key);
    assert.equal(source.includes("Storage.getItem(" + key), false, key);
  }
});
