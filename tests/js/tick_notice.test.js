// The notice of a tick and its Undo (#132): what it says of where the
// task went, and what the Undo takes back (onToggle, tickByMove,
// placeOfTick, sayTicked and undoTick in
// src/pytodo_qt/web/static/app.js).
// Run by tests/test_web_pwa.py with `node --test`.
//
// The functions are taken out of the page's script as text and run
// against stand-ins: a list drawn as rows of ids, a queue, and a server
// that keeps the tasks.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const STATIC = path.join(
  __dirname,
  "..",
  "..",
  "src",
  "pytodo_qt",
  "web",
  "static",
);
const QueueRules = require(path.join(STATIC, "offline-queue.js"));
// Lines end in a line feed here whatever the checkout gave them.
const source = fs
  .readFileSync(path.join(STATIC, "app.js"), "utf8")
  .replace(/\r\n/g, "\n");

function functionText(name) {
  let start = source.indexOf("  function " + name + "(");
  if (start === -1) start = source.indexOf("  async function " + name + "(");
  assert.notEqual(start, -1, name + " is in app.js");
  const end = source.indexOf("\n  }\n", start);
  assert.notEqual(end, -1, "the end of " + name + " is found");
  return source.slice(start, end + 5);
}

const id = (letter) => letter.repeat(8) + "-1111-1111-1111-111111111111";
const [A, B, C] = ["a", "b", "c"].map(id);
const COLUMNS = ["To Do", "Review", "Done"];

const task = (itemId, reminder, fields) =>
  Object.assign(
    {
      id: itemId,
      reminder: reminder,
      complete: false,
      board_column: "To Do",
      parent_id: null,
      updated_at: 5,
    },
    fields,
  );

// options:
//   tasks      those of the chosen list, "Home", as the server has them
//   found      tasks the search found in other lists
//   view       "home" or "search"; mode: "list", "board" or "calendar"
//   folded     the tasks whose subtasks are folded away
//   connected  false while the server is away
//   answer     what the server says to the Undo: an error to throw
function page(options) {
  const env = Object.assign(
    {
      tasks: [],
      found: {},
      view: "home",
      mode: "list",
      connected: true,
      queue: [],
      notices: [],
      calls: [],
      time: 100,
      ids: 0,
      edits: {},
      folded: {},
    },
    options,
  );
  env.QueueRules = QueueRules;
  return new Function(
    "env",
    [
      "var QueueRules = env.QueueRules;",
      "var cachedItems = env.tasks.slice(), foundTasks = env.found;",
      "var cachedLists = [{ id: 'home', name: 'Home' }, { id: 'work', name: 'Work' }];",
      "var currentListId = 'home';",
      "var cachedBoardData = { board_columns: " +
        JSON.stringify(COLUMNS) +
        " };",
      "var viewMode = env.mode, serverConnected = env.connected;",
      "var replayRunning = false, pendingItemFields = env.edits;",
      "function shownView() { return env.view; }",
      // Finished tasks sort to the end, as in the page.
      "function sortItems(items) { return items.filter(function (it) { return !it.complete; }).concat(items.filter(function (it) { return it.complete; })); }",
      "var collapsedParents = env.folded;",
      functionText("tasksInOrder"),
      "function newItemId() { env.ids += 1; return 'made-' + env.ids; }",
      "function getItemUpdatedAt() { return 5; }",
      "function getOfflineQueue() { return env.queue.slice(); }",
      "function saveOfflineQueue(queue) { env.queue = queue; show(); }",
      "function show() { cachedItems = QueueRules.withQueuedChanges(env.tasks, env.queue, " +
        JSON.stringify(COLUMNS) +
        "); }",
      "function waitingChanges() { return QueueRules.waitingOf(env.queue); }",
      "function pushOfflineUndo() { env.calls.push('a step for the toolbar'); }",
      "function fetchUndoState() { env.calls.push('undo state'); }",
      "function withQueueLock(run) { return run(); }",
      "async function changesAreKept() { env.calls.push('edits kept'); pendingItemFields = {}; }",
      "async function refreshCurrentList() { env.calls.push('list read'); if (env.meanwhile) env.meanwhile(); show(); }",
      // Applied at once, or queued.
      "async function sendOrQueue(path, opts, step) {",
      "  env.sent = { path: path, body: JSON.parse(opts.body), apart: step.apart };",
      "  if (env.outcome) return env.outcome;",
      "  var before = getOfflineQueue();",
      "  var change = { path: path, opts: opts, timestamp: (env.time += 1), waiting: true };",
      "  var after = QueueRules.withChange(before, change);",
      "  step.changeId = env.sent.body.change_id;",
      "  if (serverConnected) {",
      "    env.tasks = QueueRules.withQueuedChanges(env.tasks, [change], " +
        JSON.stringify(COLUMNS) +
        ");",
      "    return 'sent';",
      "  }",
      "  saveOfflineQueue(after);",
      "  step.before = before; step.after = after;",
      "  return 'queued';",
      "}",
      "async function serverOnly(path, opts) {",
      "  env.calls.push(opts.method + ' ' + path + ' ' + opts.body);",
      "  if (env.answer) throw env.answer;",
      "  env.tasks = env.undone;",
      "}",
      "function showToast(message, undo) { var notice = { message: message, undo: undo || null, remove: function () { env.notices = env.notices.filter(function (one) { return one !== notice; }); } }; env.notices.push(notice); return notice; }",
      functionText("columnsFor"),
      functionText("onToggle"),
      "var TICK_NAME_LIMIT = " +
        /var TICK_NAME_LIMIT = (\d+);/.exec(source)[1] +
        ";",
      "var tickNotice = null;",
      ...[
        "shortName",
        "knownTask",
        "rowsAbove",
        "rowMoved",
        "tickFrom",
        "tickByMove",
        "placeOfTick",
        "showTickNotice",
        "sayTicked",
        "undoTick",
        "takeBackQueuedStep",
        "queueRunOver",
        "moveToColumn",
      ].map(functionText),
      "function taskOnScreen() { return null; }",
      "var lastWasKey = false;",
      "return {",
      "  env: env, tick: onToggle, move: moveToColumn, tickByMove: tickByMove,",
      "  choose: function (listId) { currentListId = listId; cachedItems = []; env.tasks = []; },",
      "  found: function () { serverConnected = true; },",
      "};",
    ].join("\n"),
  )(env);
}

const said = (made) => made.env.notices.map((notice) => notice.message);

// Presses Undo on the notice, and lets it finish.
async function undo(made) {
  assert.equal(made.env.notices.length, 1);
  made.env.notices[0].undo();
  for (let turn = 0; turn < 10; turn++) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

const TWO = () => [task(A, "check snooze"), task(B, "water plants")];

// --- What the notice says ---

test("the place is not read from the rows on screen, which wait for a press to end", () => {
  assert.doesNotMatch(
    functionText("rowsAbove"),
    /itemsContainer|querySelector/,
  );
  assert.match(functionText("renderItems"), /tasksInOrder\(items/);
});

test("a subtask moves among those of its task, and not while they are folded away", async () => {
  const tasks = () => [
    task(A, "pack"),
    task(B, "passport", { parent_id: A }),
    task(C, "chargers", { parent_id: A }),
  ];
  const open = page({ tasks: tasks() });
  await open.tick(B);
  assert.deepEqual(said(open), [
    'Done: "passport" \u2014 moved to the finished tasks',
  ]);
  const folded = page({ tasks: tasks(), folded: { [A]: true } });
  await folded.tick(B);
  assert.deepEqual(said(folded), ['Done: "passport"']);
});

test("a task ticked in the list went to the finished tasks", async () => {
  const made = page({ tasks: TWO() });
  await made.tick(A);
  assert.deepEqual(said(made), [
    'Done: "check snooze" \u2014 moved to the finished tasks',
  ]);
  assert.notEqual(made.env.notices[0].undo, null);
});

test("a task unticked in the list went back to the open tasks", async () => {
  const made = page({
    tasks: [
      task(B, "water plants"),
      task(C, "sweep", { complete: true }),
      task(A, "check snooze", { complete: true }),
    ],
  });
  await made.tick(A);
  assert.deepEqual(said(made), [
    'Not done: "check snooze" \u2014 moved back to the open tasks',
  ]);
});

test("a task whose row stays where it is: no place is said", async () => {
  const made = page({ tasks: TWO() });
  await made.tick(B);
  assert.deepEqual(said(made), ['Done: "water plants"']);
});

test("rows that come and go by a change made elsewhere are no move", async () => {
  const made = page({ tasks: TWO() });
  made.env.meanwhile = () => {
    made.env.tasks = [task(C, "new one"), made.env.tasks[1]];
  };
  await made.tick(B);
  assert.deepEqual(said(made), ['Done: "water plants"']);
});

test("on the board the column is named, for a task and not for a subtask", async () => {
  const made = page({
    mode: "board",
    tasks: [task(A, "check snooze"), task(B, "part", { parent_id: A })],
  });
  await made.tick(A);
  assert.deepEqual(said(made), ['Done: "check snooze" \u2014 moved to "Done"']);
  await made.tick(B);
  assert.deepEqual(said(made), ['Done: "part"']);
});

test("in the calendar and in the search no place is said", async () => {
  for (const shown of [{ mode: "calendar" }, { view: "search" }]) {
    const made = page(Object.assign({ tasks: TWO() }, shown));
    await made.tick(A);
    assert.deepEqual(said(made), ['Done: "check snooze"']);
  }
});

test("a task the search found in another list: its list is named", async () => {
  const made = page({
    view: "search",
    tasks: TWO(),
    found: {
      [C]: {
        item: task(C, "write report"),
        listId: "work",
        listName: "Work",
        columns: COLUMNS,
      },
    },
  });
  await made.tick(C);
  assert.deepEqual(said(made), ['Done: "write report" \u2014 in "Work"']);
});

test("a repeating task that is open again by now is not said to be among the finished", async () => {
  const made = page({ tasks: TWO() });
  made.env.meanwhile = () => {
    made.env.tasks = [task(B, "water plants"), task(A, "check snooze")];
  };
  await made.tick(A);
  assert.deepEqual(said(made), ['Done: "check snooze"']);
});

test("a long name is cut at 40 characters, as on the desktop", async () => {
  const made = page({
    tasks: [task(A, "x".repeat(30) + "  " + "y".repeat(30))],
  });
  await made.tick(A);
  const name = /"(.*)"/.exec(said(made)[0])[1];
  assert.equal(name, "x".repeat(30) + " " + "y".repeat(8) + "\u2026");
  assert.equal(name.length, 40);
});

test("a second tick's notice takes the place of the first's, and of no other notice", async () => {
  const made = page({ tasks: TWO() });
  made.env.notices.push({ message: "deleted" });
  await made.tick(A);
  await made.tick(B);
  // Both are done now, and B stands before A no more than it did.
  assert.equal(said(made).length, 2);
  assert.equal(said(made)[0], "deleted");
  assert.match(said(made)[1], /^Done: "water plants"/);
});

test("a tick that was not kept has no notice of its own", async () => {
  for (const outcome of ["conflict", "refused"]) {
    const made = page({ tasks: TWO(), outcome: outcome });
    await made.tick(A);
    assert.deepEqual(said(made), []);
  }
});

// --- Moves ---

test("a move into the last column ticks, one out of it unticks, others do neither", () => {
  const made = page({
    tasks: [
      task(A, "open"),
      task(B, "done", { complete: true, board_column: "Done" }),
      // Ticked before its list had columns.
      task(C, "odd", { complete: true, board_column: "Review" }),
    ],
  });
  const done = (itemId, column) => {
    const tick = made.tickByMove(itemId, column);
    return tick && tick.done;
  };
  assert.equal(done(A, "Done"), true);
  assert.equal(done(A, "Review"), null);
  assert.equal(done(B, "Review"), false);
  assert.equal(done(B, "Done"), null);
  assert.equal(done(C, "Done"), null);
  assert.equal(done(C, "To Do"), null);
});

test("a move that ticks has the tick's notice in place of Moved to", async () => {
  const made = page({ tasks: TWO() });
  await made.move(A, "Done");
  assert.deepEqual(said(made), ['Done: "check snooze" \u2014 moved to "Done"']);
  assert.equal(made.env.sent.body.change_id, "made-1");
  assert.equal(made.env.sent.apart, true);
  const plain = page({ tasks: TWO() });
  await plain.move(A, "Review");
  assert.equal(plain.env.sent.apart, false);
  assert.deepEqual(said(plain), ["Moved to Review"]);
});

test("without the server a move that ticks is said as well", async () => {
  const made = page({ tasks: TWO(), connected: false });
  await made.move(A, "Done");
  assert.deepEqual(said(made), [
    'Done: "check snooze" \u2014 moved to "Done" (offline)',
  ]);
});

// --- Undo ---

test("Undo names the tick to the server, by the id the tick was sent with", async () => {
  const made = page({ tasks: TWO(), undone: TWO() });
  await made.tick(A);
  assert.equal(made.env.sent.body.change_id, "made-1");
  await undo(made);
  assert.ok(
    made.env.calls.includes(
      "PATCH /items/" + A + '/undo-tick {"change_id":"made-1"}',
    ),
  );
  assert.deepEqual(said(made), [
    'Not done: "check snooze" \u2014 moved back to the open tasks',
  ]);
  // The tick that was taken back has no Undo of its own.
  assert.equal(made.env.notices[0].undo, null);
  assert.ok(made.env.calls.includes("undo state"));
});

test("Undo on the board names the column the task came back to", async () => {
  const was = () => [task(A, "check snooze", { board_column: "Review" })];
  const made = page({ mode: "board", tasks: was(), undone: was() });
  await made.tick(A);
  await undo(made);
  assert.deepEqual(said(made), [
    'Not done: "check snooze" \u2014 moved to "Review"',
  ]);
});

test("Undo after another list was chosen names the task's list", async () => {
  const made = page({ tasks: TWO(), undone: [] });
  await made.tick(A);
  made.choose("work");
  await undo(made);
  assert.deepEqual(said(made), ['Not done: "check snooze" \u2014 in "Home"']);
});

test("a task changed since is not undone, and that is said", async () => {
  const made = page({ tasks: TWO(), answer: { status: 409 } });
  await made.tick(A);
  await undo(made);
  assert.deepEqual(said(made), [
    '"check snooze" was changed since \u2014 not undone',
  ]);
});

test("what the server says to an Undo it does not make", async () => {
  for (const [answer, message] of [
    [{ status: 404 }, "Nothing to undo"],
    [{ status: 500 }, '"check snooze" not undone'],
  ]) {
    const made = page({ tasks: TWO(), answer: answer });
    await made.tick(A);
    await undo(made);
    assert.deepEqual(said(made), [message]);
  }
});

test("an edit in the task sheet goes before the Undo", async () => {
  const made = page({ tasks: TWO(), undone: TWO(), edits: { [A]: {} } });
  await made.tick(A);
  await undo(made);
  const asked = made.env.calls.findIndex((call) => /undo-tick/.test(call));
  const kept = made.env.calls.indexOf("edits kept");
  assert.ok(kept !== -1 && kept < asked);
});

test("without the server the tick is taken out of the queue", async () => {
  const made = page({ tasks: TWO(), connected: false });
  await made.tick(A);
  assert.deepEqual(said(made), [
    'Done: "check snooze" \u2014 moved to the finished tasks (offline)',
  ]);
  assert.equal(made.env.queue.length, 1);
  await undo(made);
  assert.deepEqual(made.env.queue, []);
  assert.deepEqual(said(made), [
    'Not done: "check snooze" \u2014 moved back to the open tasks (offline)',
  ]);
  assert.ok(!made.env.calls.some((call) => /undo-tick/.test(call)));
});

test("a tick that took a waiting tick back: Undo puts that one in the queue again", async () => {
  const made = page({ tasks: TWO(), connected: false });
  await made.tick(A);
  const first = made.env.queue;
  await made.tick(A);
  assert.deepEqual(made.env.queue, []);
  await undo(made);
  assert.deepEqual(made.env.queue, first);
  assert.match(said(made)[0], /^Done: "check snooze"/);
});

test("a tick that has been sent since is taken back at the server", async () => {
  const made = page({ tasks: TWO(), undone: TWO(), connected: false });
  await made.tick(A);
  made.env.tasks = QueueRules.withQueuedChanges(
    made.env.tasks,
    made.env.queue,
    COLUMNS,
  );
  made.env.queue = [];
  made.found();
  await undo(made);
  assert.ok(made.env.calls.some((call) => /undo-tick/.test(call)));
  assert.match(said(made)[0], /^Not done: "check snooze"/);
  assert.doesNotMatch(said(made)[0], /offline/);
});

test("a change to the task that waits in the queue since the tick: not undone", async () => {
  const later = {
    path: "/items/" + A,
    opts: { method: "PUT", body: '{"priority":1}' },
    timestamp: 900,
    waiting: true,
  };
  for (const connected of [true, false]) {
    const made = page({ tasks: TWO(), connected: connected });
    await made.tick(A);
    made.env.queue = made.env.queue.concat([later]);
    const queue = made.env.queue;
    await undo(made);
    assert.deepEqual(said(made), [
      '"check snooze" was changed since \u2014 not undone',
    ]);
    assert.deepEqual(made.env.queue, queue);
  }
});
