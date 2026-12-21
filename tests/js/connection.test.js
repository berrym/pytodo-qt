// How the web page tells whether the server answers, and what it says
// while it does not (serverFetch and its deadline, serverAnswered,
// serverSilent, the question put over the WebSocket and the notice, in
// src/pytodo_qt/web/static/app.js).
// Run by tests/test_web_pwa.py with `node --test`.
//
// The functions are taken out of the page's script as text and run
// against stand-ins for the rest of the page.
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

function constantText(name) {
  const match = new RegExp("  var " + name + ' = (?:"[^"]*"|\\d+);').exec(
    source,
  );
  assert.ok(match, name + " is in app.js");
  return match[0];
}

// A WebSocket as far as the page asks one whether the server is there.
function socket() {
  const made = {
    readyState: 1,
    sent: [],
    closed: false,
    onopen() {},
    onmessage() {},
    onclose() {},
    onerror() {},
    send(text) {
      if (made.sendFails) throw new Error("the socket is not open");
      made.sent.push(text);
    },
    close() {
      made.closed = true;
      made.readyState = 3;
    },
  };
  return made;
}

function numberOf(name) {
  return Number(/\d+/.exec(constantText(name).split("=")[1])[0]);
}

// How often an open WebSocket is asked whether the server is there, and
// how long the server has to say anything.
const PING = numberOf("WS_PING_INTERVAL");
const PONG = numberOf("WS_PONG_DEADLINE");
// How long stored tasks stand under a connected page before the list
// is read again.
const AGAIN = numberOf("LIST_READ_AGAIN_AFTER");

// An element of the page, as far as the notice uses one.
function element() {
  const made = {
    hidden: false,
    textContent: "",
    classList: {
      toggle(name, on) {
        assert.equal(name, "hidden");
        made.hidden = on;
      },
    },
  };
  return made;
}

// The page's connection state with stand-ins around it. options:
//   connected    the state the page starts in
//   ready        whether the page has finished starting
//   deviceOnline what the browser says of the device's network
//   lastSync     the time of the server's last answer for the list
//   fetch        the network
//   socket       the page's WebSocket
//   hidden       whether the page is out of view
//   token        the token the device holds ("" for none)
//   pin          what is typed into the PIN screen
//   ownQueue     true to run the page's own replayOfflineQueue
//   queue        the changes not yet sent
//   ownRefresh   true to run the page's own refreshCurrentList and
//                showLoginScreen; what is drawn is listed in env.drawn
//   ownSockets   true to run the page's own connectWebSocket,
//                scheduleReconnect and probeServer against WebSockets
//                of the test's making, listed in env.sockets
//   ownLists     true to run the page's own refreshLists; the lists it
//                draws are listed in env.drawnLists
//   noWorker     true for a page no service worker controls
//   workerSilent true for a service worker that does not say when it
//                has forgotten its stored answers
//   sweptAt      the time of the last sweep of the stores, as stored
//   currentList  the id of the list shown (null for none)
//   clock        the time the page reads, in milliseconds, where a
//                test needs it to stand still
// Time stands still until env.advance(milliseconds) moves it.
function page(options) {
  const env = Object.assign(
    {
      connected: true,
      ready: true,
      deviceOnline: true,
      lastSync: 0,
      socket: null,
      hidden: false,
      ownSockets: false,
      ownRefresh: false,
    },
    options,
  );
  env.calls = [];
  env.toasts = [];
  env.QueueRules = QueueRules;
  env.drawn = [];
  env.stored = { items: [{ id: "kept" }], savedAt: 1795124040000 };
  env.sockets = [];
  env.WebSocket = function (url) {
    const made = socket();
    made.readyState = 0;
    made.url = url;
    // As the browser does it: open, a message, or closed.
    made.opens = () => {
      made.readyState = 1;
      made.onopen();
    };
    made.says = (message) => made.onmessage({ data: JSON.stringify(message) });
    made.closes = () => {
      made.readyState = 3;
      if (made.onclose) made.onclose();
    };
    made.close = () => {
      made.closed = true;
      made.closes();
    };
    env.sockets.push(made);
    return made;
  };
  env.WebSocket.CONNECTING = 0;
  env.WebSocket.OPEN = 1;
  env.banner = element();
  env.text = element();
  // What the page keeps on the device: its token, the service worker
  // and the worker's stores.
  const kept = {
    pytodo_auth_token: env.token === undefined ? "token" : env.token,
    pytodo_chosen_list: "list-2",
    pytodo_view_mode: "board",
  };
  if (env.sweptAt !== undefined) kept.pytodo_swept_at = String(env.sweptAt);
  env.pinInput = { value: env.pin || "", focus() {} };
  env.pinError = { textContent: "" };
  env.pinButton = { disabled: false, textContent: "Connect" };
  env.localStorage = {
    getItem: (key) => (key in kept ? kept[key] : null),
    setItem: (key, value) => {
      kept[key] = value;
    },
    removeItem: (key) => {
      delete kept[key];
    },
  };
  // The tab's own store, for the list it shows.
  const tabs = { pytodo_chosen_list: "list-1" };
  env.sessionStorage = {
    getItem: (key) => (key in tabs ? tabs[key] : null),
    setItem: (key, value) => {
      tabs[key] = value;
    },
    removeItem: (key) => {
      delete tabs[key];
    },
  };
  env.workers = ["worker"];
  env.stores = ["pytodo-static-1", "pytodo-data"];
  env.caches = {
    keys: async () => env.stores.slice(),
    delete: async (name) => {
      env.stores = env.stores.filter((store) => store !== name);
    },
  };
  // What the service worker is told, and the lists whose saved tasks
  // are swept: [before, ids of the server's lists].
  env.told = [];
  env.sweptLists = [];
  env.drawnLists = [];
  // A channel as far as the page uses one: what is posted at one end
  // arrives at the other at once.
  env.MessageChannel = function () {
    const channel = {
      port1: { onmessage: null, closed: false },
      port2: {
        postMessage(reply) {
          if (channel.port1.onmessage) channel.port1.onmessage({ data: reply });
        },
      },
    };
    channel.port1.close = () => {
      channel.port1.closed = true;
    };
    env.channels.push(channel);
    return channel;
  };
  env.channels = [];
  env.navigator = {
    onLine: env.deviceOnline,
    serviceWorker: {
      controller: env.noWorker
        ? null
        : {
            postMessage(message, ports) {
              env.told.push(message);
              if (message.type !== "forget-data") return;
              // The worker deletes its stored answers, and says so.
              env.stores = env.stores.filter((name) => name !== "pytodo-data");
              if (!env.workerSilent) {
                ports[0].postMessage({ type: "data-forgotten" });
              }
            },
          },
      getRegistrations: async () =>
        env.workers.map(() => ({
          unregister: async () => {
            env.workers = [];
          },
        })),
    },
  };
  env.document = { hidden: env.hidden };
  env.now = 0;
  env.timers = [];
  let nextTimer = 1;
  env.setTimeout = (run, wait) => {
    env.timers.push({ id: nextTimer, at: env.now + wait, run: run });
    return nextTimer++;
  };
  env.clearTimeout = (id) => {
    env.timers = env.timers.filter((timer) => timer.id !== id);
  };
  env.advance = (milliseconds) => {
    const until = env.now + milliseconds;
    for (;;) {
      const due = env.timers
        .filter((timer) => timer.at <= until)
        .sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      env.timers = env.timers.filter((timer) => timer !== due);
      env.now = due.at;
      due.run();
    }
    env.now = until;
  };
  const called = (name) =>
    "function " + name + "() { env.calls.push('" + name + "'); }";
  return new Function(
    "env",
    [
      "var serverConnected = env.connected;",
      "var appReady = env.ready;",
      "var dataSavedAt = null;",
      "var lastSyncTime = env.lastSync;",
      "var navigator = env.navigator;",
      "var document = env.document;",
      "var fetch = env.fetch;",
      "var setTimeout = env.setTimeout;",
      "var clearTimeout = env.clearTimeout;",
      "var WebSocket = env.WebSocket;",
      "var location = { protocol: 'https:', host: 'planner.test:8080' };",
      "var API = '/api';",
      "var viewMode = 'list';",
      "var serverAnswers = 0;",
      "var wsReconnectTimer = null;",
      "var wsConnectTimer = null;",
      "var pollTimer = env.polling ? 1 : null;",
      "var AUTH_TOKEN_KEY = 'pytodo_auth_token';",
      "var localStorage = env.localStorage;",
      "var caches = env.caches;",
      "var MessageChannel = env.MessageChannel;",
      "var Date = env.clock === undefined ? globalThis.Date : { now: function () { return env.clock; } };",
      "function getAuthToken() { return env.localStorage.getItem('pytodo_auth_token') || ''; }",
      "function init() { env.calls.push('init'); }",
      functionText("authHeaders"),
      "var pinScreenUp = false;",
      env.ownRefresh
        ? functionText("showLoginScreen")
        : "function showLoginScreen() { env.calls.push('showLoginScreen'); pinScreenUp = true; }",
      "async function restoreQueue() { env.calls.push('restoreQueue'); }",
      called("queueWaitsFromHere"),
      called("flushPendingItemFields"),
      // The controls that need the server follow the state; counted
      // apart, so that what else a change of state does stays in view.
      "function showServerOnlyControls() { env.controlsShown = (env.controlsShown || 0) + 1; }",
      called("queueRunsEnded"),
      functionText("startPage"),
      functionText("tokenRefused"),
      constantText("DATA_CACHE"),
      constantText("WORKER_FORGETS_WITHIN"),
      "var forgetting = Promise.resolve();",
      // Which list was chosen goes with the stored data
      // (chosen_list.test.js).
      "var CHOSEN_LIST_KEY = 'pytodo_chosen_list';",
      "var PLACE_STORES = ['sessionStorage', 'localStorage'];",
      "var window = { sessionStorage: env.sessionStorage, localStorage: env.localStorage };",
      functionText("forgetChosenList"),
      functionText("forgetStoredData"),
      functionText("workerForgets"),
      functionText("deleteDataCache"),
      called("clearShownData"),
      "async function clearStoredLists() { env.calls.push('clearStoredLists'); }",
      constantText("KEPT_FOR"),
      constantText("SWEEP_EVERY"),
      constantText("SWEPT_AT_KEY"),
      "var listIsServers = Boolean(env.listIsServers);",
      functionText("sweepStoredData"),
      functionText("listRecordIsKept"),
      "function sweepStoredLists(before, lists) { env.sweptLists.push([before, lists.map(function (l) { return l.id; })]); }",
      "function onServerPageVersion(version) { env.calls.push('version ' + version); }",
      constantText("WS_MAX_DELAY"),
      constantText("WS_MAX_DELAY_IN_VIEW"),
      constantText("WS_CONNECT_DEADLINE"),
      "var offlineBanner = env.banner;",
      "var offlineBannerText = env.text;",
      "var wsReconnectDelay = env.ownSockets ? 1000 : 30000;",
      "var ws = env.socket;",
      "var wsPingTimer = null;",
      "var wsPongTimer = null;",
      constantText("SOURCE_HEADER"),
      constantText("STORED_AT_HEADER"),
      constantText("READ_DEADLINE"),
      constantText("PROBE_DEADLINE"),
      constantText("WS_PING_INTERVAL"),
      constantText("WS_PONG_DEADLINE"),
      called("clearOfflineUndo"),
      called("updateConnectionIndicator"),
      called("updatePendingBadge"),
      called("startPolling"),
      called("stopPolling"),
      env.ownQueue
        ? functionText("replayOfflineQueue")
        : called("replayOfflineQueue"),
      "var replayRunning = false;",
      "var replayAskedFor = false;",
      constantText("QUEUE_LOCK"),
      functionText("withQueueLock"),
      called("giveUpQueuedSend"),
      "async function showQueueRun(result) { env.calls.push('showQueueRun'); }",
      "var QueueRules = env.QueueRules;",
      "function getOfflineQueue() { return env.queue || []; }",
      "function showToast(text) { env.toasts.push(text); }",
      "async function sendQueuedChanges() { env.calls.push('sendQueuedChanges'); if (env.sends) env.sends(); }",
      constantText("QUEUE_AGAIN_AFTER"),
      constantText("QUEUE_AGAIN_AT_MOST"),
      "var queueAgainTimer = null;",
      "var queueAgainWait = QUEUE_AGAIN_AFTER;",
      functionText("sendQueueAgainSoon"),
      env.ownRefresh
        ? functionText("refreshCurrentList")
        : called("refreshCurrentList"),
      "var currentListId = env.currentList === undefined ? 'list-1' : env.currentList;",
      "var serverItems = [];",
      "var cachedItems = [];",
      "var serverBoardData = null;",
      "var loginScreen = null, appContainer = null;",
      "var loginPinInput = env.pinInput, loginError = env.pinError, loginBtn = env.pinButton;",
      "function setAuthToken(token) { env.localStorage.setItem('pytodo_auth_token', token); }",
      env.ownRefresh
        ? functionText("hideLoginScreen")
        : "function hideLoginScreen() { env.calls.push('hideLoginScreen'); pinScreenUp = false; }",
      constantText("SIGN_IN_DEADLINE"),
      functionText("signIn"),
      "var console = { error: function () {} };",
      "function renderItems() {}",
      "var listNotStored = false, boardNotStored = false;",
      "var listPending = false, shownListId = null;",
      "var listReadsBegun = 0;",
      // No other copy stores the queue in these tests (queue_send.test.js).
      "var queueNoticeKept = null;",
      "function showStoredQueue() { env.calls.push('showStoredQueue'); }",
      functionText("showStoredCopy"),
      "function storeListAnswer(id, data) { env.calls.push('storeListAnswer'); env.storedAs = id; }",
      "function storeLists(lists) { env.calls.push('storeLists'); }",
      // Lists the server no longer offers: private_lists.test.js.
      "function forgetListsNotIn() {}",
      "function leaveList() { env.calls.push('leaveList'); currentListId = null; }",
      "function showQueuedChanges() { env.drawn.push(serverItems.map(function (i) { return i.id; }).join(',')); }",
      env.ownLists
        ? functionText("refreshLists")
        : "function refreshLists() {}",
      "function renderLists(lists) { env.drawnLists.push(lists.map(function (l) { return l.id; })); }",
      "function cacheListsData(lists) { env.calls.push('cacheListsData'); }",
      "async function getCachedLists() { return null; }",
      "function markSynced() { env.calls.push('markSynced'); }",
      "async function getCachedListRecord() { return env.stored; }",
      constantText("LIST_READ_AGAIN_AFTER"),
      "var listReadAgainTimer = null;",
      functionText("readListAgainSoon"),
      called("fetchUndoState"),
      called("fetchSortTiers"),
      // The changes sent straight to the server (#122).
      /  var NO_ANSWER =\s*"[^"]*";/.exec(source)[0],
      constantText("QUEUED_SEND_ASKED_AFTER"),
      "var serverOnlySends = [];",
      "var serverOnlyWatch = null;",
      functionText("giveUpServerOnly"),
      functionText("watchServerOnly"),
      functionText("serverOnly"),
      env.ownSockets
        ? functionText("connectWebSocket")
        : called("connectWebSocket"),
      env.ownSockets
        ? functionText("scheduleReconnect")
        : called("scheduleReconnect"),
      "var doubtAsked = false;",
      // The question put to the server over HTTP: the page's own where
      // a test is of it or of the WebSocket (ownProbe, ownSockets),
      // else only written down.
      env.ownSockets || env.ownProbe
        ? functionText("probeServer")
        : "function probeServer() { env.calls.push('probeServer'); return Promise.resolve(); }",
      functionText("disconnectWebSocket"),
      functionText("pageViewChanged"),
      functionText("api"),
      functionText("apiAnswer"),
      functionText("webSocketOpen"),
      functionText("stopPinging"),
      functionText("waitToPing"),
      functionText("pingServer"),
      functionText("dropWebSocket"),
      functionText("storedTimeOf"),
      functionText("serverFetch"),
      functionText("serverAnswered"),
      functionText("serverUnanswered"),
      functionText("serverDoubted"),
      functionText("serverSilent"),
      functionText("resumeWithServer"),
      functionText("waitForServer"),
      functionText("showConnection"),
      functionText("connectionNotice"),
      functionText("savedWhen"),
      functionText("setDataSavedAt"),
      "return {",
      "  env: env,",
      "  serverFetch: serverFetch,",
      "  serverAnswered: serverAnswered,",
      "  serverSilent: serverSilent,",
      "  showConnection: showConnection,",
      "  setDataSavedAt: setDataSavedAt,",
      "  storedTimeOf: storedTimeOf,",
      "  connectionNotice: connectionNotice,",
      "  savedWhen: savedWhen,",
      "  apiAnswer: apiAnswer,",
      "  refreshCurrentList: refreshCurrentList,",
      "  showLoginScreen: showLoginScreen,",
      "  startPage: startPage,",
      "  signIn: signIn,",
      "  tokenRefused: tokenRefused,",
      "  forgetStoredData: forgetStoredData,",
      "  forgetting: function () { return forgetting; },",
      "  refreshLists: refreshLists,",
      "  sweepStoredData: sweepStoredData,",
      "  listRecordIsKept: listRecordIsKept,",
      "  listIsServers: function () { return listIsServers; },",
      "  board: function () { return serverBoardData; },",
      "  notStored: function () { return { list: listNotStored, board: boardNotStored }; },",
      "  pending: function () { return listPending; },",
      "  readsBegun: function () { return listReadsBegun; },",
      "  serverOnly: serverOnly,",
      "  onTheirWay: function () { return serverOnlySends.length; },",
      "  chooseList: function (id) { currentListId = id; },",
      "  replayOfflineQueue: replayOfflineQueue,",
      "  serverDoubted: serverDoubted,",
      "  hideLoginScreen: hideLoginScreen,",
      "  pinScreenUp: function () { return pinScreenUp; },",
      "  connectWebSocket: connectWebSocket,",
      "  probeServer: probeServer,",
      "  scheduleReconnect: scheduleReconnect,",
      "  disconnectWebSocket: disconnectWebSocket,",
      "  pageViewChanged: pageViewChanged,",
      "  waitToPing: waitToPing,",
      "  pingServer: pingServer,",
      "  stopPinging: stopPinging,",
      "  connected: function () { return serverConnected; },",
      "  delay: function () { return wsReconnectDelay; },",
      "  socket: function () { return ws; },",
      "  replaceSocket: function (other) { ws = other; },",
      "};",
    ].join("\n"),
  )(env);
}

function answer(headers, status) {
  return new Response("{}", { status: status || 200, headers: headers || {} });
}

const FROM_STORE = {
  "X-Pytodo-Source": "store",
  "X-Pytodo-Stored-At": "1795124040000",
};

// --- What an answer says of the server ---

test("an answer without the worker's mark is the server's", () => {
  assert.equal(page().storedTimeOf(answer()), null);
});

test("an answer from the worker's store has the time it was stored", () => {
  assert.equal(page().storedTimeOf(answer(FROM_STORE)), 1795124040000);
});

test("a stored answer of unknown time, and one made up, have the time 0", () => {
  const made = page();
  assert.equal(
    made.storedTimeOf(
      answer({ "X-Pytodo-Source": "store", "X-Pytodo-Stored-At": "0" }),
    ),
    0,
  );
  assert.equal(
    made.storedTimeOf(answer({ "X-Pytodo-Source": "none" }, 503)),
    0,
  );
});

// --- The state follows the answers ---

// A read that came to nothing does not make the server silent by
// itself: the server is asked directly (#120), and these tests let
// that question be put (ownProbe).
const asking = (network) => {
  const asked = [];
  const made = page({
    ownProbe: true,
    fetch: (url, opts) => {
      asked.push(url);
      return network(url, opts);
    },
  });
  return { made: made, asked: asked };
};

test("an answer from the store is not the server's: the server is asked, and gives no answer", async () => {
  const { made, asked } = asking(async () => answer(FROM_STORE));
  const resp = await made.serverFetch("/api/lists", {});
  assert.equal(resp.status, 200);
  await settled();
  assert.deepEqual(asked, ["/api/lists", "/api/status"]);
  assert.equal(made.connected(), false);
  assert.equal(made.env.banner.hidden, false);
});

test("an answer from the store with the server there: asked, it answers, and nothing is said", async () => {
  // The read was slow, and the worker gave what it had.
  const { made, asked } = asking(async (url) =>
    url === "/api/status" ? answer() : answer(FROM_STORE),
  );
  await made.serverFetch("/api/lists", {});
  await settled();
  assert.deepEqual(asked, ["/api/lists", "/api/status"]);
  assert.equal(made.connected(), true);
  // The state never changed: nothing was drawn for it.
  assert.equal(made.env.calls.includes("giveUpQueuedSend"), false);
});

test("a request that fails: the server is asked, and gives no answer", async () => {
  const { made, asked } = asking(async () => {
    throw new TypeError("Failed to fetch");
  });
  await assert.rejects(made.serverFetch("/api/lists", {}), TypeError);
  await settled();
  assert.deepEqual(asked, ["/api/lists", "/api/status"]);
  assert.equal(made.connected(), false);
});

test("the question itself with no answer makes the server silent at once", async () => {
  // Nothing more is asked after it.
  const { made, asked } = asking(async () => {
    throw new TypeError("Failed to fetch");
  });
  await assert.rejects(made.serverFetch("/api/status", {}), TypeError);
  assert.equal(made.connected(), false);
  await settled();
  assert.deepEqual(asked, ["/api/status"]);
});

test("the server's own answer means it is there, a refusal included", async () => {
  for (const status of [200, 401, 409, 500]) {
    const made = page({
      connected: false,
      fetch: async () => answer({}, status),
    });
    await made.serverFetch("/api/lists", {});
    assert.equal(made.connected(), true, "after a " + status);
    assert.equal(made.env.banner.hidden, true);
  }
});

test("the browser's word that the device is online is not an answer", async () => {
  const made = page({
    deviceOnline: true,
    fetch: async () => answer(FROM_STORE),
  });
  await made.serverFetch("/api/status", {});
  assert.equal(made.connected(), false);
});

// --- What the page does at a change of state ---

test("when the server stops answering nothing more is asked at intervals", () => {
  const made = page({ connected: true });
  made.serverSilent();
  // A queued change on its way to the server is given up as well: its
  // run would hold the lock on the queue for as long as it waited.
  assert.deepEqual(
    made.env.calls.filter((name) => !name.startsWith("update")),
    ["giveUpQueuedSend", "stopPolling", "scheduleReconnect"],
  );
});

test("no answer to the question put for a queued change gives the change up", async () => {
  // From a page out of view, which asks nothing over its WebSocket: the
  // question is put for the change itself (watchQueuedSend).
  const made = page({
    connected: true,
    ownSockets: true,
    hidden: true,
    fetch: noAnswer([]),
  });
  made.probeServer();
  made.env.advance(4999);
  await settled();
  assert.equal(made.env.calls.includes("giveUpQueuedSend"), false);
  made.env.advance(1);
  await settled();
  assert.equal(made.connected(), false);
  assert.ok(made.env.calls.includes("giveUpQueuedSend"));
});

test("with a WebSocket open, no answer to that question makes the server silent all the same", async () => {
  // 5 s for the question: with the 3 s before it, a change is given up
  // 8 s at most after it was sent. The WebSocket is not asked: one that
  // answers shows only that it is alive (#120).
  const made = connected({ hidden: true, fetch: noAnswer([]) });
  made.probeServer();
  made.env.advance(4999);
  await settled();
  assert.equal(made.env.calls.includes("giveUpQueuedSend"), false);
  made.env.advance(1);
  await settled();
  assert.equal(made.connected(), false);
  assert.ok(made.env.calls.includes("giveUpQueuedSend"));
  assert.deepEqual(made.env.sockets[0].sent, []);
});

test("a server already taken for silent gives nothing up a second time", () => {
  const made = page({ connected: false });
  made.serverSilent();
  assert.deepEqual(made.env.calls, []);
});

test("when the server answers again the queue is sent and the list read", () => {
  const made = page({ connected: false });
  made.serverAnswered();
  assert.deepEqual(
    made.env.calls.filter((name) => !name.startsWith("update")),
    [
      "clearOfflineUndo",
      "connectWebSocket",
      "startPolling",
      "replayOfflineQueue",
      "refreshCurrentList",
      "fetchUndoState",
      // A change sent straight to the server may have been given up
      // meanwhile (#122): the sort order is read as well.
      "fetchSortTiers",
    ],
  );
  // The next wait for the WebSocket starts short again.
  assert.equal(made.delay(), 1000);
});

test("with the WebSocket open nothing is asked at intervals", () => {
  const made = page({ connected: false, socket: socket() });
  made.serverAnswered();
  assert.equal(made.env.calls.includes("startPolling"), false);
});

test("an answer in the state the page is in changes nothing", () => {
  const up = page({ connected: true });
  up.serverAnswered();
  assert.deepEqual(up.env.calls, []);
  const silent = page({ connected: false });
  silent.serverSilent();
  assert.deepEqual(silent.env.calls, []);
});

test("while the page is starting only the state and the notice change", () => {
  // The start itself reads the lists, and goes on from the state it
  // finds when it is done.
  const made = page({ connected: true, ready: false });
  made.serverSilent();
  assert.equal(made.connected(), false);
  assert.equal(made.env.banner.hidden, false);
  assert.equal(made.env.calls.includes("scheduleReconnect"), false);
  made.serverAnswered();
  assert.equal(made.env.calls.includes("refreshCurrentList"), false);
});

// --- The notice ---

const NOON = new Date(2026, 10, 19, 12, 0);

test("the notice names the server while the device has a network", () => {
  assert.equal(
    page().connectionNotice(true, 0, NOON),
    "Can't reach the server.",
  );
});

test("the notice says offline when the device has no network", () => {
  assert.equal(page().connectionNotice(false, 0, NOON), "Offline.");
});

test("the notice says when the data shown was saved", () => {
  const made = page();
  assert.equal(
    made.connectionNotice(true, new Date(2026, 10, 19, 9, 5).getTime(), NOON),
    "Can't reach the server. Showing data saved at 09:05.",
  );
  assert.equal(
    made.connectionNotice(true, new Date(2026, 10, 18, 16, 34).getTime(), NOON),
    "Can't reach the server. Showing data saved at 16:34 yesterday.",
  );
  assert.equal(
    made.connectionNotice(
      false,
      new Date(2026, 10, 18, 16, 34).getTime(),
      NOON,
    ),
    "Offline. Showing data saved at 16:34 yesterday.",
  );
});

test("yesterday is the day before, however few hours ago", () => {
  const made = page();
  const justAfterMidnight = new Date(2026, 10, 19, 0, 10);
  assert.equal(
    made.savedWhen(new Date(2026, 10, 18, 23, 50), justAfterMidnight),
    "at 23:50 yesterday",
  );
  assert.equal(
    made.savedWhen(new Date(2026, 10, 19, 0, 5), justAfterMidnight),
    "at 00:05",
  );
});

test("an earlier day is named, with its year when that is another", () => {
  const made = page();
  const earlier = new Date(2026, 10, 14, 8, 0);
  assert.equal(
    made.savedWhen(earlier, NOON),
    "on " +
      earlier.toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      }) +
      " at 08:00",
  );
  const lastYear = new Date(2025, 11, 30, 8, 0);
  assert.equal(
    made.savedWhen(lastYear, NOON),
    "on " +
      lastYear.toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
        year: "numeric",
      }) +
      " at 08:00",
  );
});

test("the notice shows the time of the stored tasks on screen", () => {
  const made = page({ connected: true });
  made.serverSilent();
  made.setDataSavedAt(new Date(2026, 10, 18, 16, 34).getTime());
  assert.match(made.env.text.textContent, /Showing data saved .*16:34/);
});

test("tasks the server gave are as old as its last answer", () => {
  // The server answered, the list was drawn, and then it stopped.
  const made = page({
    connected: true,
    lastSync: new Date(2026, 10, 18, 16, 34).getTime(),
  });
  made.serverSilent();
  assert.match(made.env.text.textContent, /Showing data saved .*16:34/);
});

// --- A read that gets no answer ---

// A network on which a request waits until it is given up.
function noAnswer(seen) {
  return (url, opts) =>
    new Promise((resolve, reject) => {
      seen.push(opts);
      if (opts && opts.signal) {
        opts.signal.addEventListener("abort", () =>
          reject(new DOMException("The operation was aborted.", "AbortError")),
        );
      }
    });
}

test("a read with no answer is given up at its deadline, and the server is asked", async () => {
  const { made, asked } = asking(noAnswer([]));
  const read = made.serverFetch("/api/lists", {});
  let outcome = "waiting";
  read.catch((error) => {
    outcome = error.name;
  });
  made.env.advance(9999);
  await null;
  assert.equal(outcome, "waiting");
  assert.equal(made.connected(), true);
  made.env.advance(1);
  await assert.rejects(read, { name: "AbortError" });
  await settled();
  // The question has its own 5 s.
  assert.deepEqual(asked, ["/api/lists", "/api/status"]);
  assert.equal(made.connected(), true);
  made.env.advance(4999);
  await settled();
  assert.equal(made.connected(), true);
  made.env.advance(1);
  await settled();
  assert.equal(made.connected(), false);
  assert.equal(made.env.banner.hidden, false);
});

test("the question whether the server is there has a shorter deadline", async () => {
  const made = page({ fetch: noAnswer([]) });
  const probe = made.serverFetch("/api/status", {}, 5000);
  made.env.advance(5000);
  await assert.rejects(probe, { name: "AbortError" });
  assert.equal(made.connected(), false);
});

test("a change has no deadline", async () => {
  // Giving one up says nothing of whether the server has made it.
  const seen = [];
  const made = page({ fetch: noAnswer(seen) });
  made.serverFetch("/api/items/1/toggle", { method: "PATCH" });
  made.serverFetch("/api/lists/1/items", { method: "post" });
  await null;
  assert.equal(seen[0].signal, undefined);
  assert.equal(seen[1].signal, undefined);
  assert.deepEqual(made.env.timers, []);
  made.env.advance(600000);
  assert.equal(made.connected(), true);
});

test("a read given its own way to be given up keeps it", async () => {
  const seen = [];
  const made = page({ fetch: noAnswer(seen) });
  const own = new AbortController();
  made.serverFetch("/api/lists", { signal: own.signal });
  await null;
  assert.equal(seen[0].signal, own.signal);
  assert.deepEqual(made.env.timers, []);
});

test("an answer in time is the server's, whatever the deadline does after", async () => {
  const made = page({ connected: false, fetch: async () => answer() });
  const resp = await made.serverFetch("/api/lists", {});
  made.env.advance(60000);
  assert.equal(made.connected(), true);
  assert.deepEqual(await resp.json(), {});
});

test("the caller's options are left as they were", async () => {
  const opts = { headers: { Authorization: "Bearer x" } };
  const made = page({ fetch: async () => answer() });
  await made.serverFetch("/api/lists", opts);
  assert.deepEqual(Object.keys(opts), ["headers"]);
});

// --- The question put over the WebSocket ---

test("an open socket is asked after the interval, and not before", () => {
  const open = socket();
  const made = page({ socket: open });
  made.waitToPing();
  made.env.advance(PING - 1);
  assert.deepEqual(open.sent, []);
  made.env.advance(1);
  assert.deepEqual(open.sent, ["ping"]);
});

test("a socket that says nothing by the deadline is given up", () => {
  const open = socket();
  const made = page({ socket: open });
  made.waitToPing();
  made.env.advance(PING + PONG - 1);
  assert.equal(open.closed, false);
  assert.equal(made.connected(), true);
  made.env.advance(1);
  assert.equal(open.closed, true);
  assert.equal(made.socket(), null);
  assert.equal(made.connected(), false);
  assert.equal(made.env.banner.hidden, false);
  // Nothing more is to follow from the socket itself.
  assert.equal(open.onclose, null);
  assert.equal(open.onmessage, null);
  // The server is tried again.
  assert.ok(made.env.calls.includes("scheduleReconnect"));
  assert.ok(made.env.calls.includes("stopPolling"));
});

test("anything the server says in time keeps the socket", () => {
  const open = socket();
  const made = page({ socket: open });
  made.waitToPing();
  made.env.advance(PING);
  // The page's onmessage starts the wait again for whatever arrives.
  made.env.advance(PONG - 1000);
  made.waitToPing();
  made.env.advance(PONG);
  assert.equal(open.closed, false);
  assert.equal(made.connected(), true);
  // And it is asked again an interval after that answer.
  made.env.advance(PING - PONG);
  assert.deepEqual(open.sent, ["ping", "ping"]);
});

test("a page out of view asks nothing", () => {
  // The browser holds its timers back there; a late one would pass
  // for a server that does not answer.
  const open = socket();
  const made = page({ socket: open, hidden: true });
  made.waitToPing();
  made.env.advance(600000);
  assert.deepEqual(open.sent, []);
  assert.equal(made.connected(), true);
});

test("a page that goes out of view drops the question it had put", () => {
  const open = socket();
  const made = page({ socket: open });
  made.waitToPing();
  made.env.advance(PING);
  assert.deepEqual(open.sent, ["ping"]);
  made.stopPinging();
  made.env.advance(600000);
  assert.equal(open.closed, false);
  assert.equal(made.connected(), true);
});

test("back in view, the server is asked at once", () => {
  const open = socket();
  const made = page({ socket: open });
  made.pingServer();
  assert.deepEqual(open.sent, ["ping"]);
  made.env.advance(PONG);
  assert.equal(open.closed, true);
  assert.equal(made.connected(), false);
});

test("a socket that cannot be written to is given up", () => {
  const open = socket();
  open.sendFails = true;
  const made = page({ socket: open });
  made.pingServer();
  assert.equal(made.socket(), null);
  assert.equal(made.connected(), false);
});

test("a socket that is not open is not asked", () => {
  const connecting = socket();
  connecting.readyState = 0;
  const made = page({ socket: connecting });
  made.pingServer();
  assert.deepEqual(connecting.sent, []);
  assert.deepEqual(made.env.timers, []);
  const none = page();
  none.pingServer();
  assert.deepEqual(none.env.timers, []);
});

test("a socket replaced meanwhile is not given up for the old one", () => {
  const old = socket();
  const made = page({ socket: old });
  made.pingServer();
  const next = socket();
  made.replaceSocket(next);
  made.env.advance(PONG);
  assert.equal(next.closed, false);
  assert.equal(made.socket(), next);
  assert.equal(made.connected(), true);
});

// --- Requests that end out of turn ---

test("a read given up after the server has answered another says nothing", async () => {
  // Sent down a connection that had died; a later read was answered.
  let calls = 0;
  const seen = [];
  const hangs = noAnswer(seen);
  const made = page({
    fetch: (url, opts) => (++calls === 1 ? hangs(url, opts) : answer()),
  });
  const old = made.serverFetch("/api/lists/1", {});
  made.env.advance(3000);
  await made.serverFetch("/api/lists/1", {});
  made.env.advance(7000);
  await assert.rejects(old, { name: "AbortError" });
  assert.equal(made.connected(), true);
  await settled();
  assert.equal(made.env.calls.includes("probeServer"), false);
  // The notice was never shown.
  assert.equal(made.env.text.textContent, "");
});

test("a stored answer that arrives after the server's own says nothing", async () => {
  let release;
  let calls = 0;
  const made = page({
    fetch: () =>
      ++calls === 1
        ? new Promise((resolve) => {
            release = () => resolve(answer(FROM_STORE));
          })
        : answer(),
  });
  const old = made.serverFetch("/api/lists/1", {});
  await made.serverFetch("/api/status", {});
  release();
  await old;
  await settled();
  assert.equal(made.connected(), true);
  // The server is not asked on its account either.
  assert.equal(made.env.calls.includes("probeServer"), false);
});

test("while the server is taken for silent a read that comes to nothing asks nothing", async () => {
  // The tries for a silent server ask it.
  const made = page({
    connected: false,
    fetch: async () => answer(FROM_STORE),
  });
  await made.serverFetch("/api/lists/1", {});
  await settled();
  assert.equal(made.env.calls.includes("probeServer"), false);
  assert.equal(made.connected(), false);
});

test("with no answer since, reads given up put the question once", async () => {
  const { made, asked } = asking(noAnswer([]));
  const first = made.serverFetch("/api/lists/1", {});
  const second = made.serverFetch("/api/lists/1", {});
  made.env.advance(10000);
  await assert.rejects(first);
  await assert.rejects(second);
  await settled();
  assert.deepEqual(asked, ["/api/lists/1", "/api/lists/1", "/api/status"]);
  made.env.advance(5000);
  await settled();
  assert.equal(made.connected(), false);
  // The next read that comes to nothing asks again: the question is
  // over.
  assert.deepEqual(asked.length, 3);
});

test("an answer whose body is cut off at the deadline: the server is asked", async () => {
  // The fetch gives the answer; its body never ends. The server went
  // away in the middle of it, and gives the question no answer.
  let reads = 0;
  const { made, asked } = asking((url, opts) => {
    reads += 1;
    if (reads > 1) return noAnswer([])(url, opts);
    return Promise.resolve({
      status: 200,
      ok: true,
      headers: new Headers(),
      json: () =>
        new Promise((resolve, reject) => {
          opts.signal.addEventListener("abort", () =>
            reject(
              new DOMException("The operation was aborted.", "AbortError"),
            ),
          );
        }),
    });
  });
  const read = made.apiAnswer("/lists/1");
  await null;
  await null;
  await null;
  assert.equal(made.connected(), true);
  made.env.advance(10000);
  await assert.rejects(read, { name: "AbortError" });
  await settled();
  assert.deepEqual(asked, ["/api/lists/1", "/api/status"]);
  assert.equal(made.connected(), true);
  made.env.advance(5000);
  await settled();
  assert.equal(made.connected(), false);
});

test("an answer that is not JSON is the caller's matter, not the server's silence", async () => {
  const made = page({
    fetch: async () => new Response("<html>", { status: 200 }),
  });
  await assert.rejects(made.apiAnswer("/lists/1"), SyntaxError);
  assert.equal(made.connected(), true);
});

test("when the server answers again a try that was waiting is dropped", () => {
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: noAnswer([]),
  });
  made.scheduleReconnect();
  assert.equal(made.env.timers.length, 1);
  made.serverAnswered();
  // The try now under way is the page's only WebSocket; no timer is
  // left from the wait before.
  assert.equal(made.env.sockets.length, 1);
  const waits = made.env.timers.map((timer) => timer.at - made.env.now);
  assert.deepEqual(waits, [10000]); // the time this WebSocket has to open
});

// --- The WebSocket's own events ---

// A page whose WebSocket has just opened.
function connected(options) {
  const made = page(
    Object.assign({ ownSockets: true, fetch: async () => answer() }, options),
  );
  made.connectWebSocket();
  made.env.sockets[0].opens();
  made.env.calls.length = 0;
  return made;
}

// --- The start of the page ---
//
// The PIN screen is for the server's own refusal. A server that cannot
// be reached says nothing of the token, and a PIN typed then could not
// be checked.

// What the device keeps is as it was: the service worker, its stores
// and the token.
function nothingLost(made, token) {
  assert.deepEqual(made.env.workers, ["worker"]);
  assert.deepEqual(made.env.stores, ["pytodo-static-1", "pytodo-data"]);
  assert.equal(
    made.env.localStorage.getItem("pytodo_auth_token"),
    token === undefined ? "token" : token,
  );
}

// The ways a start gets no answer of the server's own.
const NO_ANSWER = {
  "a request that fails": () => async () => {
    throw new TypeError("Failed to fetch");
  },
  "an answer from the worker's store": () => async () => answer(FROM_STORE),
  "the answer the worker makes up": () => async () =>
    answer({ "X-Pytodo-Source": "none" }, 503),
};

for (const [what, network] of Object.entries(NO_ANSWER)) {
  test(
    "a start with a token and " + what + " goes on to the page",
    async () => {
      const made = page({ fetch: network() });
      await made.startPage();
      assert.ok(made.env.calls.includes("init"));
      assert.equal(made.env.calls.includes("showLoginScreen"), false);
      assert.equal(made.connected(), false);
      nothingLost(made);
    },
  );

  test(
    "a start without a token and " + what + " goes on to the page",
    async () => {
      // The PIN screen comes up when the server is there to check a PIN.
      const made = page({ token: "", fetch: network() });
      await made.startPage();
      assert.ok(made.env.calls.includes("init"));
      assert.equal(made.env.calls.includes("showLoginScreen"), false);
      assert.equal(made.connected(), false);
      // What an earlier pairing left on the device is still there.
      nothingLost(made, "");
    },
  );
}

test("a start whose first read is given up keeps what the device has stored", async () => {
  // The server keeps the request waiting, as a computer put to sleep
  // does. The token is as good as it was.
  for (const token of ["token", ""]) {
    const made = page({ token: token, fetch: noAnswer([]) });
    const start = made.startPage();
    // The queue is settled first; then the server is asked.
    await settled();
    made.env.advance(10000);
    await start;
    assert.ok(made.env.calls.includes("init"));
    assert.equal(made.env.calls.includes("showLoginScreen"), false);
    assert.equal(made.connected(), false);
    nothingLost(made, token);
  }
});

test("a start the server answers goes on to the page", async () => {
  const sent = [];
  const made = page({
    fetch: async (url, opts) => {
      sent.push(opts.headers.Authorization);
      return answer();
    },
  });
  await made.startPage();
  assert.deepEqual(sent, ["Bearer token"]);
  assert.ok(made.env.calls.includes("init"));
  assert.equal(made.env.calls.includes("showLoginScreen"), false);
  assert.equal(made.connected(), true);
});

test("the queue of unsent changes is settled before the server is asked, and before the page starts", async () => {
  // The later of its two stored copies is the queue: nothing is drawn
  // from it or sent from it before that.
  let made = null;
  made = page({
    fetch: async () => {
      made.env.calls.push("fetch");
      return answer();
    },
  });
  await made.startPage();
  // What an earlier page left in the queue could not be sent then: it
  // is marked as waiting, and so is shown, before anything is drawn.
  const order = made.env.calls.filter((name) =>
    ["restoreQueue", "queueWaitsFromHere", "fetch", "init"].includes(name),
  );
  assert.deepEqual(order, [
    "restoreQueue",
    "queueWaitsFromHere",
    "fetch",
    "init",
  ]);
});

test("a start the server answers with a fault of its own goes on to the page", async () => {
  // It has not refused the token.
  for (const status of [500, 503, 404]) {
    const made = page({ fetch: async () => answer({}, status) });
    await made.startPage();
    assert.ok(made.env.calls.includes("init"), "after a " + status);
    assert.equal(made.env.calls.includes("showLoginScreen"), false);
    nothingLost(made);
  }
});

test("a start the server refuses asks for the PIN and forgets the token", async () => {
  const made = page({ fetch: async () => answer({}, 401) });
  await made.startPage();
  assert.ok(made.env.calls.includes("showLoginScreen"));
  assert.equal(made.env.calls.includes("init"), false);
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), null);
  // The server's data goes with the token; the page's own files and
  // the worker stay, so that the PIN screen opens without the server.
  await made.forgetting();
  assert.deepEqual(made.env.workers, ["worker"]);
  assert.deepEqual(made.env.stores, ["pytodo-static-1"]);
});

test("a device the server refuses forgets which list was chosen (#140)", async () => {
  const made = page({ fetch: async () => answer({}, 401) });
  const tab = made.env.sessionStorage;
  const device = made.env.localStorage;
  assert.equal(tab.getItem("pytodo_chosen_list"), "list-1");
  assert.equal(device.getItem("pytodo_chosen_list"), "list-2");
  await made.startPage();
  // In the tab and on the device: the name of a list that was made
  // private, or of a device that was removed, is not left behind.
  assert.equal(tab.getItem("pytodo_chosen_list"), null);
  assert.equal(device.getItem("pytodo_chosen_list"), null);
  // The kind of view is the person's own choice, and stays.
  assert.equal(device.getItem("pytodo_view_mode"), "board");
});

test("a refusal that is not the server's own forgets no list", async () => {
  const marked = { "X-Pytodo-Source": "store", "X-Pytodo-Stored-At": "0" };
  const made = page({ fetch: async () => answer(marked, 401) });
  await made.startPage();
  assert.equal(made.env.sessionStorage.getItem("pytodo_chosen_list"), "list-1");
  assert.equal(made.env.localStorage.getItem("pytodo_chosen_list"), "list-2");
});

test("a start without a token asks for the PIN when the server wants one", async () => {
  const sent = [];
  const made = page({
    token: "",
    fetch: async (url, opts) => {
      sent.push(opts.headers);
      return answer({}, 401);
    },
  });
  await made.startPage();
  assert.ok(made.env.calls.includes("showLoginScreen"));
  assert.equal(made.env.calls.includes("init"), false);
  // No token is sent where there is none.
  assert.deepEqual(sent, [undefined]);
  // What an earlier pairing left on the device goes: the server has
  // said that this device is not paired.
  await made.forgetting();
  assert.deepEqual(made.env.workers, ["worker"]);
  assert.deepEqual(made.env.stores, ["pytodo-static-1"]);
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), null);
});

test("a start without a token goes on to the page where the server wants none", async () => {
  const made = page({ token: "", fetch: async () => answer() });
  await made.startPage();
  assert.ok(made.env.calls.includes("init"));
  assert.equal(made.env.calls.includes("showLoginScreen"), false);
});

test("a refusal that is not the server's own does not bring up the PIN screen", async () => {
  // No such answer is made today; the rule is the page's all the same.
  const marked = { "X-Pytodo-Source": "store", "X-Pytodo-Stored-At": "0" };
  const made = page({ fetch: async () => answer(marked, 401) });
  await made.startPage();
  assert.equal(made.env.calls.includes("showLoginScreen"), false);
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), "token");
  await assert.rejects(made.apiAnswer("/lists"));
  assert.equal(made.env.calls.includes("showLoginScreen"), false);
});

test("a read the server refuses brings up the PIN screen", async () => {
  const made = page({ fetch: async () => answer({}, 401) });
  await assert.rejects(made.apiAnswer("/lists"), { status: 401 });
  assert.ok(made.env.calls.includes("showLoginScreen"));
});

// --- The PIN screen ---

test("the right PIN stores the token and starts the page", async () => {
  const sent = [];
  const made = page({
    token: "",
    pin: " 123456 ",
    fetch: async (url, opts) => {
      sent.push([url, opts.method || "GET", opts.body]);
      if (url === "/api/status") return answer({}, 401);
      return new Response(JSON.stringify({ token: "new-token" }), {
        status: 200,
      });
    },
  });
  await made.signIn();
  // The server is asked with a read before the PIN is sent.
  assert.deepEqual(sent, [
    ["/api/status", "GET", undefined],
    ["/api/auth", "POST", '{"pin":"123456"}'],
  ]);
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), "new-token");
  assert.ok(made.env.calls.includes("hideLoginScreen"));
  assert.ok(made.env.calls.includes("init"));
  assert.equal(made.env.pinButton.disabled, false);
  assert.equal(made.env.pinButton.textContent, "Connect");
});

test("a PIN the server refuses shows what the server says", async () => {
  const made = page({
    token: "",
    pin: "123456",
    fetch: async (url) =>
      url === "/api/status"
        ? answer({}, 401)
        : new Response(JSON.stringify({ error: "Invalid PIN" }), {
            status: 403,
          }),
  });
  await made.signIn();
  assert.equal(made.env.pinError.textContent, "Invalid PIN");
  assert.equal(made.env.calls.includes("init"), false);
  // No token is stored for it.
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), "");
  assert.equal(made.env.pinButton.disabled, false);
});

test("a PIN sent to a server that is gone says so, and nothing stored is touched", async () => {
  const made = page({
    token: "",
    pin: "123456",
    fetch: async () => {
      throw new TypeError("Failed to fetch");
    },
  });
  await made.signIn();
  assert.equal(
    made.env.pinError.textContent,
    "Can't reach the server. Try again when it is back.",
  );
  assert.deepEqual(made.env.workers, ["worker"]);
  assert.deepEqual(made.env.stores, ["pytodo-static-1", "pytodo-data"]);
  assert.equal(made.env.calls.includes("init"), false);
  // The PIN can be sent again.
  assert.equal(made.env.pinButton.disabled, false);
  assert.equal(made.env.pinButton.textContent, "Connect");
});

test("a server that keeps the read before the PIN waiting gets the message after 5 s", async () => {
  // A server that is not there can keep a request waiting for more
  // than a minute; the person is waiting at the button.
  const seen = [];
  const hangs = noAnswer([]);
  const made = page({
    token: "",
    pin: "123456",
    fetch: (url, opts) => {
      seen.push(url);
      return hangs(url, opts);
    },
  });
  const sent = made.signIn();
  await settled();
  assert.equal(made.env.pinButton.disabled, true);
  assert.equal(made.env.pinButton.textContent, "Connecting...");
  made.env.advance(4999);
  await settled();
  assert.equal(made.env.pinButton.disabled, true);
  made.env.advance(1);
  await sent;
  assert.equal(
    made.env.pinError.textContent,
    "Can't reach the server. Try again when it is back.",
  );
  assert.equal(made.env.pinButton.disabled, false);
  assert.equal(made.env.pinButton.textContent, "Connect");
  // The PIN was not sent.
  assert.deepEqual(seen, ["/api/status"]);
  assert.equal(made.env.calls.includes("init"), false);
  nothingLost(made, "");
});

test("a PIN the server keeps waiting is given up after 10 s, with the message", async () => {
  const hangs = noAnswer([]);
  const made = page({
    token: "",
    pin: "123456",
    fetch: (url, opts) =>
      url === "/api/status"
        ? Promise.resolve(answer({}, 401))
        : hangs(url, opts),
  });
  const sent = made.signIn();
  await settled();
  made.env.advance(9999);
  await settled();
  assert.equal(made.env.pinButton.disabled, true);
  made.env.advance(1);
  await sent;
  assert.equal(
    made.env.pinError.textContent,
    "Can't reach the server. Try again when it is back.",
  );
  assert.equal(made.env.pinButton.disabled, false);
  assert.equal(made.env.calls.includes("init"), false);
});

test("a read before the PIN that is answered from the store is no answer", async () => {
  const seen = [];
  const made = page({
    token: "",
    pin: "123456",
    fetch: async (url) => {
      seen.push(url);
      return answer(FROM_STORE);
    },
  });
  await made.signIn();
  assert.equal(
    made.env.pinError.textContent,
    "Can't reach the server. Try again when it is back.",
  );
  assert.deepEqual(seen, ["/api/status"]);
});

test("the read before the PIN carries no token, and asks for no stored answer", async () => {
  // The device holds no token, or one the server has refused. And what
  // the service worker has stored would be no answer to the question.
  const carried = [];
  const made = page({
    pin: "123456",
    fetch: async (url, opts) => {
      carried.push(
        url +
          " " +
          JSON.stringify((opts && opts.headers) || {}) +
          " " +
          opts.cache,
      );
      return url === "/api/status"
        ? answer({}, 401)
        : new Response(JSON.stringify({ token: "new-token" }), { status: 200 });
    },
  });
  await made.signIn();
  assert.equal(carried[0], "/api/status {} no-store");
});

test("a PIN answered in time is not given up afterward", async () => {
  const made = page({
    token: "",
    pin: "123456",
    fetch: async () =>
      new Response(JSON.stringify({ token: "new-token" }), { status: 200 }),
  });
  await made.signIn();
  made.env.advance(60000);
  await settled();
  assert.equal(made.env.pinError.textContent, "");
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), "new-token");
});

test("a PIN of fewer than four characters is not sent", async () => {
  for (const pin of ["", "12", "123", "   "]) {
    let sent = 0;
    const made = page({
      token: "",
      pin: pin,
      fetch: async () => {
        sent += 1;
        return answer();
      },
    });
    await made.signIn();
    assert.equal(sent, 0);
    assert.equal(made.env.pinButton.disabled, false);
  }
});

test("an earlier message on the PIN screen goes when a PIN is sent", async () => {
  const made = page({
    token: "",
    pin: "123456",
    fetch: async () =>
      new Response(JSON.stringify({ token: "new-token" }), { status: 200 }),
  });
  made.env.pinError.textContent = "Invalid PIN";
  await made.signIn();
  assert.equal(made.env.pinError.textContent, "");
});

test("the WebSocket is opened at the page's address, with the token", () => {
  const made = page({ ownSockets: true });
  made.connectWebSocket();
  assert.equal(
    made.env.sockets[0].url,
    "wss://planner.test:8080/ws?token=token",
  );
  // A second call while that one connects starts no other.
  made.connectWebSocket();
  assert.equal(made.env.sockets.length, 1);
});

test("a WebSocket that opens is not the server's answer: the server is asked over HTTP", async () => {
  const asked = [];
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: async (url) => {
      asked.push(url);
      return answer();
    },
  });
  made.connectWebSocket();
  const opened = made.env.sockets[0];
  opened.opens();
  assert.equal(made.connected(), false);
  assert.ok(made.env.calls.includes("stopPolling"));
  assert.ok(made.env.calls.includes("replayOfflineQueue"));
  await settled();
  assert.deepEqual(asked, ["/api/status"]);
  assert.equal(made.connected(), true);
  made.env.advance(PING);
  assert.deepEqual(opened.sent, ["ping"]);
});

test("a WebSocket that opens and answers while no read gets through leaves the server silent", async () => {
  // Seen with a connection that outlived its server (#119, #120): the
  // page showed stored tasks as current for as long as that lasted.
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: noAnswer([]),
  });
  made.connectWebSocket();
  const opened = made.env.sockets[0];
  opened.opens();
  opened.says({ event: "hello", page_version: "" });
  made.env.advance(PING);
  opened.says({ event: "pong" });
  made.env.advance(5000);
  await settled();
  opened.says({ event: "pong" });
  assert.equal(made.connected(), false);
  // The WebSocket is kept: it is alive.
  assert.equal(opened.closed, false);
});

test("with the server reached, a WebSocket that opens asks nothing over HTTP", async () => {
  const asked = [];
  const made = page({
    connected: true,
    ownSockets: true,
    fetch: async (url) => {
      asked.push(url);
      return answer();
    },
  });
  made.connectWebSocket();
  made.env.sockets[0].opens();
  await settled();
  assert.deepEqual(asked, []);
});

test("the server's answer to the question keeps the WebSocket", () => {
  const made = connected();
  const open = made.env.sockets[0];
  made.env.advance(PING);
  made.env.advance(PONG - 1000);
  open.says({ event: "pong" });
  made.env.advance(PONG);
  assert.equal(open.closed, false);
  assert.equal(made.socket(), open);
  assert.equal(made.connected(), true);
  // Asked again an interval after the answer.
  made.env.advance(PING - PONG);
  assert.deepEqual(open.sent, ["ping", "ping"]);
});

test("anything else the server sends counts as its answer too", () => {
  const made = connected();
  const open = made.env.sockets[0];
  made.env.advance(PING);
  open.says({ event: "refresh" });
  assert.ok(made.env.calls.includes("refreshCurrentList"));
  made.env.advance(PONG);
  assert.equal(open.closed, false);
});

test("no answer to the question: the WebSocket is given up and another tried", () => {
  const made = connected({ fetch: noAnswer([]) });
  const dead = made.env.sockets[0];
  made.env.advance(PING + PONG);
  assert.equal(made.connected(), false);
  assert.equal(made.env.banner.hidden, false);
  assert.equal(dead.closed, true);
  // The first new try comes a second later.
  made.env.advance(1000);
  assert.equal(made.env.sockets.length, 2);
});

test("a message on the WebSocket while the server is taken for silent does not bring the page back", () => {
  // An answer over HTTP does (serverFetch).
  const made = connected();
  made.serverSilent();
  assert.equal(made.connected(), false);
  made.env.sockets[0].says({ event: "pong" });
  made.env.sockets[0].says({ event: "hello", page_version: "" });
  assert.equal(made.connected(), false);
  assert.equal(made.env.banner.hidden, false);
});

test("the greeting names the version of the page the server has", () => {
  const made = connected();
  made.env.sockets[0].says({ event: "hello", page_version: "abc" });
  assert.ok(made.env.calls.includes("version abc"));
});

test("a WebSocket the server closes: the server is asked, and tried again", async () => {
  const asked = [];
  const made = connected({
    fetch: async (url) => {
      asked.push(url);
      return answer();
    },
  });
  made.env.sockets[0].closes();
  assert.equal(made.socket(), null);
  assert.deepEqual(asked, ["/api/status"]);
  // Until the WebSocket is back the list is asked for at intervals.
  assert.ok(made.env.calls.includes("startPolling"));
  made.env.advance(1000);
  assert.equal(made.env.sockets.length, 2);
});

test("a WebSocket that has not opened by its deadline is closed", () => {
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: noAnswer([]),
  });
  made.connectWebSocket();
  const slow = made.env.sockets[0];
  made.env.advance(9999);
  assert.equal(slow.closed, false);
  made.env.advance(1);
  assert.equal(slow.closed, true);
  assert.equal(made.socket(), null);
});

test("a WebSocket that opened in time is left alone at that deadline", () => {
  const made = connected();
  const open = made.env.sockets[0];
  // The server goes on answering meanwhile.
  for (let passed = 0; passed < 10000; passed += 2000) {
    made.env.advance(2000);
    open.says({ event: "pong" });
  }
  assert.equal(open.closed, false);
  assert.equal(made.socket(), open);
});

test("an old WebSocket's late close does not disturb the one after it", () => {
  const made = connected();
  const first = made.env.sockets[0];
  const late = first.onclose;
  made.disconnectWebSocket();
  made.connectWebSocket();
  const second = made.env.sockets[1];
  second.opens();
  late();
  assert.equal(made.socket(), second);
  made.env.advance(PING);
  assert.deepEqual(second.sent, ["ping"]);
});

// --- Trying again while the server is silent ---

test("a silent server is asked after 1, 2 and 4 seconds, then every 5 while the page is in view", () => {
  // The WebSocket never opens and no request is answered.
  const asked = [];
  const hangs = noAnswer([]);
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: (url, opts) => {
      asked.push(made.env.now / 1000);
      return hangs(url, opts);
    },
  });
  made.scheduleReconnect();
  made.env.advance(200000);
  assert.deepEqual(asked.slice(0, 8), [1, 3, 7, 12, 17, 22, 27, 32]);
  // A WebSocket that hangs while it connects is closed at its deadline,
  // and another is opened at the next try.
  assert.ok(made.env.sockets.length >= 5, made.env.sockets.length + " tried");
  assert.equal(
    made.env.sockets.filter((tried) => !tried.closed).length <= 1,
    true,
  );
});

test("out of view the waits go on doubling, up to 30 seconds", () => {
  // The browser holds a hidden page's timers back anyway.
  const asked = [];
  const hangs = noAnswer([]);
  const made = page({
    connected: false,
    ownSockets: true,
    hidden: true,
    fetch: (url, opts) => {
      asked.push(made.env.now / 1000);
      return hangs(url, opts);
    },
  });
  made.scheduleReconnect();
  made.env.advance(200000);
  assert.deepEqual(asked.slice(0, 8), [1, 3, 7, 15, 31, 61, 91, 121]);
});

test("back in view the tries start short again", () => {
  const asked = [];
  const hangs = noAnswer([]);
  const made = page({
    connected: false,
    ownSockets: true,
    hidden: true,
    fetch: (url, opts) => {
      if (url === "/api/status") asked.push(made.env.now / 1000);
      return hangs(url, opts);
    },
  });
  made.scheduleReconnect();
  made.env.advance(100000); // tries at 1, 3, 7, 15, 31, 61 and 91; the next is due at 121
  asked.length = 0;
  made.env.document.hidden = false;
  made.pageViewChanged();
  // The try that was waiting is dropped: nothing is due at 121 s.
  assert.equal(
    made.env.timers.some((timer) => timer.at === 121000),
    false,
  );
  made.env.advance(40000);
  // From the return at 100 s: after 1, 2 and 4 seconds, then every 5,
  // one try at a time.
  assert.deepEqual(asked, [101, 103, 107, 112, 117, 122, 127, 132, 137]);
});

test("a page that goes out of view goes over to the long waits", () => {
  // The common order on a phone: in view, the server falls silent, the
  // phone is put away.
  const asked = [];
  const hangs = noAnswer([]);
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: (url, opts) => {
      if (url === "/api/status") asked.push(made.env.now / 1000);
      return hangs(url, opts);
    },
  });
  made.scheduleReconnect();
  made.env.advance(30000);
  made.env.document.hidden = true;
  made.pageViewChanged();
  made.env.advance(100000);
  assert.deepEqual(asked, [1, 3, 7, 12, 17, 22, 27, 32, 62, 92, 122]);
});

// A page in view whose server answers over HTTP while no WebSocket can
// be opened: each one made is closed at once. Returns the page and the
// times, in seconds, at which WebSockets were made.
function noWebSocket(options) {
  const made = page(
    Object.assign({ ownSockets: true, fetch: async () => answer() }, options),
  );
  const times = [];
  made.runFor = (milliseconds) => {
    for (let passed = 0; passed <= milliseconds; passed += 100) {
      for (const tried of made.env.sockets) {
        if (tried.readyState === 0) {
          times.push(Math.round(made.env.now / 100) / 10);
          tried.closes();
        }
      }
      if (passed < milliseconds) made.env.advance(100);
    }
  };
  made.connectWebSocket();
  return { made: made, times: times };
}

test("a server that answers while no WebSocket opens is tried at the long waits", () => {
  // The short waits are for a silent server: here the list is read at
  // intervals meanwhile, and every try is a request to a healthy server.
  const { made, times } = noWebSocket();
  made.runFor(100000);
  assert.deepEqual(times, [0, 1, 3, 7, 15, 31, 61, 91]);
  assert.equal(made.connected(), true);
});

test("the reads at intervals keep their beat through those tries", () => {
  const { made } = noWebSocket({ polling: true });
  made.runFor(40000);
  assert.equal(made.env.calls.includes("startPolling"), false);
  const { made: idle } = noWebSocket();
  idle.runFor(1000);
  assert.ok(idle.env.calls.includes("startPolling"));
});

test("when that server falls silent the tries start short again", () => {
  const { made, times } = noWebSocket();
  made.runFor(100000); // the next try is due at 121 s
  times.length = 0;
  made.serverSilent();
  made.runFor(20000);
  assert.deepEqual(times, [101, 103, 107, 112, 117]);
});

test("back in view while the server answers, the waits are not started over", () => {
  const { made, times } = noWebSocket();
  made.runFor(100000); // the next try is due at 121 s
  times.length = 0;
  made.env.document.hidden = true;
  made.pageViewChanged();
  made.env.document.hidden = false;
  made.pageViewChanged();
  made.runFor(40000);
  // One try at once on the return, and the one that was waiting.
  assert.deepEqual(times, [100, 121]);
});

test("each try asks the server over HTTP as well, for no stored answer", () => {
  const asked = [];
  const how = [];
  const hangs = noAnswer([]);
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: (url, opts) => {
      asked.push(url);
      how.push(opts.cache);
      return hangs(url, opts);
    },
  });
  made.scheduleReconnect();
  made.env.advance(1000);
  assert.deepEqual(asked, ["/api/status"]);
  assert.deepEqual(how, ["no-store"]);
  made.env.advance(2000);
  assert.equal(asked.length, 2);
});

test("a WebSocket that hangs while it connects does not stop the tries", () => {
  // It neither opens nor closes of itself; only its deadline ends it.
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: noAnswer([]),
  });
  made.scheduleReconnect();
  made.env.advance(1000);
  assert.equal(made.env.sockets.length, 1);
  assert.ok(made.env.timers.length >= 2, "the next try is already set");
});

test("without a network nothing is tried", () => {
  const made = page({
    connected: false,
    ownSockets: true,
    deviceOnline: false,
    fetch: noAnswer([]),
  });
  made.scheduleReconnect();
  made.env.advance(120000);
  assert.equal(made.env.sockets.length, 0);
});

test("once the server answers the tries end", async () => {
  let up = false;
  const asked = [];
  const hangs = noAnswer([]);
  const made = page({
    connected: false,
    ownSockets: true,
    fetch: (url, opts) => {
      asked.push(url);
      return up ? Promise.resolve(answer()) : hangs(url, opts);
    },
  });
  made.scheduleReconnect();
  made.env.advance(1000);
  up = true;
  made.env.advance(2000);
  // The try at 3 s is answered over HTTP.
  for (let i = 0; i < 6; i++) await null;
  assert.equal(made.connected(), true);
  made.env.sockets[made.env.sockets.length - 1].opens();
  const sockets = made.env.sockets.length;
  const requests = asked.length;
  // Up to the first question over the WebSocket nothing more is tried.
  made.env.advance(PING - 1000);
  assert.equal(made.env.sockets.length, sockets);
  assert.equal(asked.length, requests);
});

test("a WebSocket closed on purpose leaves nothing behind", () => {
  const made = connected();
  const open = made.env.sockets[0];
  made.env.advance(PING);
  made.disconnectWebSocket();
  assert.equal(open.closed, true);
  assert.equal(made.socket(), null);
  assert.deepEqual(made.env.timers, []);
  assert.equal(made.connected(), true);
  assert.equal(made.env.sockets.length, 1);
});

// --- Out of view and back ---

test("a page that goes out of view puts the task sheet's waiting edit into the queue", () => {
  // It may not come back: the edit is not left in the page alone.
  const made = connected();
  made.env.document.hidden = true;
  made.pageViewChanged();
  assert.ok(made.env.calls.includes("flushPendingItemFields"));
  made.env.calls.length = 0;
  made.env.document.hidden = false;
  made.pageViewChanged();
  assert.equal(made.env.calls.includes("flushPendingItemFields"), false);
});

test("a page that goes out of view stops asking", () => {
  const made = connected();
  const open = made.env.sockets[0];
  made.env.advance(PING);
  made.env.document.hidden = true;
  made.pageViewChanged();
  made.env.advance(600000);
  assert.deepEqual(open.sent, ["ping"]);
  assert.equal(open.closed, false);
  assert.equal(made.connected(), true);
  assert.ok(made.env.calls.includes("stopPolling"));
});

test("a page that comes back into view asks at once", () => {
  const made = connected({ fetch: noAnswer([]) });
  const open = made.env.sockets[0];
  made.env.document.hidden = true;
  made.pageViewChanged();
  made.env.document.hidden = false;
  made.pageViewChanged();
  assert.deepEqual(open.sent, ["ping"]);
  assert.ok(made.env.calls.includes("refreshCurrentList"));
  // The server went while the page was out of view.
  made.env.advance(PONG);
  assert.equal(made.connected(), false);
});

test("back in view without a WebSocket, one is opened", () => {
  const made = page({ ownSockets: true, fetch: async () => answer() });
  made.pageViewChanged();
  assert.equal(made.env.sockets.length, 1);
  assert.ok(made.env.calls.includes("startPolling"));
});

// --- Stored tasks under a page that counts the server as there ---

function list(ids, headers) {
  return new Response(
    JSON.stringify({ items: ids.map((id) => ({ id: id })) }),
    { status: 200, headers: headers || {} },
  );
}

// Lets what was waiting on a promise go on.
const settled = () => new Promise((resolve) => setImmediate(resolve));

test("the server's own tasks are not read again", async () => {
  let reads = 0;
  const made = page({
    ownRefresh: true,
    fetch: async () => {
      reads += 1;
      return list(["new"]);
    },
  });
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, ["new"]);
  assert.ok(made.env.calls.includes("markSynced"));
  made.env.advance(60000);
  await settled();
  assert.equal(reads, 1);
});

test("stored tasks that leave the server silent are not read again here", async () => {
  // The server is asked and gives no answer: the notice shows, and the
  // tries for a silent server take over.
  const made = page({
    ownRefresh: true,
    ownProbe: true,
    fetch: async () => list(["old"], FROM_STORE),
  });
  await made.refreshCurrentList();
  await settled();
  assert.equal(made.connected(), false);
  assert.deepEqual(made.env.drawn, ["old"]);
  assert.equal(made.env.calls.includes("markSynced"), false);
  assert.equal(made.env.calls.includes("storeListAnswer"), false);
  // The read set for a page still counted as connected does nothing
  // once it is not.
  made.env.advance(60000);
  await settled();
  assert.deepEqual(made.env.drawn, ["old"]);
});

test("stored tasks under a page still counted as connected are read again", async () => {
  // The service worker gave the stored list for a read the server was
  // slow to answer; meanwhile the server said something else.
  let give;
  let reads = 0;
  const made = page({
    ownRefresh: true,
    fetch: () =>
      ++reads === 1
        ? new Promise((resolve) => {
            give = () => resolve(list(["old"], FROM_STORE));
          })
        : Promise.resolve(list(["new"])),
  });
  const first = made.refreshCurrentList();
  made.serverAnswered(); // the greeting on a WebSocket just opened
  give();
  await first;
  assert.equal(made.connected(), true);
  assert.deepEqual(made.env.drawn, ["old"]);

  made.env.advance(AGAIN - 1);
  await settled();
  assert.equal(reads, 1);
  made.env.advance(1);
  await settled();
  assert.equal(reads, 2);
  assert.deepEqual(made.env.drawn, ["old", "new"]);
  assert.ok(made.env.calls.includes("markSynced"));
  // And that is the end of it.
  made.env.advance(60000);
  await settled();
  assert.equal(reads, 2);
});

test("they are read again for as long as stored ones come back", async () => {
  let reads = 0;
  let heard = () => {};
  const made = page({
    ownRefresh: true,
    fetch: async () => {
      reads += 1;
      heard(); // the server says something else during each read
      return reads < 4 ? list(["old"], FROM_STORE) : list(["new"]);
    },
  });
  heard = () => made.serverAnswered();
  await made.refreshCurrentList();
  for (let i = 0; i < 5; i++) {
    made.env.advance(AGAIN);
    await settled();
  }
  assert.equal(reads, 4);
  assert.equal(made.env.drawn[made.env.drawn.length - 1], "new");
});

test("a read given up under a page still counted as connected is made again", async () => {
  let reads = 0;
  const hangs = noAnswer([]);
  const made = page({
    ownRefresh: true,
    fetch: (url, opts) =>
      ++reads === 1 ? hangs(url, opts) : Promise.resolve(list(["new"])),
  });
  const first = made.refreshCurrentList();
  made.env.advance(5000);
  made.serverAnswered();
  made.env.advance(5000);
  await first;
  assert.equal(made.connected(), true);
  // What the device kept is shown meanwhile.
  assert.deepEqual(made.env.drawn, ["kept"]);
  made.env.advance(AGAIN);
  await settled();
  assert.deepEqual(made.env.drawn, ["kept", "new"]);
});

test("a list the server refuses is not asked for again", async () => {
  for (const status of [401, 404, 500]) {
    let reads = 0;
    const made = page({
      ownRefresh: true,
      fetch: async () => {
        reads += 1;
        return answer({}, status);
      },
    });
    await made.refreshCurrentList();
    made.env.advance(60000);
    await settled();
    assert.equal(reads, 1, "after a " + status);
  }
});

test("the PIN screen is not brought up again by a read that was waiting", async () => {
  let reads = 0;
  let heard = () => {};
  const made = page({
    ownRefresh: true,
    fetch: async () => {
      reads += 1;
      heard();
      return list(["old"], FROM_STORE);
    },
  });
  heard = () => made.serverAnswered();
  await made.refreshCurrentList();
  // The list is due to be read again in a second.
  assert.ok(made.env.timers.some((timer) => timer.at === AGAIN));
  made.showLoginScreen();
  made.env.advance(60000);
  await settled();
  assert.equal(reads, 1);
});

test("a WebSocket that opens while the list comes from the store ends with the server's list", async () => {
  // The server is back: the WebSocket opens and greets, the server is
  // asked and answers, but the read that follows is answered from the
  // store first.
  let give;
  let reads = 0;
  const made = page({
    connected: false,
    ownSockets: true,
    ownRefresh: true,
    fetch: (url) => {
      if (url !== "/api/lists/list-1") return Promise.resolve(answer());
      return ++reads === 1
        ? new Promise((resolve) => {
            give = () => resolve(list(["old"], FROM_STORE));
          })
        : Promise.resolve(list(["new"]));
    },
  });
  made.connectWebSocket();
  const opened = made.env.sockets[0];
  opened.opens();
  opened.says({ event: "hello", page_version: "" });
  await settled();
  assert.equal(made.connected(), true);
  give();
  await settled();
  assert.equal(made.connected(), true);
  assert.deepEqual(made.env.drawn, ["old"]);
  made.env.advance(AGAIN);
  await settled();
  assert.equal(made.connected(), true);
  assert.equal(made.env.drawn[made.env.drawn.length - 1], "new");
});

// --- How quickly ---

test("a server that falls silent is noticed within 8 seconds, one that is back within 5", () => {
  assert.equal(PING, 5000);
  assert.equal(PONG, 3000);
  assert.equal(numberOf("WS_MAX_DELAY_IN_VIEW"), 5000);
  // Stored tasks under a connected page are read again after 3 s: not
  // sooner than the service worker gives a stored answer for a read the
  // server keeps waiting, so that such reads do not add up.
  assert.equal(AGAIN, 3000);
  const worker = fs
    .readFileSync(
      path.join(
        __dirname,
        "..",
        "..",
        "src",
        "pytodo_qt",
        "web",
        "static",
        "sw.js",
      ),
      "utf8",
    )
    .replace(/\r\n/g, "\n");
  assert.ok(AGAIN >= Number(/var STORED_AFTER = (\d+);/.exec(worker)[1]));
  assert.equal(numberOf("WS_MAX_DELAY"), 30000);
});

// --- Behind the PIN screen ---
//
// The device holds no token the server accepts: whatever the page
// asked would be refused, and each refusal would come back to the PIN
// screen. Nothing tries the server until a PIN has been accepted.

// A server that knows one token: a read without it is refused, and the
// right PIN is answered with it. Every request is listed in sent, with
// the token it carried.
function pairingServer(sent, options) {
  const state = Object.assign({ up: true }, options);
  const network = async (url, opts) => {
    const carried = ((opts && opts.headers) || {}).Authorization || "none";
    sent.push(
      (opts && opts.method ? opts.method + " " : "") + url + " " + carried,
    );
    if (!state.up) throw new TypeError("Failed to fetch");
    if (url === "/api/auth") {
      return new Response(JSON.stringify({ token: "new-token" }), {
        status: 200,
      });
    }
    if (carried !== "Bearer new-token") return answer({}, 401);
    return url.startsWith("/api/lists/") ? list(["new"]) : answer();
  };
  network.state = state;
  return network;
}

// A page that has started, with the PIN screen up: its own reads,
// WebSockets and PIN screen, and no token.
function atPinScreen(options) {
  const sent = [];
  const network = pairingServer(sent);
  const made = page(
    Object.assign(
      { token: "", ownRefresh: true, ownSockets: true, fetch: network },
      options,
    ),
  );
  made.showLoginScreen();
  // What is typed once the screen is up.
  if (options && options.pin) made.env.pinInput.value = options.pin;
  sent.length = 0;
  return { made: made, sent: sent, server: network.state };
}

test("the right PIN starts the page, and nothing is asked before the token is held", async () => {
  // The page took the server for silent: its answer to the PIN is the
  // first it hears of it again.
  const { made, sent } = atPinScreen({ connected: false, pin: "123456" });
  await made.signIn();
  await settled();
  made.env.advance(2000);
  await settled();
  assert.deepEqual(sent, ["/api/status none", "POST /api/auth none"]);
  assert.equal(made.pinScreenUp(), false);
  assert.ok(made.env.calls.includes("init"));
  assert.equal(made.connected(), true);
  // No WebSocket without the token either: the start that follows
  // opens one with it.
  assert.equal(made.env.sockets.length, 0);
});

test("a PIN sent to a server that is gone starts nothing behind the PIN screen", async () => {
  const { made, sent, server } = atPinScreen({ pin: "123456" });
  server.up = false;
  await made.signIn();
  assert.equal(
    made.env.pinError.textContent,
    "Can't reach the server. Try again when it is back.",
  );
  assert.equal(made.connected(), false);
  assert.deepEqual(made.env.timers, []);
  // The server comes back; the page leaves it alone, and what is typed.
  server.up = true;
  made.env.advance(60000);
  await settled();
  // The read that came first got no answer: the PIN was not sent.
  assert.deepEqual(sent, ["/api/status none"]);
  assert.equal(made.env.sockets.length, 0);
  assert.equal(made.env.pinInput.value, "123456");
  assert.equal(
    made.env.pinError.textContent,
    "Can't reach the server. Try again when it is back.",
  );
});

test("then the right PIN starts the page", async () => {
  const { made, sent, server } = atPinScreen({ pin: "123456" });
  server.up = false;
  await made.signIn();
  server.up = true;
  await made.signIn();
  await settled();
  made.env.advance(2000);
  await settled();
  assert.deepEqual(sent, [
    "/api/status none",
    "/api/status none",
    "POST /api/auth none",
  ]);
  assert.equal(made.pinScreenUp(), false);
  assert.equal(made.env.pinError.textContent, "");
});

test("a page that starts without the server brings the PIN screen up when the server refuses, and then is still", async () => {
  // No token, no server: the page started, and goes on trying.
  const sent = [];
  const network = pairingServer(sent, { up: false });
  const made = page({
    token: "",
    connected: false,
    ownRefresh: true,
    ownSockets: true,
    fetch: network,
  });
  made.scheduleReconnect();
  network.state.up = true;
  made.env.advance(1000);
  await settled();
  // The server refuses a WebSocket without a token.
  made.env.sockets.forEach((tried) => tried.closes());
  await settled();
  assert.equal(made.pinScreenUp(), true);

  made.env.pinInput.value = "123";
  const requests = sent.length;
  const sockets = made.env.sockets.length;
  made.env.advance(60000);
  await settled();
  assert.equal(sent.length, requests);
  assert.equal(made.env.sockets.length, sockets);
  assert.equal(made.env.pinInput.value, "123");
  const polling = made.env.calls.filter((name) => name.endsWith("Polling"));
  assert.equal(polling[polling.length - 1], "stopPolling");
});

test("the PIN screen empties its field when it comes up, not when it is up", () => {
  const made = page({ token: "", ownRefresh: true });
  made.env.pinInput.value = "left from before";
  made.env.pinError.textContent = "Invalid PIN";
  made.showLoginScreen();
  assert.equal(made.env.pinInput.value, "");
  assert.equal(made.env.pinError.textContent, "");
  made.env.pinInput.value = "1234";
  made.env.pinError.textContent = "Invalid PIN";
  made.showLoginScreen();
  assert.equal(made.env.pinInput.value, "1234");
  assert.equal(made.env.pinError.textContent, "Invalid PIN");
  made.hideLoginScreen();
  made.showLoginScreen();
  assert.equal(made.env.pinInput.value, "");
});

test("a read refused for a token the device no longer holds does not bring the PIN screen back", async () => {
  // Sent before the PIN was accepted, answered after.
  let refuse;
  const made = page({
    token: "",
    ownRefresh: true,
    fetch: () =>
      new Promise((resolve) => {
        refuse = () => resolve(answer({}, 401));
      }),
  });
  const read = made.apiAnswer("/lists");
  made.env.localStorage.setItem("pytodo_auth_token", "new-token");
  refuse();
  await assert.rejects(read, { status: 401 });
  assert.equal(made.pinScreenUp(), false);
});

test("a read refused for the token the device holds brings the PIN screen up", async () => {
  const made = page({ ownRefresh: true, fetch: async () => answer({}, 401) });
  await assert.rejects(made.apiAnswer("/lists"), { status: 401 });
  assert.equal(made.pinScreenUp(), true);
});

test("behind the PIN screen no WebSocket is opened and no try is set", () => {
  const { made } = atPinScreen();
  made.connectWebSocket();
  made.scheduleReconnect();
  assert.equal(made.env.sockets.length, 0);
  assert.deepEqual(made.env.timers, []);
  // Nor when the server is heard from, or lost.
  made.serverSilent();
  made.serverAnswered();
  assert.equal(made.env.sockets.length, 0);
  assert.deepEqual(made.env.timers, []);
  assert.equal(made.env.calls.includes("replayOfflineQueue"), false);
});

test("a page that comes back into view behind the PIN screen asks nothing", async () => {
  const { made, sent } = atPinScreen();
  made.env.document.hidden = true;
  made.pageViewChanged();
  made.env.document.hidden = false;
  made.pageViewChanged();
  await settled();
  assert.deepEqual(sent, []);
  assert.equal(made.env.sockets.length, 0);
});

test("once the PIN screen is gone the page tries the server as before", () => {
  const { made } = atPinScreen();
  made.hideLoginScreen();
  made.connectWebSocket();
  assert.equal(made.env.sockets.length, 1);
});

test("a token refused in mid-use closes the WebSocket and stops asking over it", async () => {
  // The device was removed at the desktop while its page was open.
  const made = connected({
    ownRefresh: true,
    fetch: async () => answer({}, 401),
  });
  const open = made.env.sockets[0];
  await assert.rejects(made.apiAnswer("/lists"), { status: 401 });
  assert.equal(made.pinScreenUp(), true);
  assert.equal(open.closed, true);
  assert.equal(made.socket(), null);
  // No question over the WebSocket is left to be put, and no try.
  made.env.advance(60000);
  await settled();
  assert.deepEqual(open.sent, []);
  assert.equal(made.env.sockets.length, 1);
});

// --- A WebSocket that answers, and a read that came to nothing ---
//
// The two say opposite things of the same server. The server is asked
// over HTTP, and that answer decides: the WebSocket is no witness that
// the server is reached (#120).

// A page with an open WebSocket, whose own question to the server is
// put through the network given.
const underWebSocket = (network) => {
  const open = socket();
  const asked = [];
  const made = page({
    socket: open,
    ownProbe: true,
    fetch: (url, opts) => {
      asked.push(url);
      return network(url, opts);
    },
  });
  return { made: made, open: open, asked: asked };
};
const STATUS = "/api/status";

test("a stored answer under an open WebSocket puts the question to the server, not to the WebSocket", async () => {
  const { made, open, asked } = underWebSocket(async (url) =>
    url === STATUS ? answer() : answer(FROM_STORE),
  );
  await made.serverFetch("/api/lists/1", {});
  await settled();
  assert.deepEqual(asked, ["/api/lists/1", STATUS]);
  assert.deepEqual(open.sent, []);
  // The server answered: it is there.
  assert.equal(made.connected(), true);
  assert.equal(open.closed, false);
});

test("no answer to that question: the server is silent, and the WebSocket is kept", async () => {
  const { made, open } = underWebSocket(async () => answer(FROM_STORE));
  await made.serverFetch("/api/lists/1", {});
  await settled();
  assert.equal(made.connected(), false);
  assert.equal(made.env.banner.hidden, false);
  assert.equal(open.closed, false);
  assert.deepEqual(open.sent, []);
});

test("the question is put once, however many reads come to nothing", async () => {
  const hangs = noAnswer([]);
  const { made, asked } = underWebSocket((url, opts) =>
    url === STATUS ? hangs(url, opts) : Promise.resolve(answer(FROM_STORE)),
  );
  await made.serverFetch("/api/lists/1", {});
  made.env.advance(2500);
  await made.serverFetch("/api/lists/1", {});
  await made.serverFetch("/api/lists/2", {});
  await settled();
  assert.deepEqual(
    asked.filter((url) => url === STATUS),
    [STATUS],
  );
  // Its deadline is not moved by the later reads.
  made.env.advance(2499);
  await settled();
  assert.equal(made.connected(), true);
  made.env.advance(1);
  await settled();
  assert.equal(made.connected(), false);
});

test("a question that was answered is put again for the next read that comes to nothing", async () => {
  const { made, asked } = underWebSocket(async (url) =>
    url === STATUS ? answer() : answer(FROM_STORE),
  );
  await made.serverFetch("/api/lists/1", {});
  await settled();
  await made.serverFetch("/api/lists/1", {});
  await settled();
  assert.deepEqual(
    asked.filter((url) => url === STATUS),
    [STATUS, STATUS],
  );
});

test("a request that fails under an open WebSocket puts the question too", async () => {
  const { made, open, asked } = underWebSocket(async (url) => {
    if (url === STATUS) return answer();
    throw new TypeError("Failed to fetch");
  });
  await assert.rejects(made.serverFetch("/api/lists/1", {}));
  await settled();
  assert.deepEqual(asked, ["/api/lists/1", STATUS]);
  assert.equal(made.connected(), true);
  assert.deepEqual(open.sent, []);
});

test("a read given up under an open WebSocket puts the question too", async () => {
  const { made, open, asked } = underWebSocket(noAnswer([]));
  const read = made.serverFetch("/api/lists/1", {});
  made.env.advance(10000);
  await assert.rejects(read, { name: "AbortError" });
  await settled();
  assert.deepEqual(asked, ["/api/lists/1", STATUS]);
  assert.equal(made.connected(), true);
  assert.deepEqual(open.sent, []);
  made.env.advance(5000);
  await settled();
  assert.equal(made.connected(), false);
});

test("without a WebSocket the rule is the same: asked, and silent with no answer", async () => {
  const asked = [];
  const made = page({
    ownProbe: true,
    fetch: async (url) => {
      asked.push(url);
      return answer(FROM_STORE);
    },
  });
  await made.serverFetch("/api/lists/1", {});
  await settled();
  assert.deepEqual(asked, ["/api/lists/1", STATUS]);
  assert.equal(made.connected(), false);
});

test("a WebSocket is no witness, open or still connecting", async () => {
  for (const state of [0, 1]) {
    const waiting = socket();
    waiting.readyState = state;
    const made = page({
      socket: waiting,
      ownProbe: true,
      fetch: async () => answer(FROM_STORE),
    });
    await made.serverFetch("/api/lists/1", {});
    await settled();
    assert.equal(made.connected(), false);
    assert.deepEqual(waiting.sent, []);
  }
});

// --- The changes not yet sent ---

test("the queue is sent after a read has reached the server, not before", async () => {
  // A browser that found the server gone fails a change at once, until
  // a read has reached the server again.
  const seen = [];
  const made = page({
    ownQueue: true,
    queue: [{ path: "/items/1/toggle" }],
    fetch: async (url, opts) => {
      seen.push(url + " " + opts.cache + " " + opts.headers.Authorization);
      return answer();
    },
  });
  await made.replayOfflineQueue();
  assert.deepEqual(seen, ["/api/status no-store Bearer token"]);
  assert.ok(made.env.calls.includes("sendQueuedChanges"));
});

test("with no answer to that read the queue stays, and is sent when the server is found again", async () => {
  let up = false;
  let reads = 0;
  const made = page({
    ownQueue: true,
    queue: [{ path: "/items/1/toggle" }],
    fetch: async () => {
      reads += 1;
      if (!up) throw new TypeError("Failed to fetch");
      return answer();
    },
  });
  await made.replayOfflineQueue();
  assert.equal(made.env.calls.includes("sendQueuedChanges"), false);
  assert.equal(made.connected(), false);
  // A run asked for while the server is taken for silent asks nothing:
  // the page is trying the server already, and sends when it answers.
  await made.replayOfflineQueue();
  assert.equal(reads, 1);
  up = true;
  made.serverAnswered();
  await settled();
  await settled();
  assert.ok(made.env.calls.includes("sendQueuedChanges"));
});

test("the server refuses the device at that read: the PIN screen, and the changes are kept", async () => {
  // Kept quietly before, with no PIN screen: the queue was tried again
  // and again with a token the server no longer took.
  const made = page({
    ownQueue: true,
    queue: [{ path: "/items/1/toggle" }],
    fetch: async () => answer({}, 401),
  });
  await made.replayOfflineQueue();
  assert.equal(made.env.calls.includes("sendQueuedChanges"), false);
  assert.ok(made.env.calls.includes("showLoginScreen"));
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), null);
  assert.equal(made.env.queue.length, 1);
});

test("a refusal that is not the server's own at that read is no refusal of the device", async () => {
  const marked = { "X-Pytodo-Source": "store", "X-Pytodo-Stored-At": "0" };
  const made = page({
    ownQueue: true,
    queue: [{ path: "/items/1/toggle" }],
    fetch: async () => answer(marked, 401),
  });
  await made.replayOfflineQueue();
  assert.equal(made.env.calls.includes("showLoginScreen"), false);
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), "token");
});

test("a run that ends says so, whether or not it sent anything", async () => {
  // Whoever waits to hear of a change is told then (queueRunsEnded).
  for (const queue of [[], [{ path: "/items/1/toggle" }]]) {
    const made = page({
      ownQueue: true,
      queue: queue,
      fetch: async () => answer(),
    });
    await made.replayOfflineQueue();
    assert.deepEqual(
      made.env.calls.filter((name) => name === "queueRunsEnded"),
      ["queueRunsEnded"],
    );
  }
});

test("an empty queue asks nothing", async () => {
  let asked = 0;
  const made = page({
    ownQueue: true,
    queue: [],
    fetch: async () => {
      asked += 1;
      return answer();
    },
  });
  await made.replayOfflineQueue();
  assert.equal(asked, 0);
});

test("the regular question over the WebSocket keeps its beat through a read that came to nothing", async () => {
  // In a page in view the next regular question is always waiting. It
  // is of the WebSocket, and is neither brought forward nor dropped.
  const { made, open } = underWebSocket(async (url) =>
    url === STATUS ? answer() : answer(FROM_STORE),
  );
  made.waitToPing();
  made.env.advance(1000);
  await made.serverFetch("/api/lists/1", {});
  await settled();
  assert.deepEqual(open.sent, []);
  made.env.advance(PING - 1000);
  assert.deepEqual(open.sent, ["ping"]);
  assert.equal(made.connected(), true);
});

test("an answer whose body is cut off under an open WebSocket puts the question", async () => {
  let reads = 0;
  const { made, open, asked } = underWebSocket((url, opts) => {
    reads += 1;
    if (reads > 1) return Promise.resolve(answer());
    return Promise.resolve({
      status: 200,
      ok: true,
      headers: new Headers(),
      json: () =>
        new Promise((resolve, reject) => {
          opts.signal.addEventListener("abort", () =>
            reject(
              new DOMException("The operation was aborted.", "AbortError"),
            ),
          );
        }),
    });
  });
  const read = made.apiAnswer("/lists/1");
  await settled();
  made.env.advance(10000);
  await assert.rejects(read, { name: "AbortError" });
  await settled();
  assert.deepEqual(asked, ["/api/lists/1", STATUS]);
  assert.equal(made.connected(), true);
  assert.deepEqual(open.sent, []);
});

test("a list the service worker has nothing stored for is read again", async () => {
  // Its made-up answer is not the server's refusal: under a WebSocket
  // that answers, nothing else would read the list again.
  let reads = 0;
  let heard = () => {};
  const made = page({
    ownRefresh: true,
    fetch: async () => {
      reads += 1;
      heard();
      return reads === 1
        ? answer({ "X-Pytodo-Source": "none" }, 503)
        : list(["new"]);
    },
  });
  heard = () => made.serverAnswered();
  await made.refreshCurrentList();
  assert.equal(made.connected(), true);
  assert.deepEqual(made.env.drawn, ["kept"]);
  made.env.advance(AGAIN);
  await settled();
  assert.equal(reads, 2);
  assert.deepEqual(made.env.drawn, ["kept", "new"]);
});

// --- The queue's own tries ---
//
// The queue is sent when the server is found again and when a WebSocket
// opens. Under a WebSocket that goes on answering neither happens.

// A connected page with an open WebSocket and changes not yet sent.
// reads lists the times, in seconds, of the reads that go before a
// sending.
function withQueue(options) {
  const reads = [];
  const state = { up: true };
  const made = page(
    Object.assign(
      {
        ownQueue: true,
        socket: socket(),
        queue: [{ path: "/items/1/toggle" }],
        fetch: async (url) => {
          if (url === "/api/status") reads.push(made.env.now / 1000);
          if (!state.up) throw new TypeError("Failed to fetch");
          return answer();
        },
      },
      options,
    ),
  );
  return { made: made, reads: reads, server: state };
}

async function pass(made, milliseconds) {
  // The WebSocket goes on answering meanwhile.
  for (let passed = 0; passed < milliseconds; passed += 500) {
    made.env.advance(500);
    made.waitToPing();
    await settled();
  }
}

test("a sending whose read got no answer leaves the server silent, though its WebSocket answers", async () => {
  // That read is the question itself. The queue is sent when the
  // server is found again (resumeWithServer), not at the 3 s of a
  // sending that left changes behind.
  const { made, reads, server } = withQueue();
  server.up = false;
  await made.replayOfflineQueue();
  assert.equal(made.env.calls.includes("sendQueuedChanges"), false);
  assert.equal(made.connected(), false);
  server.up = true;
  await pass(made, 30000);
  assert.deepEqual(reads, [0]);
  assert.equal(made.env.calls.includes("sendQueuedChanges"), false);
});

test("changes the server keeps refusing for now are tried at growing waits", async () => {
  // The sending leaves them in the queue.
  const { made, reads } = withQueue();
  await made.replayOfflineQueue();
  await pass(made, 300000);
  assert.deepEqual(reads.slice(0, 8), [0, 3, 9, 21, 45, 93, 153, 213]);
});

test("a queue that has been sent is left alone, and the waits start short again", async () => {
  const { made, reads } = withQueue();
  let sendings = 0;
  made.env.sends = () => {
    sendings += 1;
    if (sendings === 3) made.env.queue.length = 0;
  };
  await made.replayOfflineQueue();
  await pass(made, 120000);
  assert.deepEqual(reads, [0, 3, 9]);
  // A change queued later is tried after 3 s, not after the long wait.
  made.env.sends = null;
  made.env.queue.push({ path: "/items/2/toggle" });
  await made.replayOfflineQueue();
  const again = reads.length;
  await pass(made, 3000);
  assert.equal(reads.length, again + 1);
});

test("while the server is silent the queue waits for it to be found again", async () => {
  const { made, reads, server } = withQueue({ socket: null });
  server.up = false;
  await made.replayOfflineQueue();
  assert.equal(made.connected(), false);
  made.env.advance(300000);
  await settled();
  assert.deepEqual(reads, [0]);
});

test("behind the PIN screen the queue is not tried", async () => {
  const { made, reads } = withQueue({ ownRefresh: true });
  await made.replayOfflineQueue();
  made.showLoginScreen();
  made.env.advance(300000);
  await settled();
  assert.deepEqual(reads, [0]);
});

// --- A token the server refuses: what the device has stored ---
//
// The server's data is given up with the token: the tasks on screen,
// the service worker's stored answers and the copy in IndexedDB. The
// changes not yet sent are the person's own, and are kept.

// What a forgetting did, in order, without the notice and the dot.
function forgotten(made) {
  return made.env.calls.filter((name) =>
    ["clearShownData", "clearStoredLists", "showLoginScreen"].includes(name),
  );
}

test("a read the server refuses forgets the token and empties the stores", async () => {
  const queue = [{ path: "/items/1", opts: { method: "PUT" } }];
  const made = page({ queue: queue, fetch: async () => answer({}, 401) });
  await assert.rejects(made.apiAnswer("/lists"), { status: 401 });
  // The tasks are off the screen before the PIN screen is up.
  assert.deepEqual(forgotten(made).slice(0, 2), [
    "clearShownData",
    "showLoginScreen",
  ]);
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), null);
  await made.forgetting();
  assert.deepEqual(made.env.told, [{ type: "forget-data" }]);
  assert.deepEqual(made.env.stores, ["pytodo-static-1"]);
  assert.ok(made.env.calls.includes("clearStoredLists"));
  // The worker stays, and the changes not yet sent.
  assert.deepEqual(made.env.workers, ["worker"]);
  assert.deepEqual(made.env.queue, queue);
});

test("a change the server refuses for the token does the same", async () => {
  const made = page({ fetch: async () => answer({}, 401) });
  await assert.rejects(made.apiAnswer("/items/1", { method: "PUT" }), {
    status: 401,
  });
  await made.forgetting();
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), null);
  assert.deepEqual(made.env.stores, ["pytodo-static-1"]);
});

test("a refusal for a token the device no longer holds forgets nothing", async () => {
  // Sent before the device was paired again, answered after.
  let refuse;
  const made = page({
    token: "old-token",
    fetch: () =>
      new Promise((resolve) => {
        refuse = () => resolve(answer({}, 401));
      }),
  });
  const read = made.apiAnswer("/lists");
  made.env.localStorage.setItem("pytodo_auth_token", "new-token");
  refuse();
  await assert.rejects(read, { status: 401 });
  await made.forgetting();
  assert.deepEqual(forgotten(made), []);
  assert.deepEqual(made.env.told, []);
  nothingLost(made, "new-token");
});

test("a refusal that is not the server's own forgets nothing", async () => {
  const marked = { "X-Pytodo-Source": "store", "X-Pytodo-Stored-At": "0" };
  const made = page({ fetch: async () => answer(marked, 401) });
  await made.startPage();
  await assert.rejects(made.apiAnswer("/lists"));
  await made.forgetting();
  assert.deepEqual(forgotten(made), []);
  nothingLost(made);
});

test("a fault of the server's own, and a list it does not have, forget nothing", async () => {
  for (const status of [403, 404, 409, 429, 500, 503]) {
    const made = page({ fetch: async () => answer({}, status) });
    await assert.rejects(made.apiAnswer("/lists"), { status: status });
    await made.forgetting();
    assert.deepEqual(forgotten(made), [], "after a " + status);
    nothingLost(made);
  }
});

test("a PIN the server refuses forgets nothing more", async () => {
  // The server answers a wrong PIN with a 401 as well. That is no
  // refusal of a token: nothing is asked of the stores for it.
  const made = page({
    token: "",
    pin: "123456",
    fetch: async (url) =>
      url === "/api/status"
        ? answer()
        : new Response(JSON.stringify({ error: "Invalid or expired PIN" }), {
            status: 401,
          }),
  });
  await made.signIn();
  await made.forgetting();
  assert.equal(made.env.pinError.textContent, "Invalid or expired PIN");
  assert.deepEqual(forgotten(made), []);
  assert.deepEqual(made.env.told, []);
  nothingLost(made, "");
});

test("without a service worker the page deletes the stored answers itself", async () => {
  // A page loaded past its worker, as a forced reload does.
  const made = page({ noWorker: true, fetch: async () => answer({}, 401) });
  await assert.rejects(made.apiAnswer("/lists"), { status: 401 });
  await made.forgetting();
  assert.deepEqual(made.env.told, []);
  assert.deepEqual(made.env.stores, ["pytodo-static-1"]);
  assert.ok(made.env.calls.includes("clearStoredLists"));
});

test("a worker that does not say it has forgotten is waited for 2 s, no longer", async () => {
  // One of an earlier version of the page.
  const made = page({ workerSilent: true });
  let done = false;
  made.forgetStoredData().then(() => {
    done = true;
  });
  await settled();
  assert.equal(done, false);
  made.env.advance(1999);
  await settled();
  assert.equal(done, false);
  made.env.advance(1);
  await settled();
  assert.equal(done, true);
  assert.deepEqual(made.env.stores, ["pytodo-static-1"]);
  assert.equal(made.env.channels[0].port1.closed, true);
});

test("a worker that says it has forgotten leaves no timer and no open port", async () => {
  const made = page();
  await made.forgetStoredData();
  assert.deepEqual(made.env.timers, []);
  assert.equal(made.env.channels[0].port1.closed, true);
});

test("a store that cannot be deleted does not keep the PIN screen from working", async () => {
  const made = page({ fetch: async () => answer({}, 401) });
  made.env.caches.delete = async () => {
    throw new Error("the store cannot be deleted");
  };
  await assert.rejects(made.apiAnswer("/lists"), { status: 401 });
  await made.forgetting();
  assert.ok(made.env.calls.includes("showLoginScreen"));
});

// --- Another token ---

test("a sign-in empties the stores before the new token is held", async () => {
  // What the device has stored was read with another token.
  const order = [];
  const made = page({
    token: "old-token",
    pin: "123456",
    fetch: async (url) =>
      url === "/api/status"
        ? answer()
        : new Response(JSON.stringify({ token: "new-token" }), { status: 200 }),
  });
  const setItem = made.env.localStorage.setItem;
  made.env.localStorage.setItem = (key, value) => {
    order.push("token " + value + " with " + made.env.stores.join("+"));
    setItem(key, value);
  };
  await made.signIn();
  assert.deepEqual(order, ["token new-token with pytodo-static-1"]);
  assert.deepEqual(made.env.told, [{ type: "forget-data" }]);
  assert.ok(made.env.calls.includes("clearStoredLists"));
  // The page starts after that, so that what it reads is kept.
  const calls = made.env.calls;
  assert.ok(calls.indexOf("clearStoredLists") < calls.indexOf("init"));
});

test("a sign-in waits for a forgetting that is under way", async () => {
  // The token was refused a moment ago, and the worker is slow to say
  // that it has forgotten.
  const made = page({
    workerSilent: true,
    pin: "123456",
    fetch: async (url) =>
      url === "/api/lists"
        ? answer({}, 401)
        : url === "/api/status"
          ? answer()
          : new Response(JSON.stringify({ token: "new-token" }), {
              status: 200,
            }),
  });
  await assert.rejects(made.apiAnswer("/lists"), { status: 401 });
  const signedIn = made.signIn();
  await settled();
  assert.equal(made.env.calls.includes("init"), false);
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), null);
  // The worker is waited for at the refusal, and again at the sign-in.
  made.env.advance(2000);
  await settled();
  made.env.advance(2000);
  await signedIn;
  assert.equal(made.env.localStorage.getItem("pytodo_auth_token"), "new-token");
  assert.ok(made.env.calls.includes("init"));
});

test("a sign-in that gives the token already held forgets nothing", async () => {
  // No server does so today; the rule is the page's all the same.
  const made = page({
    token: "same-token",
    pin: "123456",
    fetch: async (url) =>
      url === "/api/status"
        ? answer()
        : new Response(JSON.stringify({ token: "same-token" }), {
            status: 200,
          }),
  });
  await made.signIn();
  assert.deepEqual(made.env.told, []);
  assert.ok(made.env.calls.includes("init"));
  nothingLost(made, "same-token");
});

// --- Behind the PIN screen: answers that were on their way ---

test("a list that comes back behind the PIN screen is not shown", async () => {
  let answerNow;
  const made = page({
    ownRefresh: true,
    fetch: () =>
      new Promise((resolve) => {
        answerNow = () => resolve(list(["left-over"]));
      }),
  });
  const read = made.refreshCurrentList();
  made.showLoginScreen();
  answerNow();
  await read;
  assert.deepEqual(made.env.drawn, []);
  assert.equal(made.env.calls.includes("storeListAnswer"), false);
  assert.equal(made.env.calls.includes("markSynced"), false);
});

test("lists that come back behind the PIN screen are not shown", async () => {
  let answerNow;
  const made = page({
    ownRefresh: true,
    ownLists: true,
    fetch: () =>
      new Promise((resolve) => {
        answerNow = () => resolve(lists(["list-1"]));
      }),
  });
  const read = made.refreshLists();
  made.showLoginScreen();
  answerNow();
  await read;
  assert.deepEqual(made.env.drawnLists, []);
  assert.equal(made.env.calls.includes("cacheListsData"), false);
});

// --- Stored data the server no longer renews ---
//
// Swept when the server itself has just answered with the lists and
// with the current list, at most once a day. A device that cannot
// reach the server keeps what it has, however old.

const KEPT_FOR = numberOf("KEPT_FOR");
const SWEEP_EVERY = numberOf("SWEEP_EVERY");

function lists(ids, headers) {
  return new Response(
    JSON.stringify({ lists: ids.map((id) => ({ id: id })) }),
    { status: 200, headers: headers || {} },
  );
}

// A server with these lists, and tasks in each.
function listServer(ids, headers) {
  return async (url) =>
    url === "/api/lists" ? lists(ids, headers) : list(["task"], headers);
}

test("the times are 14 days and one day", () => {
  assert.equal(KEPT_FOR, 14 * 24 * 60 * 60 * 1000);
  assert.equal(SWEEP_EVERY, 24 * 60 * 60 * 1000);
});

test("after the server's own tasks and lists the stores are swept", async () => {
  const made = page({
    ownRefresh: true,
    ownLists: true,
    fetch: listServer(["list-1", "list-2"]),
  });
  const began = Date.now();
  await made.refreshCurrentList();
  const ended = Date.now();
  assert.equal(made.env.told.length, 1);
  const told = made.env.told[0];
  assert.equal(told.type, "sweep-data");
  assert.ok(told.before >= began - KEPT_FOR && told.before <= ended - KEPT_FOR);
  // The saved tasks of lists the server no longer has go as well.
  assert.deepEqual(made.env.sweptLists, [[told.before, ["list-1", "list-2"]]]);
  const sweptAt = Number(made.env.localStorage.getItem("pytodo_swept_at"));
  assert.ok(sweptAt >= began && sweptAt <= ended);
});

test("lists read before the current list's tasks do not sweep", async () => {
  // As at the start of the page: the tasks shown are not yet renewed.
  const made = page({ ownLists: true, fetch: listServer(["list-1"]) });
  await made.refreshLists();
  assert.deepEqual(made.env.told, []);
  assert.deepEqual(made.env.sweptLists, []);
});

test("with no list to show, the server's own lists are enough", async () => {
  // The last list was deleted elsewhere: its saved tasks have to go.
  const made = page({
    ownLists: true,
    currentList: null,
    fetch: listServer([]),
  });
  await made.refreshLists();
  assert.equal(made.env.told.length, 1);
  assert.deepEqual(
    made.env.sweptLists.map((swept) => swept[1]),
    [[]],
  );
});

test("stored answers sweep nothing", async () => {
  // Without the server nothing is renewed: all of it would go.
  const made = page({
    ownRefresh: true,
    ownLists: true,
    fetch: listServer(["list-1"], FROM_STORE),
  });
  await made.refreshCurrentList();
  assert.deepEqual(made.env.told, []);
  assert.deepEqual(made.env.sweptLists, []);
  assert.equal(made.env.localStorage.getItem("pytodo_swept_at"), null);
});

test("stored lists under the server's own tasks sweep nothing", async () => {
  const made = page({
    ownLists: true,
    listIsServers: true,
    fetch: listServer(["list-1"], FROM_STORE),
  });
  await made.refreshLists();
  assert.deepEqual(made.env.told, []);
  assert.deepEqual(made.env.sweptLists, []);
});

test("the tasks shown are the server's only after its own answer", async () => {
  let headers = {};
  const made = page({
    ownRefresh: true,
    connected: false,
    fetch: async () => list(["task"], headers),
  });
  await made.refreshCurrentList();
  assert.equal(made.listIsServers(), true);
  headers = FROM_STORE;
  await made.refreshCurrentList();
  assert.equal(made.listIsServers(), false);
});

test("reads that fail sweep nothing", async () => {
  const made = page({
    ownRefresh: true,
    ownLists: true,
    listIsServers: true,
    fetch: async () => {
      throw new TypeError("Failed to fetch");
    },
  });
  await made.refreshCurrentList();
  await made.refreshLists();
  assert.deepEqual(made.env.told, []);
  // The tasks shown are no longer the server's.
  assert.equal(made.listIsServers(), false);
});

test("the stores are swept once a day, not at every read", async () => {
  const made = page({
    ownRefresh: true,
    ownLists: true,
    fetch: listServer(["list-1"]),
  });
  await made.refreshCurrentList();
  await made.refreshCurrentList();
  await made.refreshCurrentList();
  assert.equal(made.env.told.length, 1);
});

test("a sweep less than a day ago is not repeated, one a day ago is", async () => {
  const now = 1795200000000;
  const recent = page({
    ownRefresh: true,
    ownLists: true,
    clock: now,
    sweptAt: now - SWEEP_EVERY + 1,
    fetch: listServer(["list-1"]),
  });
  await recent.refreshCurrentList();
  assert.deepEqual(recent.env.told, []);
  assert.equal(
    recent.env.localStorage.getItem("pytodo_swept_at"),
    String(now - SWEEP_EVERY + 1),
  );

  const due = page({
    ownRefresh: true,
    ownLists: true,
    clock: now,
    sweptAt: now - SWEEP_EVERY,
    fetch: listServer(["list-1"]),
  });
  await due.refreshCurrentList();
  assert.deepEqual(due.env.told, [
    { type: "sweep-data", before: now - KEPT_FOR },
  ]);
  assert.equal(due.env.localStorage.getItem("pytodo_swept_at"), String(now));
});

test("a time of the last sweep that cannot be so does not put the sweep off", async () => {
  // A clock set back, or a value that is no time.
  for (const sweptAt of [Date.now() + 5 * SWEEP_EVERY, "never", ""]) {
    const made = page({
      ownRefresh: true,
      ownLists: true,
      sweptAt: sweptAt,
      fetch: listServer(["list-1"]),
    });
    await made.refreshCurrentList();
    assert.equal(made.env.told.length, 1, "after " + sweptAt);
  }
});

test("without a service worker the saved tasks are swept all the same", async () => {
  const made = page({
    ownRefresh: true,
    ownLists: true,
    noWorker: true,
    fetch: listServer(["list-1"]),
  });
  await made.refreshCurrentList();
  assert.deepEqual(made.env.told, []);
  assert.equal(made.env.sweptLists.length, 1);
});

test("a list's saved tasks are kept while the server has the list and they are not 14 days old", () => {
  const made = page();
  const before = 1795000000000;
  const has = { "list-1": true };
  const kept = (record) => made.listRecordIsKept(record, before, has);
  assert.equal(kept({ listId: "list-1", savedAt: before }), true);
  assert.equal(kept({ listId: "list-1", savedAt: before + 1 }), true);
  assert.equal(kept({ listId: "list-1", savedAt: before - 1 }), false);
  // Saved before times were kept.
  assert.equal(kept({ listId: "list-1" }), false);
  // A list the server no longer has, however lately saved.
  assert.equal(kept({ listId: "list-2", savedAt: before + 1 }), false);
});

// --- The id the page gives a task it adds (#117) ---

const UUID_V4 =
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function idMaker(crypto) {
  return new Function(
    "crypto",
    functionText("newItemId") + "\nreturn newItemId;",
  )(crypto);
}

test("the id of an added task is a random UUID, another each time", () => {
  // Made from random bytes, which every browser the page runs in has.
  const newItemId = idMaker({
    getRandomValues: (bytes) => globalThis.crypto.getRandomValues(bytes),
  });
  const ids = new Set();
  for (let n = 0; n < 50; n++) {
    const id = newItemId();
    assert.match(id, UUID_V4);
    ids.add(id);
  }
  assert.equal(ids.size, 50);
  // Every byte is written in two digits.
  const zeros = idMaker({ getRandomValues: (bytes) => bytes.fill(0) });
  assert.equal(zeros(), "00000000-0000-4000-8000-000000000000");
});

// --- The controls that need the server ---

test("the controls that need the server follow each change of the connection", () => {
  const made = page({ connected: true });
  made.serverSilent();
  assert.equal(made.env.controlsShown, 1);
  made.serverAnswered();
  assert.equal(made.env.controlsShown, 2);
});

// --- The board comes with the list (#121) ---

// A list as the server answers it, with its columns.
function listWithBoard(cards) {
  return new Response(
    JSON.stringify({
      board_columns: ["To Do", "Done"],
      wip_limits: { "To Do": 3 },
      stamp: "s1",
      items: cards.map((pair) => ({ id: pair[0], board_column: pair[1] })),
    }),
    { status: 200 },
  );
}

const cardsOf = (board) =>
  Object.keys(board.columns).map((name) => [
    name,
    board.columns[name].map((one) => one.id),
  ]);

test("the board is built from the list's own answer: one read for both views", async () => {
  const asked = [];
  const made = page({
    ownRefresh: true,
    fetch: async (url) => {
      asked.push(url);
      return listWithBoard([
        ["a", "Done"],
        ["b", "To Do"],
      ]);
    },
  });
  await made.refreshCurrentList();
  assert.deepEqual(asked, ["/api/lists/list-1"]);
  assert.deepEqual(cardsOf(made.board()), [
    ["To Do", ["b"]],
    ["Done", ["a"]],
  ]);
  assert.deepEqual(made.board().wip_limits, { "To Do": 3 });
  assert.deepEqual(made.notStored(), { list: false, board: false });
  // Stored whole, under the list that was read.
  assert.equal(made.env.storedAs, "list-1");
});

test("an answer for a list no longer on screen is not shown, and not stored", async () => {
  let made = null;
  made = page({
    ownRefresh: true,
    fetch: async () => {
      // Another list is chosen while this one is read.
      made.chooseList("list-2");
      return listWithBoard([["a", "Done"]]);
    },
  });
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, []);
  assert.equal(made.board(), null);
  assert.equal(made.env.calls.includes("storeListAnswer"), false);
});

test("without the server the board is built from the stored copy of the list", async () => {
  const made = page({
    ownRefresh: true,
    connected: false,
    fetch: async () => {
      throw new TypeError("Failed to fetch");
    },
  });
  made.env.stored = {
    items: [
      { id: "a", board_column: "Done" },
      { id: "b", board_column: "To Do" },
    ],
    board_columns: ["To Do", "Done"],
    wip_limits: { Done: 5 },
    savedAt: 5,
  };
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, ["a,b"]);
  assert.deepEqual(cardsOf(made.board()), [
    ["To Do", ["b"]],
    ["Done", ["a"]],
  ]);
  assert.deepEqual(made.board().wip_limits, { Done: 5 });
  assert.deepEqual(made.notStored(), { list: false, board: false });
});

test("a list with nothing stored is said to be that, and shows no other list's board", async () => {
  let fails = false;
  const made = page({
    ownRefresh: true,
    fetch: async () => {
      if (fails) throw new TypeError("Failed to fetch");
      return listWithBoard([["a", "Done"]]);
    },
  });
  await made.refreshCurrentList();
  assert.notEqual(made.board(), null);
  // Another list is chosen, and the server is gone.
  fails = true;
  made.chooseList("list-2");
  made.env.stored = null;
  await made.refreshCurrentList();
  // Drawn at once, with nothing said yet, and again when the read has
  // failed.
  assert.deepEqual(made.env.drawn, ["a", "", ""]);
  assert.equal(made.board(), null);
  assert.deepEqual(made.notStored(), { list: true, board: true });
  // The server is back: the list is shown, and nothing says otherwise.
  fails = false;
  await made.refreshCurrentList();
  assert.deepEqual(made.notStored(), { list: false, board: false });
  assert.notEqual(made.board(), null);
});

test("a copy stored before columns were kept shows its tasks and no board", async () => {
  const made = page({
    ownRefresh: true,
    connected: false,
    fetch: async () => {
      throw new TypeError("Failed to fetch");
    },
  });
  made.env.stored = { items: [{ id: "a" }], savedAt: 5 };
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, ["a"]);
  assert.equal(made.board(), null);
  assert.deepEqual(made.notStored(), { list: false, board: true });
});

test("another list chosen while the stored copy is read: the copy is not shown", async () => {
  let made = null;
  made = page({
    ownRefresh: true,
    connected: false,
    fetch: async () => {
      made.chooseList("list-2");
      throw new TypeError("Failed to fetch");
    },
  });
  made.env.stored = { items: [{ id: "a" }], board_columns: [], savedAt: 5 };
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, []);
  assert.deepEqual(made.notStored(), { list: false, board: false });
});

test("the lists are stored after the server's own answer to /lists only", async () => {
  const made = page({
    ownLists: true,
    fetch: async () =>
      new Response(JSON.stringify({ lists: [{ id: "list-1" }] }), {
        status: 200,
      }),
  });
  await made.refreshLists();
  assert.equal(made.env.calls.includes("storeLists"), true);
  const stored = page({
    ownLists: true,
    fetch: async () =>
      new Response(JSON.stringify({ lists: [{ id: "list-1" }] }), {
        status: 200,
        headers: FROM_STORE,
      }),
  });
  await stored.refreshLists();
  assert.equal(stored.env.calls.includes("storeLists"), false);
});

test("another list chosen: what is stored of it is shown at once, before its read answers", async () => {
  // Without that the tasks of the list shown before stand under its
  // name for as long as the read takes: by a host name that no longer
  // answers, as long as a read is waited for.
  let answers = null;
  let reads = 0;
  const made = page({
    ownRefresh: true,
    fetch: () => {
      reads += 1;
      if (reads === 1) return Promise.resolve(listWithBoard([["a", "Done"]]));
      return new Promise((resolve) => {
        answers = resolve;
      });
    },
  });
  await made.refreshCurrentList();
  made.chooseList("list-2");
  made.env.stored = {
    items: [{ id: "kept", board_column: "To Do" }],
    board_columns: ["To Do", "Done"],
    wip_limits: {},
    updated_at: 9,
    name: "Work",
    savedAt: 5,
  };
  const read = made.refreshCurrentList();
  await settled();
  // The read has not answered yet.
  assert.deepEqual(made.env.drawn, ["a", "kept"]);
  assert.deepEqual(cardsOf(made.board()), [
    ["To Do", ["kept"]],
    ["Done", []],
  ]);
  assert.equal(made.board().id, "list-2");
  assert.equal(made.board().updated_at, 9);
  // Something of the list is shown: it is not one still to come.
  assert.equal(made.pending(), false);
  answers(listWithBoard([["new", "Done"]]));
  await read;
  assert.deepEqual(made.env.drawn, ["a", "kept", "new"]);
});

test("another list chosen, with nothing stored of it: nothing is said while the server may answer", async () => {
  let answers = null;
  let reads = 0;
  const made = page({
    ownRefresh: true,
    fetch: () => {
      reads += 1;
      if (reads === 1) return Promise.resolve(listWithBoard([["a", "Done"]]));
      return new Promise((resolve, reject) => {
        answers = { resolve: resolve, reject: reject };
      });
    },
  });
  await made.refreshCurrentList();
  made.chooseList("list-2");
  made.env.stored = null;
  const read = made.refreshCurrentList();
  await settled();
  // The other list's tasks and board are gone at once.
  assert.deepEqual(made.env.drawn, ["a", ""]);
  assert.equal(made.board(), null);
  // Not said to be missing, and not shown as a list without tasks.
  assert.deepEqual(made.notStored(), { list: false, board: false });
  assert.equal(made.pending(), true);
  // The read fails: now it is said.
  answers.reject(new TypeError("Failed to fetch"));
  await read;
  assert.deepEqual(made.notStored(), { list: true, board: true });
  assert.equal(made.pending(), false);
});

test("another list chosen without the server, with nothing stored of it: said at once", async () => {
  let reads = 0;
  const made = page({
    ownRefresh: true,
    fetch: () => {
      reads += 1;
      if (reads === 1) return Promise.resolve(listWithBoard([["a", "Done"]]));
      // Never answered: the browser waits for the host.
      return new Promise(() => {});
    },
  });
  await made.refreshCurrentList();
  made.serverSilent();
  made.chooseList("list-2");
  made.env.stored = null;
  made.refreshCurrentList();
  await settled();
  assert.deepEqual(made.notStored(), { list: true, board: true });
  assert.equal(made.pending(), false);
  assert.equal(made.board(), null);
});

test("the list on screen is read without its stored copy being shown first", async () => {
  // At the start, and at every later read of the same list.
  const made = page({
    ownRefresh: true,
    fetch: async () => listWithBoard([["a", "Done"]]),
  });
  made.env.stored = { items: [{ id: "kept" }], board_columns: [], savedAt: 5 };
  await made.refreshCurrentList();
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, ["a", "a"]);
});

test("the list answered while another's stored copy was read is not shown", async () => {
  let made = null;
  let reads = 0;
  made = page({
    ownRefresh: true,
    fetch: async () => {
      reads += 1;
      return listWithBoard([["a" + reads, "Done"]]);
    },
  });
  await made.refreshCurrentList();
  made.chooseList("list-2");
  // A third list is chosen while the stored copy of the second is read.
  Object.defineProperty(made.env, "stored", {
    get() {
      made.chooseList("list-3");
      return { items: [{ id: "kept" }], board_columns: [], savedAt: 5 };
    },
  });
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, ["a1"]);
  assert.equal(reads, 1);
});

test("another list chosen, with nothing stored of it: the server's answer is the list", async () => {
  let reads = 0;
  let answers = null;
  const made = page({
    ownRefresh: true,
    fetch: () => {
      reads += 1;
      if (reads === 1) return Promise.resolve(listWithBoard([["a", "Done"]]));
      return new Promise((resolve) => {
        answers = resolve;
      });
    },
  });
  await made.refreshCurrentList();
  made.chooseList("list-2");
  made.env.stored = null;
  const read = made.refreshCurrentList();
  await settled();
  assert.equal(made.pending(), true);
  // A list without tasks: said as that from here on.
  answers(listWithBoard([]));
  await read;
  assert.equal(made.pending(), false);
  assert.deepEqual(made.notStored(), { list: false, board: false });
});

test("a page that started without the server shows a chosen list's stored copy at once as well", async () => {
  const made = page({
    ownRefresh: true,
    connected: false,
    fetch: () =>
      new Promise((resolve, reject) => {
        // The first read fails; the next is never answered.
        if (made.env.drawn.length === 0)
          reject(new TypeError("Failed to fetch"));
      }),
  });
  made.env.stored = { items: [{ id: "first" }], board_columns: [], savedAt: 5 };
  await made.refreshCurrentList();
  assert.deepEqual(made.env.drawn, ["first"]);
  made.chooseList("list-2");
  made.env.stored = {
    items: [{ id: "second" }],
    board_columns: [],
    savedAt: 5,
  };
  made.refreshCurrentList();
  await settled();
  assert.deepEqual(made.env.drawn, ["first", "second"]);
});

test("each read of the list is counted as it begins", async () => {
  // A copy's queue run goes by this to tell whether the list was read
  // after another copy stored the queue (#123, queue_send.test.js).
  let answers = null;
  const made = page({
    ownRefresh: true,
    fetch: () =>
      new Promise((resolve) => {
        answers = resolve;
      }),
  });
  assert.equal(made.readsBegun(), 0);
  const read = made.refreshCurrentList();
  // Before its answer.
  assert.equal(made.readsBegun(), 1);
  answers(listWithBoard([]));
  await read;
  assert.equal(made.readsBegun(), 1);
  // No list on screen: nothing is read.
  made.chooseList(null);
  await made.refreshCurrentList();
  assert.equal(made.readsBegun(), 1);
});

// --- A change that goes straight to the server (#122) ---
//
// List, column, layout, sort, restore, Undo and Redo are not queued.
// One on its way when the server stops answering waited for as long as
// the browser lets a request wait, a minute and more.

const NO_ANSWER_SAID =
  "No answer from the server. What it did will show when it is reached again.";

// What became of a change: its answer, or the error it ended with.
const outcomeOf = (sending) =>
  sending.then(
    (data) => ({ data: data }),
    (error) => ({
      status: error.status,
      noAnswer: Boolean(error.noAnswer),
      name: error.name,
    }),
  );

test("a change the server answers gives its answer, and nothing is said", async () => {
  const seen = [];
  const made = page({
    fetch: async (url, opts) => {
      seen.push([url, opts.method, Boolean(opts.signal)]);
      return new Response(JSON.stringify({ updated_at: 7 }), { status: 200 });
    },
  });
  const outcome = await outcomeOf(
    made.serverOnly("/lists/1", { method: "PUT", body: "{}" }),
  );
  assert.deepEqual(outcome, { data: { updated_at: 7 } });
  // It can be given up, and has no deadline of its own.
  assert.deepEqual(seen, [["/api/lists/1", "PUT", true]]);
  assert.deepEqual(made.env.toasts, []);
  assert.equal(made.onTheirWay(), 0);
  // Nothing is left to ask the server for it.
  made.env.advance(60000);
  assert.equal(made.env.calls.includes("probeServer"), false);
});

test("while a change is on its way the server is asked after 3 s, then every 5", async () => {
  const made = page({ fetch: noAnswer([]) });
  made.serverOnly("/lists/1", { method: "PUT" }).catch(() => {});
  await settled();
  const asked = () =>
    made.env.calls.filter((name) => name === "probeServer").length;
  made.env.advance(2999);
  assert.equal(asked(), 0);
  made.env.advance(1);
  assert.equal(asked(), 1);
  made.env.advance(4999);
  assert.equal(asked(), 1);
  made.env.advance(1);
  assert.equal(asked(), 2);
});

test("two changes on their way are watched as one", async () => {
  const made = page({ fetch: noAnswer([]) });
  made.serverOnly("/lists/1", { method: "PUT" }).catch(() => {});
  made.env.advance(2000);
  made.serverOnly("/sort", { method: "PUT" }).catch(() => {});
  await settled();
  // The second does not put the first question off.
  made.env.advance(1000);
  assert.equal(
    made.env.calls.filter((name) => name === "probeServer").length,
    1,
  );
  assert.equal(made.onTheirWay(), 2);
});

test("the server falls silent: every change on its way is given up at once, and says so once each", async () => {
  const made = page({ fetch: noAnswer([]) });
  const first = outcomeOf(made.serverOnly("/lists/1", { method: "PUT" }));
  const second = outcomeOf(made.serverOnly("/undo", { method: "POST" }));
  await settled();
  made.serverSilent();
  assert.deepEqual(await first, {
    status: undefined,
    noAnswer: true,
    name: "AbortError",
  });
  assert.equal((await second).noAnswer, true);
  // Not a failure: the server may have made the change.
  assert.deepEqual(made.env.toasts, [NO_ANSWER_SAID, NO_ANSWER_SAID]);
  assert.equal(made.onTheirWay(), 0);
  // The watch ends with them.
  made.env.calls.length = 0;
  made.env.advance(60000);
  assert.equal(made.env.calls.includes("probeServer"), false);
});

test("the question put for a change gets no answer: the change is given up 8 s after it was sent", async () => {
  const made = page({ ownProbe: true, fetch: noAnswer([]) });
  const sending = outcomeOf(made.serverOnly("/lists/1", { method: "PUT" }));
  let ended = false;
  sending.then(() => {
    ended = true;
  });
  await settled();
  made.env.advance(3000);
  await settled();
  made.env.advance(4999);
  await settled();
  assert.equal(ended, false);
  assert.equal(made.connected(), true);
  made.env.advance(1);
  await settled();
  assert.equal(made.connected(), false);
  assert.equal((await sending).noAnswer, true);
  assert.deepEqual(made.env.toasts, [NO_ANSWER_SAID]);
});

test("a change that fails outright has no answer either, and says the same", async () => {
  const made = page({
    fetch: async () => {
      throw new TypeError("Failed to fetch");
    },
  });
  const outcome = await outcomeOf(
    made.serverOnly("/lists/1", { method: "PUT" }),
  );
  assert.deepEqual(outcome, {
    status: undefined,
    noAnswer: true,
    name: "TypeError",
  });
  assert.deepEqual(made.env.toasts, [NO_ANSWER_SAID]);
});

test("a refusal of the server's own is the caller's to tell: nothing is said here", async () => {
  for (const status of [400, 404, 409, 500]) {
    const made = page({
      fetch: async () =>
        new Response(JSON.stringify({ error: "no" }), { status: status }),
    });
    const outcome = await outcomeOf(
      made.serverOnly("/lists/1", { method: "PUT" }),
    );
    assert.deepEqual(outcome, {
      status: status,
      noAnswer: false,
      name: "Error",
    });
    assert.deepEqual(made.env.toasts, []);
  }
});

test("an answer that is not the server's own is no answer", async () => {
  // What the service worker makes up where it has nothing stored.
  const made = page({
    fetch: async () => answer({ "X-Pytodo-Source": "none" }, 503),
  });
  const outcome = await outcomeOf(
    made.serverOnly("/lists/1", { method: "PUT" }),
  );
  assert.equal(outcome.noAnswer, true);
  assert.deepEqual(made.env.toasts, [NO_ANSWER_SAID]);
});

test("a change that ends leaves the others on their way, and watched", async () => {
  let answers = null;
  let calls = 0;
  const hangs = noAnswer([]);
  const made = page({
    fetch: (url, opts) =>
      ++calls === 1
        ? new Promise((resolve) => {
            answers = () => resolve(new Response("{}", { status: 200 }));
          })
        : hangs(url, opts),
  });
  const first = made.serverOnly("/lists/1", { method: "PUT" });
  made.serverOnly("/sort", { method: "PUT" }).catch(() => {});
  await settled();
  answers();
  await first;
  assert.equal(made.onTheirWay(), 1);
  made.env.advance(3000);
  assert.ok(made.env.calls.includes("probeServer"));
});

test("a change sent after the one before has ended is watched from its own start", async () => {
  let calls = 0;
  const hangs = noAnswer([]);
  const made = page({
    fetch: (url, opts) =>
      ++calls === 1
        ? Promise.resolve(new Response("{}", { status: 200 }))
        : hangs(url, opts),
  });
  await made.serverOnly("/lists/1", { method: "PUT" });
  made.env.advance(2000);
  made.serverOnly("/sort", { method: "PUT" }).catch(() => {});
  await settled();
  const asked = () =>
    made.env.calls.filter((name) => name === "probeServer").length;
  // Not at the 3 s of the first, which is over.
  made.env.advance(1000);
  assert.equal(asked(), 0);
  made.env.advance(2000);
  assert.equal(asked(), 1);
});
