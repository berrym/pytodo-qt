// A wide window has the bar at the side with the lists in it (#66):
// shownView, showHeaderTitle, markChosenList, nameChosenList,
// arrangePage, renderLists, focusedListControl, renderListSheetBody,
// startRenameList, _roomAboveBottomBar and showInstallBanner in
// src/pytodo_qt/web/static/app.js.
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

// A page of elements, as far as these functions use one: a tree, class
// names, attributes, events that rise to the parents, and the one
// element that has the keyboard's focus.
function makePage() {
  const page = { activeElement: null };

  function matches(el, selector) {
    assert.match(selector, /^\.[\w-]+$/, "a selector of one class");
    return el.classList.contains(selector.slice(1));
  }

  function below(el, found) {
    el.children.forEach((child) => {
      found.push(child);
      below(child, found);
    });
    return found;
  }

  page.createElement = function (tag) {
    const classes = [];
    const el = {
      tagName: tag.toUpperCase(),
      children: [],
      parentElement: null,
      attributes: {},
      dataset: {},
      listeners: {},
      hidden: false,
      textContent: "",
      value: "",
      shown: true,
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
      },
      setAttribute: (name, value) => {
        el.attributes[name] = String(value);
      },
      getAttribute: (name) =>
        name in el.attributes ? el.attributes[name] : null,
      removeAttribute: (name) => {
        delete el.attributes[name];
      },
      addEventListener: (type, run) => {
        (el.listeners[type] = el.listeners[type] || []).push(run);
      },
      appendChild: (child) => el.insertBefore(child, null),
      insertBefore: (child, before) => {
        if (child.parentElement) {
          const from = child.parentElement.children;
          from.splice(from.indexOf(child), 1);
        }
        child.parentElement = el;
        const at = before ? el.children.indexOf(before) : el.children.length;
        el.children.splice(at, 0, child);
        return child;
      },
      // Taken out of the page while it has the focus, an element loses
      // it, and browsers differ in whether they say so: here it is said.
      remove: () => {
        const had = page.activeElement === el;
        const from = el.parentElement.children;
        from.splice(from.indexOf(el), 1);
        el.parentElement = null;
        if (had) {
          page.activeElement = null;
          el.send("blur");
        }
      },
      contains: (other) => other === el || below(el, []).includes(other),
      closest: (selector) => {
        for (let at = el; at; at = at.parentElement) {
          if (matches(at, selector)) return at;
        }
        return null;
      },
      querySelectorAll: (selector) =>
        below(el, []).filter((child) => matches(child, selector)),
      querySelector: (selector) => el.querySelectorAll(selector)[0] || null,
      getElementsByClassName: (names) =>
        below(el, []).filter((child) =>
          names.split(" ").every((name) => child.classList.contains(name)),
        ),
      // A control that is not shown cannot take the focus: a list's
      // buttons at the side are shown once their row has it.
      focus: () => {
        if (el.shown) page.activeElement = el;
      },
      select: () => {},
      // The event rises from the element to the top unless stopped.
      // Returns whether it got there.
      send: (type, fields) => {
        let stopped = false;
        const event = Object.assign(
          {
            target: el,
            preventDefault: () => {},
            stopPropagation: () => {
              stopped = true;
            },
          },
          fields,
        );
        for (let at = el; at && !stopped; at = at.parentElement) {
          (at.listeners[type] || []).slice().forEach((run) => run(event));
        }
        return !stopped;
      },
    };
    Object.defineProperty(el, "className", {
      get: () => classes.join(" "),
      set: (text) => {
        classes.length = 0;
        text.split(" ").forEach((name) => name && classes.push(name));
      },
    });
    Object.defineProperty(el, "innerHTML", {
      get: () => "",
      set: () => {
        el.children.forEach((child) => {
          child.parentElement = null;
        });
        el.children.length = 0;
      },
    });
    Object.defineProperty(el, "firstChild", {
      get: () => el.children[0] || null,
    });
    return el;
  };
  return page;
}

const LISTS = [
  {
    id: "home",
    name: "Home",
    item_count: 13,
    completed_count: 0,
    overdue_count: 2,
  },
  {
    id: "work",
    name: "Work",
    item_count: 2,
    completed_count: 1,
    overdue_count: 0,
  },
  {
    id: "garden",
    name: "Garden",
    item_count: 0,
    completed_count: 0,
    overdue_count: 0,
  },
];

// options:
//   wide     the window is 1024 px wide or more
//   hash     the address, "#/" where none is given
//   state    what the address's entry in the history says of it
//   current  the chosen list, "home" where none is given
//   offline  the server cannot be reached
//   refuses  the status the server refuses a rename with
function page(options) {
  const env = Object.assign(
    { wide: false, hash: "#/", current: "home", calls: [], toasts: [] },
    options,
  );
  const dom = makePage();
  env.dom = dom;
  const make = (tag, className) => {
    const el = dom.createElement(tag);
    if (className) el.className = className;
    return el;
  };
  // The page as index.html has it: the bar last, the lists in their
  // sheet.
  env.container = make("div");
  env.header = env.container.appendChild(make("header"));
  env.sheet = env.container.appendChild(make("div", "sheet hidden"));
  env.sheetContent = env.sheet.appendChild(make("div", "sheet-content"));
  env.panel = env.sheetContent.appendChild(make("div"));
  env.body = env.panel.appendChild(make("div"));
  env.nav = env.container.appendChild(make("nav"));
  env.navLists = env.nav.appendChild(make("section", "nav-lists"));
  env.title = make("h1");
  env.picker = make("span");
  env.banner = make("div", "hidden");
  env.media = {
    "(display-mode: standalone)": false,
    "(hover: none) and (pointer: coarse)": false,
  };
  env.store = {};
  env.lists = JSON.parse(JSON.stringify(LISTS));
  return new Function(
    "env",
    [
      "var document = { createElement: function (tag) { return env.dom.createElement(tag); }, getElementById: function (id) { return id === 'bottom-nav' ? env.nav : null; } };",
      "Object.defineProperty(document, 'activeElement', { get: function () { return env.dom.activeElement; } });",
      "var window = { innerHeight: 900, matchMedia: function (query) { return { matches: env.media[query] }; } };",
      "var localStorage = { getItem: function (key) { return env.store[key] || null; } };",
      "var INSTALL_DISMISSED_KEY = 'pytodo_install_dismissed';",
      "var location = { get hash() { return env.hash; } };",
      "var history = { get state() { return env.state || null; } };",
      // The task sheet is arranged with the page (task_panel.test.js).
      "function arrangeDetailSheet() { env.calls.push('task sheet arranged'); }",
      "var wideWindow = { get matches() { return env.wide; } };",
      "var headerTitle = env.title, listPickerName = env.picker;",
      "var bottomNav = env.nav, navLists = env.navLists, listPanel = env.panel;",
      "var listSheet = env.sheet, listSheetBody = env.body;",
      "var installBanner = env.banner;",
      "var currentListId = env.current;",
      "var cachedLists = env.lists, lastListsFingerprint = '';",
      "var fingerprint = JSON.stringify;",
      "var listsDrawWaits = false;",
      "var CHOSEN_LIST_KEY = 'pytodo_chosen_list';",
      "function placeKept() { return null; }",
      "function keepPlace() {}",
      "function releaseFocusTrap(sheet) { env.calls.push('trap released'); }",
      "function createNeedsServerNote(text) { var note = document.createElement('p'); note.className = 'needs-server-note'; return note; }",
      "function needsServer() {}",
      "function navigateTo(view) { env.calls.push('to ' + view); env.hash = view === 'home' ? '#/' : '#/' + view; }",
      "function closeListSheet() { env.calls.push('sheet closed'); }",
      "function chooseList(id) { env.calls.push('chose ' + id); currentListId = id; markChosenList(); }",
      "function confirmDeleteList(id) { env.calls.push('delete ' + id); }",
      "function withoutServer() { if (env.offline) env.calls.push('no server'); return !!env.offline; }",
      "function getListUpdatedAt() { return undefined; }",
      "function showToast(text) { env.toasts.push(text); }",
      // The server renames the list, or refuses; the lists are read
      // again from it.
      "async function serverOnly(url, request) {",
      "  env.calls.push(request.method + ' ' + url + ' ' + request.body);",
      "  if (env.refuses) { var e = new Error('refused'); e.status = env.refuses; throw e; }",
      "  var id = url.split('/')[2];",
      "  env.lists = env.lists.map(function (lst) { return lst.id === id ? Object.assign({}, lst, { name: JSON.parse(request.body).name }) : lst; });",
      "}",
      "async function refreshLists() { env.calls.push('lists read'); renderLists(env.lists); }",
      functionText("getRoute"),
      functionText("shownView"),
      functionText("showHeaderTitle"),
      functionText("markChosenList"),
      functionText("nameChosenList"),
      functionText("arrangePage"),
      functionText("renderLists"),
      functionText("focusedListControl"),
      functionText("renderListSheetBody"),
      functionText("startRenameList"),
      functionText("_roomAboveBottomBar"),
      functionText("showInstallBanner"),
      "return {",
      "  env: env,",
      "  showHeaderTitle: showHeaderTitle,",
      "  markChosenList: markChosenList,",
      "  nameChosenList: nameChosenList,",
      "  arrangePage: arrangePage,",
      "  renderLists: renderLists,",
      "  draw: function () { renderListSheetBody(cachedLists); },",
      "  roomAbove: _roomAboveBottomBar,",
      "  showInstallBanner: showInstallBanner,",
      "  choose: function (id) { currentListId = id; },",
      "  chosen: function () { return currentListId; },",
      "  waits: function () { return listsDrawWaits; },",
      "};",
    ].join("\n"),
  )(env);
}

const rows = (p) => p.env.body.querySelectorAll(".list-row");
const rowOf = (p, id) => rows(p).find((row) => row.dataset.listId === id);
const nameOf = (p, id) => rowOf(p, id).querySelector(".list-row-name");
const marked = (p) =>
  rows(p)
    .filter((row) => row.classList.contains("active"))
    .map((row) => row.dataset.listId);
const current = (p) =>
  rows(p)
    .filter(
      (row) =>
        row.querySelector(".list-row-name").getAttribute("aria-current") ===
        "true",
    )
    .map((row) => row.dataset.listId);
const buttons = (p, id) => rowOf(p, id).querySelectorAll(".list-action-btn");
const field = (p) => p.env.body.querySelector(".list-rename-input");
const settled = () => new Promise((resolve) => setImmediate(resolve));

// -- the header's title --

test("a narrow window is named by the application on the home view", () => {
  const p = page({ wide: false });
  p.showHeaderTitle();
  assert.equal(p.env.title.textContent, "PyTodo-Qt");
});

test("a wide window is named by the chosen list on the home view", () => {
  const p = page({ wide: true, current: "work" });
  p.showHeaderTitle();
  assert.equal(p.env.title.textContent, "Work");
});

test("a task's address is the home view: the list names it", () => {
  const p = page({ wide: true, hash: "#/item/h1" });
  p.showHeaderTitle();
  assert.equal(p.env.title.textContent, "Home");
});

for (const [hash, title] of [
  ["#/search", "Search"],
  ["#/settings", "Settings"],
]) {
  for (const wide of [false, true]) {
    test(`${title} keeps its title in a ${wide ? "wide" : "narrow"} window`, () => {
      const p = page({ wide: wide, hash: hash });
      p.showHeaderTitle();
      assert.equal(p.env.title.textContent, title);
    });
  }
}

test("a wide window with no list chosen is named by the application", () => {
  const p = page({ wide: true, current: null });
  p.showHeaderTitle();
  assert.equal(p.env.title.textContent, "PyTodo-Qt");
});

test("a chosen list that is not among the lists does not name the window", () => {
  const p = page({ wide: true, current: "gone" });
  p.showHeaderTitle();
  assert.equal(p.env.title.textContent, "PyTodo-Qt");
});

test("naming the chosen list sets the list button, the title and the mark", () => {
  const p = page({ wide: true, current: "home" });
  p.draw();
  p.choose("work");
  p.nameChosenList("Work");
  assert.equal(p.env.picker.textContent, "Work");
  assert.equal(p.env.title.textContent, "Work");
  assert.deepEqual(marked(p), ["work"]);
});

// -- the mark among the lists --

test("the chosen list is marked, and says so to a screen reader", () => {
  const p = page({ wide: true, current: "work" });
  p.draw();
  assert.deepEqual(marked(p), ["work"]);
  assert.deepEqual(current(p), ["work"]);
});

test("the mark moves with the chosen list and leaves the list it was on", () => {
  const p = page({ wide: true, current: "work" });
  p.draw();
  p.choose("garden");
  p.markChosenList();
  assert.deepEqual(marked(p), ["garden"]);
  assert.deepEqual(current(p), ["garden"]);
});

for (const hash of ["#/search", "#/settings"]) {
  test(`in a wide window no list is marked beside ${hash}`, () => {
    const p = page({ wide: true, hash: hash });
    p.draw();
    assert.deepEqual(marked(p), []);
    assert.deepEqual(current(p), []);
  });

  test(`in a narrow window the chosen list is marked whatever the view (${hash})`, () => {
    const p = page({ wide: false, hash: hash });
    p.draw();
    assert.deepEqual(marked(p), ["home"]);
  });
}

test("with a task open the list is still marked", () => {
  const p = page({ wide: true, hash: "#/item/h1" });
  p.draw();
  assert.deepEqual(marked(p), ["home"]);
});

// -- where the lists and the bar are --

test("in a wide window the lists are in the bar and the bar is first", () => {
  const p = page({ wide: true });
  p.arrangePage();
  assert.equal(p.env.panel.parentElement, p.env.navLists);
  assert.equal(p.env.container.children[0], p.env.nav);
  assert.equal(rows(p).length, 3, "and they are drawn");
  assert.equal(p.env.title.textContent, "Home");
  assert.ok(p.env.calls.includes("task sheet arranged"));
});

test("in a narrow window the lists are in their sheet and the bar is last", () => {
  const p = page({ wide: true });
  p.arrangePage();
  p.env.wide = false;
  p.env.calls.length = 0;
  p.arrangePage();
  assert.ok(p.env.calls.includes("task sheet arranged"));
  assert.equal(p.env.panel.parentElement, p.env.sheetContent);
  const all = p.env.container.children;
  assert.equal(all[all.length - 1], p.env.nav);
  assert.equal(p.env.title.textContent, "PyTodo-Qt");
});

test("a narrow window from the start is left as the page has it", () => {
  const p = page({ wide: false });
  const before = p.env.container.children.slice();
  p.arrangePage();
  assert.deepEqual(p.env.container.children, before);
  assert.equal(p.env.panel.parentElement, p.env.sheetContent);
  assert.equal(rows(p).length, 0, "the lists are drawn when the sheet opens");
});

test("made wide with the sheet open, the sheet is gone and lets the focus go", () => {
  const p = page({ wide: false });
  p.env.sheet.classList.remove("hidden");
  p.env.sheet.classList.add("closing");
  p.env.wide = true;
  p.arrangePage();
  assert.ok(p.env.sheet.classList.contains("hidden"));
  assert.ok(!p.env.sheet.classList.contains("closing"));
  assert.ok(p.env.calls.includes("trap released"));
});

test("a page without the bar's parts is left alone", () => {
  const p = page({ wide: true });
  const text = functionText("arrangePage");
  assert.match(
    text,
    /if \(!bottomNav \|\| !navLists \|\| !listPanel \|\| !listSheet\) return;/,
  );
  p.arrangePage();
});

// -- when the lists are drawn --

test("in a wide window lists that changed are drawn with the sheet shut", () => {
  const p = page({ wide: true });
  p.renderLists(p.env.lists);
  assert.equal(rows(p).length, 3);
});

test("in a narrow window they are drawn only while the sheet is open", () => {
  const p = page({ wide: false });
  p.renderLists(p.env.lists);
  assert.equal(rows(p).length, 0);
  p.env.sheet.classList.remove("hidden");
  p.renderLists(p.env.lists.concat([{ id: "new", name: "New" }]));
  assert.equal(rows(p).length, 4);
});

test("a list renamed elsewhere renames the wide window's title", () => {
  const p = page({ wide: true });
  p.renderLists(p.env.lists);
  const renamed = p.env.lists.map((lst) =>
    lst.id === "home" ? Object.assign({}, lst, { name: "House" }) : lst,
  );
  p.env.lists.splice(0, 3, ...renamed);
  p.renderLists(renamed);
  assert.equal(p.env.title.textContent, "House");
  assert.equal(p.env.picker.textContent, "House");
});

// -- a list's row --

test("a list's name is a button of its own, for the keyboard", () => {
  const p = page({ wide: true });
  p.draw();
  const name = nameOf(p, "work");
  assert.equal(name.tagName, "BUTTON");
  assert.equal(name.type, "button");
  assert.equal(name.textContent, "Work");
});

test("the counts stay text beside the name, not inside the button", () => {
  const p = page({ wide: true });
  p.draw();
  const stats = rowOf(p, "home").querySelector(".list-row-stats");
  assert.equal(stats.textContent, "0/13 done (0%) \u00B7 2 overdue");
  assert.equal(stats.parentElement, nameOf(p, "home").parentElement);
});

test("a list's buttons say which list they rename and delete", () => {
  const p = page({ wide: true });
  p.draw();
  const [rename, remove] = buttons(p, "garden");
  assert.equal(rename.getAttribute("aria-label"), "Rename Garden");
  assert.equal(remove.getAttribute("aria-label"), "Delete Garden");
});

test("the name pressed in a narrow window closes the sheet and shows the list", () => {
  const p = page({ wide: false });
  p.draw();
  nameOf(p, "work").send("click");
  assert.deepEqual(p.env.calls, ["sheet closed", "chose work"]);
});

test("the name pressed in a wide window shows the list and closes nothing", () => {
  const p = page({ wide: true });
  p.draw();
  nameOf(p, "work").send("click");
  assert.deepEqual(p.env.calls, ["to home", "chose work"]);
  assert.deepEqual(marked(p), ["work"]);
});

test("the chosen list pressed again leaves an open task open", () => {
  const p = page({ wide: true, hash: "#/item/h1" });
  p.draw();
  nameOf(p, "home").send("click");
  assert.deepEqual(p.env.calls, ["chose home"]);
  assert.equal(p.env.hash, "#/item/h1");
});

test("another list pressed leaves the task that is open", () => {
  const p = page({ wide: true, hash: "#/item/h1" });
  p.draw();
  nameOf(p, "work").send("click");
  assert.deepEqual(p.env.calls, ["to home", "chose work"]);
  assert.equal(p.env.hash, "#/");
});

test("a task open beside the results of a search: the view is the search", () => {
  // Title and marks are the search's, and the chosen list pressed leads
  // to its tasks. In a narrow window the task lies over the tasks.
  const beside = { hash: "#/item/h1", state: { over: "search" } };
  const p = page(Object.assign({ wide: true }, beside));
  p.draw();
  p.showHeaderTitle();
  assert.equal(p.env.title.textContent, "Search");
  assert.deepEqual(marked(p), []);
  nameOf(p, "home").send("click");
  assert.deepEqual(p.env.calls, ["to home", "chose home"]);

  const narrow = page(beside);
  narrow.draw();
  assert.deepEqual(marked(narrow), ["home"]);
});

test("a click on the counts shows the list as one on the name does", () => {
  const p = page({ wide: true });
  p.draw();
  rowOf(p, "work").querySelector(".list-row-stats").send("click");
  assert.deepEqual(p.env.calls, ["to home", "chose work"]);
});

for (const view of ["search", "settings"]) {
  test(`a list chosen beside ${view} in a wide window leads back to the tasks`, () => {
    const p = page({ wide: true, hash: "#/" + view });
    p.draw();
    nameOf(p, "garden").send("click");
    assert.deepEqual(p.env.calls, ["to home", "chose garden"]);
    assert.deepEqual(marked(p), ["garden"]);
  });
}

test("a list's Delete button does not also show the list", () => {
  const p = page({ wide: true });
  p.draw();
  buttons(p, "work")[1].send("click");
  assert.deepEqual(p.env.calls, ["delete work"]);
});

// -- the keyboard's focus across a drawing --

test("the lists drawn again leave the focus on the same list's name", () => {
  const p = page({ wide: true });
  p.draw();
  nameOf(p, "work").focus();
  p.draw();
  assert.equal(p.env.dom.activeElement, nameOf(p, "work"));
});

test("and on the same button of the same list", () => {
  const p = page({ wide: true });
  p.draw();
  buttons(p, "garden")[1].focus();
  p.draw();
  assert.equal(p.env.dom.activeElement, buttons(p, "garden")[1]);
});

test("a button that is shown only once its row has the focus takes it then", () => {
  const p = page({ wide: true });
  p.draw();
  buttons(p, "work")[0].focus();
  // At the side the new row's buttons are not shown until the row has
  // the focus: the name takes it first.
  const order = [];
  const made = p.env.dom.createElement;
  p.env.dom.createElement = function (tag) {
    const el = made(tag);
    const focus = el.focus;
    el.focus = () => {
      order.push(el.className);
      focus();
    };
    return el;
  };
  p.draw();
  assert.deepEqual(order, ["list-row-name", "list-action-btn"]);
  assert.equal(p.env.dom.activeElement, buttons(p, "work")[0]);
});

test("the focus elsewhere on the page is not taken by a drawing", () => {
  const p = page({ wide: true });
  p.draw();
  p.env.header.focus();
  p.draw();
  assert.equal(p.env.dom.activeElement, p.env.header);
});

test("a list that went while it had the focus takes none with it", () => {
  const p = page({ wide: true });
  p.draw();
  nameOf(p, "garden").focus();
  p.env.lists.pop();
  p.draw();
  assert.equal(rows(p).length, 2);
});

// -- renaming a list --

function renaming(options, id) {
  const p = page(Object.assign({ wide: true }, options));
  p.draw();
  buttons(p, id || "work")[0].send("click");
  return p;
}

test("Rename puts a field in the name's place, not inside the name", () => {
  const p = renaming();
  const name = nameOf(p, "work");
  assert.equal(field(p).value, "Work");
  assert.equal(p.env.dom.activeElement, field(p));
  assert.equal(name.hidden, true);
  assert.equal(field(p).parentElement, name.parentElement);
  assert.equal(name.children.length, 0);
  assert.deepEqual(p.env.calls, [], "and the list is not chosen by it");
});

test("the field is named for a screen reader", () => {
  const p = renaming();
  assert.equal(field(p).getAttribute("aria-label"), "New name for Work");
});

test("Enter renames the list once and the name has the focus again", async () => {
  const p = renaming();
  field(p).value = "  Office ";
  field(p).send("keydown", { key: "Enter" });
  await settled();
  assert.deepEqual(p.env.calls, [
    'PUT /lists/work {"name":"Office"}',
    "lists read",
  ]);
  assert.deepEqual(p.env.toasts, ["List renamed"]);
  assert.equal(field(p), null);
  assert.equal(nameOf(p, "work").textContent, "Office");
  assert.equal(p.env.dom.activeElement, nameOf(p, "work"));
});

test("the new name is on screen while the server is asked", () => {
  const p = renaming();
  const name = nameOf(p, "work");
  field(p).value = "Office";
  field(p).send("keydown", { key: "Enter" });
  assert.equal(name.textContent, "Office");
  assert.equal(name.hidden, false);
});

test("the focus going elsewhere renames too, and is left where it went", async () => {
  const p = renaming();
  const input = field(p);
  input.value = "Office";
  p.env.header.focus();
  input.send("blur");
  await settled();
  assert.deepEqual(p.env.calls, [
    'PUT /lists/work {"name":"Office"}',
    "lists read",
  ]);
  assert.equal(p.env.dom.activeElement, p.env.header);
});

test("Escape leaves the name as it was, whatever was typed", async () => {
  const p = renaming();
  field(p).value = "Typed and not wanted";
  // One thing for each press: the page does not see this one, which
  // closed the sheet or the open task as well. Other keys go on.
  assert.equal(field(p).send("keydown", { key: "a" }), true);
  assert.equal(field(p).send("keydown", { key: "Escape" }), false);
  await settled();
  assert.deepEqual(p.env.calls, []);
  assert.equal(field(p), null);
  assert.equal(nameOf(p, "work").textContent, "Work");
  assert.equal(nameOf(p, "work").hidden, false);
  assert.equal(p.env.dom.activeElement, nameOf(p, "work"));
});

for (const [what, typed] of [
  ["the same name", "Work"],
  ["the same name with spaces around it", "  Work  "],
  ["no name", "   "],
]) {
  test(`${what} asks the server nothing`, async () => {
    const p = renaming();
    field(p).value = typed;
    field(p).send("keydown", { key: "Enter" });
    await settled();
    assert.deepEqual(p.env.calls, []);
    assert.equal(nameOf(p, "work").textContent, "Work");
  });
}

test("without the server the name stays and nothing is sent", async () => {
  const p = renaming({ offline: true });
  field(p).value = "Office";
  field(p).send("keydown", { key: "Enter" });
  await settled();
  assert.deepEqual(p.env.calls, ["no server"]);
  assert.equal(nameOf(p, "work").textContent, "Work");
});

test("a rename the server refuses puts the old name back and says so", async () => {
  const p = renaming({ refuses: 500 });
  field(p).value = "Office";
  field(p).send("keydown", { key: "Enter" });
  await settled();
  assert.deepEqual(p.env.toasts, ["Failed to rename list"]);
  assert.equal(nameOf(p, "work").textContent, "Work");
});

test("a list changed elsewhere meanwhile is read again", async () => {
  const p = renaming({ refuses: 409 });
  field(p).value = "Office";
  field(p).send("keydown", { key: "Enter" });
  await settled();
  assert.deepEqual(p.env.toasts, ["List was modified \u2014 refreshing"]);
  assert.equal(p.env.calls[p.env.calls.length - 1], "lists read");
  assert.equal(nameOf(p, "work").textContent, "Work");
});

test("a click in the field chooses no list", () => {
  const p = renaming();
  field(p).send("click");
  assert.deepEqual(p.env.calls, []);
  assert.ok(field(p));
});

test("lists that change while a name is typed are not drawn over it", () => {
  const p = renaming();
  const input = field(p);
  input.value = "Half typed";
  p.env.lists.push({ id: "new", name: "Made elsewhere" });
  p.renderLists(p.env.lists);
  assert.equal(field(p), input);
  assert.equal(input.value, "Half typed");
  assert.equal(p.env.dom.activeElement, input);
  assert.equal(rows(p).length, 3);
  assert.equal(p.waits(), true);
});

test("they are drawn once the name field is left", () => {
  const p = renaming();
  p.env.lists.push({ id: "new", name: "Made elsewhere" });
  p.renderLists(p.env.lists);
  field(p).send("keydown", { key: "Escape" });
  assert.equal(rows(p).length, 4);
  assert.equal(p.waits(), false);
  assert.equal(nameOf(p, "work").textContent, "Work");
  assert.equal(p.env.dom.activeElement, nameOf(p, "work"));
});

// -- the calendar's room --

test("in a narrow window the calendar has the room down to the bar", () => {
  const p = page({ wide: false });
  p.env.nav.getBoundingClientRect = () => ({ top: 844 });
  const el = { getBoundingClientRect: () => ({ top: 100 }) };
  assert.equal(p.roomAbove(el), 844 - 100 - 8);
});

test("in a wide window, where the bar is at the side, down to the window's end", () => {
  const p = page({ wide: true });
  p.env.nav.getBoundingClientRect = () => ({ top: 0 });
  const el = { getBoundingClientRect: () => ({ top: 100 }) };
  assert.equal(p.roomAbove(el), 900 - 100 - 8);
});

// -- a list made --

// The Create button's own listener, run once in a window of either width.
async function listMade(wide) {
  const start = 'listCreateBtn.addEventListener("click", async function () {';
  const from = source.indexOf(start);
  assert.notEqual(from, -1, "the button's listener is in app.js");
  const env = { wide: wide, calls: [] };
  const press = new Function(
    "env",
    [
      "var press, currentListId = 'home', cachedLists = [], CHOSEN_LIST_KEY = 'chosen';",
      "var wideWindow = { matches: env.wide };",
      "var listCreateInput = { value: ' Trips ' };",
      "var listCreateBtn = { addEventListener: function (type, run) { press = run; } };",
      "async function serverOnly() { return { id: 'trips' }; }",
      "function showToast() {}",
      "function keepPlace(key, id) { env.calls.push('kept ' + id); }",
      "async function refreshLists() {}",
      "function nameChosenList(name) { env.calls.push('named ' + name); }",
      "function renderListSheetBody() {}",
      "function navigateTo(view) { env.calls.push('to ' + view); }",
      "function refreshCurrentList() { env.calls.push('read ' + currentListId); }",
      source.slice(from, source.indexOf("\n    });\n", from) + 9),
      "return press;",
    ].join("\n"),
  )(env);
  await press();
  return env.calls;
}

test("a list made in a wide window is shown, whatever was open beside it", async () => {
  assert.deepEqual(await listMade(true), [
    "kept trips",
    "named Trips",
    "to home",
    "read trips",
  ]);
});

test("in a narrow window the sheet the list was made in stays", async () => {
  assert.deepEqual(await listMade(false), [
    "kept trips",
    "named Trips",
    "read trips",
  ]);
});

// -- the install banner --

function banner(media, store) {
  const p = page({});
  Object.assign(p.env.media, media);
  Object.assign(p.env.store, store);
  p.showInstallBanner();
  return !p.env.banner.classList.contains("hidden");
}

const TOUCH = { "(hover: none) and (pointer: coarse)": true };

test("the install banner is shown on a screen that is touched", () => {
  assert.equal(banner(TOUCH), true);
});

test("and not in a browser with a pointer", () => {
  assert.equal(banner({}), false);
});

test("nor once installed, nor once dismissed", () => {
  assert.equal(
    banner(Object.assign({ "(display-mode: standalone)": true }, TOUCH)),
    false,
  );
  assert.equal(banner(TOUCH, { pytodo_install_dismissed: "1" }), false);
});
