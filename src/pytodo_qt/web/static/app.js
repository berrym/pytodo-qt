/* PyTodo-Qt Web UI — SPA with hash routing, dual view, and offline support */
(function () {
  "use strict";

  var API = "/api";
  var OFFLINE_QUEUE_KEY = "pytodo_offline_queue";
  var VIEW_MODE_KEY = "pytodo_view_mode";
  var CAL_VIEW_KEY = "pytodo_cal_view";
  var INSTALL_DISMISSED_KEY = "pytodo_install_dismissed";
  var OFFLINE_TOLD_KEY = "pytodo_offline_use_told";
  var AUTH_TOKEN_KEY = "pytodo_auth_token";
  var COLLAPSED_PARENTS_KEY = "pytodo_collapsed_parents";
  var THEME_KEY = "pytodo_theme";
  var CHOSEN_LIST_KEY = "pytodo_chosen_list";
  var SINGLE_KEYS_KEY = "pytodo_single_keys";

  // ====================================================================
  // The page's place: the chosen list and the kind of view
  // ====================================================================
  //
  // Kept in two stores of the browser. sessionStorage is this tab's: a
  // page loaded again, by hand or by itself for a new version, is where
  // the tab was, whatever other tabs show. localStorage is the device's:
  // a page opened anew starts where the person last chose.
  //
  // A browser can refuse either store (private browsing, storage turned
  // off). The place is then kept only while the page is open.
  var PLACE_STORES = ["sessionStorage", "localStorage"];

  // What is kept under key: this tab's, else the device's, else null.
  function placeKept(key) {
    for (var i = 0; i < PLACE_STORES.length; i++) {
      try {
        var value = window[PLACE_STORES[i]].getItem(key);
        if (value !== null) return value;
      } catch (e) {
        /* a store the browser refuses holds nothing */
      }
    }
    return null;
  }

  // Keeps value under key for this tab, and for the device as well
  // unless tabOnly: the device's is what the person chose, not what a
  // tab happens to show.
  function keepPlace(key, value, tabOnly) {
    PLACE_STORES.slice(0, tabOnly ? 1 : 2).forEach(function (name) {
      try {
        window[name].setItem(key, value);
      } catch (e) {
        /* not kept: the page goes on without */
      }
    });
  }

  // Forgets the chosen list in each store, unless still(listId) says
  // that the list kept there may stay.
  function forgetChosenList(still) {
    PLACE_STORES.forEach(function (name) {
      try {
        var kept = window[name].getItem(CHOSEN_LIST_KEY);
        if (kept !== null && !(still && still(kept))) {
          window[name].removeItem(CHOSEN_LIST_KEY);
        }
      } catch (e) {
        /* nothing is kept in a store the browser refuses */
      }
    });
  }

  var currentListId = null;
  var cachedLists = [];
  // What the server last sent for the current list, and what the page
  // shows: the same with the queued changes applied (showQueuedChanges).
  var serverItems = [];
  var serverBoardData = null;
  // The list chosen is not stored on this device, and the server was
  // not reached for it: there is nothing of it to show.
  var listNotStored = false;
  // No board of it is stored either; so too for a copy of the list
  // that was stored before columns were kept with the tasks.
  var boardNotStored = false;
  // Nothing of the list chosen is known yet: it is not stored here,
  // and its read is on its way. Neither line is shown, and not the
  // line of a list without tasks.
  var listPending = false;
  // The list whose tasks are on screen; null where none are.
  var shownListId = null;
  // How many reads of the list on screen have begun. What is drawn
  // from a read reflects the stored queue as it is when the read
  // answers, and the server as it is after the read began.
  var listReadsBegun = 0;
  var cachedItems = [];
  var cachedBoardData = null;
  var allTags = [];
  var pollTimer = null;
  // Whether the server answers: true after an answer of its own or an
  // open WebSocket, false after a request that failed or was answered
  // from the service worker's store. The browser's "online" says only
  // that the device has a network.
  var serverConnected = navigator.onLine;
  // How many times the server has been heard from. A request compares
  // the count at its start with the count at its end (serverFetch).
  var serverAnswers = 0;
  // When the tasks on screen were saved, in milliseconds, where they are
  // not the server's own answer: 0 when that is not known. null for the
  // server's own.
  var dataSavedAt = null;
  var parseDebounceTimer = null;
  var saveDebounceTimer = null;
  var viewMode = placeKept(VIEW_MODE_KEY) || "list";
  // This tab's from here on: a view chosen later in another tab is not
  // taken over when this one is loaded again.
  keepPlace(VIEW_MODE_KEY, viewMode, true);
  var lastItemsFingerprint = "";
  var lastListsFingerprint = "";
  var lastBoardFingerprint = "";
  var lastSyncTime = 0;
  var offlineUndoStack = [];
  var offlineRedoStack = [];
  var serverUndoState = {
    can_undo: false,
    can_redo: false,
    undo_text: "",
    redo_text: "",
  };

  // Collapsed parent IDs for list view subtask toggle
  var collapsedParents = (function () {
    try {
      var stored = localStorage.getItem(COLLAPSED_PARENTS_KEY);
      return stored ? JSON.parse(stored) : {};
    } catch (e) {
      return {};
    }
  })();

  function saveCollapsedParents() {
    try {
      localStorage.setItem(
        COLLAPSED_PARENTS_KEY,
        JSON.stringify(collapsedParents),
      );
    } catch (e) {
      /* best-effort */
    }
  }

  function toggleCollapse(parentId) {
    if (collapsedParents[parentId]) {
      delete collapsedParents[parentId];
    } else {
      collapsedParents[parentId] = true;
    }
    saveCollapsedParents();
    var focused = focusedTask();
    renderItems(cachedItems, true);
    focusTaskAgain(focused);
  }

  // Theme management: "system" (default), "light", or "dark"
  var currentTheme = localStorage.getItem(THEME_KEY) || "system";

  function applyTheme(theme) {
    currentTheme = theme;
    if (theme === "dark") {
      document.documentElement.setAttribute("data-theme", "dark");
    } else if (theme === "light") {
      document.documentElement.setAttribute("data-theme", "light");
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch (e) {
      /* best-effort */
    }
  }

  function cycleTheme() {
    var next =
      currentTheme === "system"
        ? "light"
        : currentTheme === "light"
          ? "dark"
          : "system";
    applyTheme(next);
    updateThemeLabel();
  }

  function getThemeLabel() {
    if (currentTheme === "light") return "Light";
    if (currentTheme === "dark") return "Dark";
    var isDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    return isDark ? "Dark (system)" : "Light (system)";
  }

  function updateThemeLabel() {
    var el = document.getElementById("settings-theme");
    if (el) el.textContent = getThemeLabel();
  }

  // Apply saved theme immediately
  applyTheme(currentTheme);

  // ====================================================================
  // DOM refs
  // ====================================================================

  var offlineBanner = document.getElementById("offline-banner");
  var offlineBannerText = document.getElementById("offline-banner-text");
  var connectionDot = document.getElementById("connection-dot");
  var lastSyncedEl = document.getElementById("last-synced");
  var headerTitle = document.getElementById("header-title");
  var listPickerBtn = document.getElementById("list-picker-btn");
  var listPickerName = document.getElementById("list-picker-name");
  var listSheet = document.getElementById("list-sheet");
  var listSheetBody = document.getElementById("list-sheet-body");
  var listSheetClose = document.getElementById("list-sheet-close");
  var listCreateInput = document.getElementById("list-create-input");
  var listCreateBtn = document.getElementById("list-create-btn");
  var viewToggle = document.getElementById("view-toggle");
  var viewBtns = viewToggle ? viewToggle.querySelectorAll(".view-btn") : [];
  var sortBtn = document.getElementById("sort-btn");
  var sortSheet = document.getElementById("sort-sheet");
  var sortSheetClose = document.getElementById("sort-sheet-close");
  var sortTierSelects = document.querySelectorAll(".sort-tier-select");
  var sortDirBtns = document.querySelectorAll(".sort-dir-btn");
  var itemsContainer = document.getElementById("items-container");
  var emptyMsg = document.getElementById("empty-msg");
  var boardContainer = document.getElementById("board-container");
  var boardEmptyMsg = document.getElementById("board-empty-msg");
  var notStoredMsg = document.getElementById("not-stored-msg");
  var boardNotStoredMsg = document.getElementById("board-not-stored-msg");
  var boardLayoutBtn = document.getElementById("board-layout-btn");
  var addSheet = document.getElementById("add-sheet");
  var addForm = document.getElementById("add-form");
  var addInput = document.getElementById("add-input");
  var addEntities = document.getElementById("add-entities");
  var addListSelect = document.getElementById("add-list-select");
  var addSheetClose = document.getElementById("add-sheet-close");
  var keysSheet = document.getElementById("keys-sheet");
  var detailSheet = document.getElementById("detail-sheet");
  var detailBody = document.getElementById("detail-body");
  var detailClose = document.getElementById("detail-close");
  var searchInput = document.getElementById("search-input");
  var searchResults = document.getElementById("search-results");
  var searchEmpty = document.getElementById("search-empty");
  var searchNote = document.getElementById("search-note");
  var searchTagChips = document.getElementById("search-tag-chips");
  var searchTagFilters = document.getElementById("search-tag-filters");
  var settingsStatus = document.getElementById("settings-status");
  var versionText = document.getElementById("version-text");
  var toastContainer = document.getElementById("toast-container");
  var bottomNav = document.getElementById("bottom-nav");
  var navLists = document.getElementById("nav-lists");
  var listPanel = document.getElementById("list-panel");
  // A window wide enough for the lists to stand beside the view (#66).
  var wideWindow = window.matchMedia("(min-width: 1024px)");
  var undoBtn = document.getElementById("undo-btn");
  var redoBtn = document.getElementById("redo-btn");

  // ====================================================================
  // Accessibility: keyboard & focus management
  // ====================================================================

  // The inputs that are not typed in: each is changed in one step.
  var NOT_TYPED_IN =
    /^(button|checkbox|color|file|image|radio|range|reset|submit)$/;

  // Whether the element is a field that is typed in. The browser has an
  // undo of its own for what is typed there.
  function isTypedIn(el) {
    if (!el) return false;
    if (el.isContentEditable || el.tagName === "TEXTAREA") return true;
    return el.tagName === "INPUT" && !NOT_TYPED_IN.test(el.type);
  }

  // What a key asks of the page: "undo", "redo" or null. Ctrl+Z is
  // Undo, Ctrl+Shift+Z and Ctrl+Y are Redo (Cmd on a Mac). With Shift
  // the key is "z" in some browsers and "Z" in others. In a field that
  // is typed in they are the browser's, for the text: taken from it,
  // they undid the last change on the server and left the text.
  function undoKey(e) {
    if (!(e.ctrlKey || e.metaKey) || isTypedIn(e.target)) return null;
    var key = (e.key || "").toLowerCase();
    if (key === "z") return e.shiftKey ? "redo" : "undo";
    return key === "y" ? "redo" : null;
  }

  // Escape key closes any open sheet or context menu
  document.addEventListener("keydown", function (e) {
    var asked = undoKey(e);
    if (asked) {
      e.preventDefault();
      if (asked === "redo") onRedo();
      else onUndo();
      return;
    }
    if (e.key !== "Escape") return;
    // Context menu takes priority (highest z-index)
    if (activeContextMenu) {
      closeContextMenu();
      e.preventDefault();
      return;
    }
    // Cancel move mode
    if (moveMode) {
      exitMoveMode();
      e.preventDefault();
      return;
    }
    // The explanation of a figure, over whatever it was opened from.
    if (_METRIC_INFO_OPEN) {
      _closeMetricInfoPopover();
      e.preventDefault();
      return;
    }
    // One thing for each press, the topmost first. The task sheet lies
    // under the others: beside the view of a wide window it stays open
    // while they come and go.
    var sheets = [keysSheet, addSheet, listSheet, sortSheet, detailSheet];
    var top = sheets.find(isSheetOpen);
    if (!top) return;
    if (top === detailSheet) closeDetailSheet();
    else if (top === keysSheet) closeKeysSheet();
    else if (top === addSheet) closeAddSheet();
    else if (top === listSheet) closeListSheet();
    else if (top === sortSheet) closeSortSheet();
    e.preventDefault();
  });

  // Whether a sheet is open. One that is on its way out is not.
  function isSheetOpen(sheet) {
    if (!sheet || sheet.classList.contains("hidden")) return false;
    return !sheet.classList.contains("closing");
  }

  // What Tab stops at in a sheet. Read at each press: the task sheet
  // is drawn again while it is open, and what it began with is gone.
  function focusStops(sheet) {
    return sheet.querySelectorAll(
      'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
    );
  }

  // Keeps Tab within an open sheet. One that is held already is not
  // held twice.
  function holdFocus(sheet) {
    releaseFocusTrap(sheet);
    sheet._focusTrapHandler = function (e) {
      if (e.key !== "Tab") return;
      var stops = focusStops(sheet);
      var first = stops[0];
      var last = stops[stops.length - 1];
      if (e.shiftKey) {
        if (document.activeElement === first) {
          e.preventDefault();
          last.focus();
        }
      } else {
        if (document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    sheet.addEventListener("keydown", sheet._focusTrapHandler);
  }

  // Focus trap: keep Tab cycling within open sheet
  function trapFocus(sheet) {
    if (!sheet) return;
    var first = focusStops(sheet)[0];
    if (!first) return;
    noteFocus(sheet);
    holdFocus(sheet);
    first.focus();
  }

  function releaseFocusTrap(sheet) {
    if (!sheet || !sheet._focusTrapHandler) return;
    sheet.removeEventListener("keydown", sheet._focusTrapHandler);
    sheet._focusTrapHandler = null;
  }

  // Whether the last thing the person did was a key or a press. The
  // focus that a task's sheet takes, and the one given back as a sheet
  // closes, shows its ring after a key; after a press it is there for
  // the next key, and shows none. What is typed on a phone's own
  // keyboard is a press like any other there.
  var touchOnly = window.matchMedia("(hover: none) and (pointer: coarse)");
  var lastWasKey = false;
  window.addEventListener(
    "keydown",
    function (e) {
      lastWasKey = !(touchOnly.matches && isTypedIn(e.target));
    },
    true,
  );
  // What the last press was made with: "mouse", "touch" or "pen".
  var lastPointer = "mouse";
  window.addEventListener(
    "pointerdown",
    function (e) {
      lastWasKey = false;
      lastPointer = e.pointerType;
    },
    true,
  );

  // Gives an element the focus with the page left where it is. A row
  // or a view is no stop of Tab, and takes the focus only from here.
  function focusInPlace(el) {
    if (!el.matches("button, [href], input, select, textarea, [tabindex]")) {
      el.tabIndex = -1;
    }
    el.focus({ preventScroll: true, focusVisible: lastWasKey });
  }

  function isOnScreen(el) {
    return el.isConnected && el.getClientRects().length > 0;
  }

  // Remembers what had the focus as a sheet opens.
  function noteFocus(sheet) {
    var active = document.activeElement;
    var outside = active && active !== document.body && !sheet.contains(active);
    sheet._focusFrom = outside ? active : null;
    sheet._focusTask = outside ? focusedTask() : null;
  }

  // Gives the focus back as a sheet closes: to what is given first,
  // to what had it before, to the same task where that was drawn again
  // meanwhile, or to the view. It fell to the page, and the next Tab
  // began at the top. A focus that has gone elsewhere meanwhile, to a
  // list pressed at the side for one, stays there.
  function giveFocusBack(sheet, first) {
    var from = sheet._focusFrom;
    var task = sheet._focusTask;
    sheet._focusFrom = null;
    sheet._focusTask = null;
    var active = document.activeElement;
    if (active && active !== document.body && !sheet.contains(active)) return;
    var to = [first, from, taskDrawnAgain(task), onScreenIn("")[0]].find(
      function (el) {
        return el && isOnScreen(el);
      },
    );
    if (to) focusInPlace(to);
  }

  // ====================================================================
  // Sheet close animation helper
  // ====================================================================

  function animateSheetClose(sheet, afterClose) {
    if (!sheet) return;
    releaseFocusTrap(sheet);
    giveFocusBack(sheet);
    var reducedMotion = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches;
    // The task sheet of a wide window stands beside the view, which
    // takes its room back at once.
    var beside = sheet === detailSheet && wideWindow.matches;
    if (reducedMotion || beside) {
      sheet.classList.add("hidden");
      if (afterClose) afterClose();
      return;
    }
    sheet.classList.add("closing");
    setTimeout(function () {
      // Opened again while it was closing.
      if (!sheet.classList.contains("closing")) return;
      sheet.classList.remove("closing");
      sheet.classList.add("hidden");
      if (afterClose) afterClose();
    }, 200);
  }

  // ====================================================================
  // API helpers
  // ====================================================================

  function getAuthToken() {
    return localStorage.getItem(AUTH_TOKEN_KEY) || "";
  }

  function setAuthToken(token) {
    localStorage.setItem(AUTH_TOKEN_KEY, token);
  }

  function authHeaders(extra) {
    var h = Object.assign({}, extra || {});
    var token = getAuthToken();
    if (token) h["Authorization"] = "Bearer " + token;
    return h;
  }

  // The headers the service worker puts on an answer that is not the
  // server's (sw.js).
  var SOURCE_HEADER = "X-Pytodo-Source";
  var STORED_AT_HEADER = "X-Pytodo-Stored-At";

  // When the service worker stored an answer, in milliseconds: 0 when it
  // does not say, or made the answer up for want of a stored one. null
  // for the server's own answer.
  function storedTimeOf(resp) {
    if (!resp.headers.get(SOURCE_HEADER)) return null;
    var at = parseInt(resp.headers.get(STORED_AT_HEADER) || "", 10);
    return at > 0 ? at : 0;
  }

  // How long a read may go without an answer, and the request that
  // asks whether the server is there, in milliseconds. A server that
  // went away without closing its connections, a computer put to sleep
  // for one, leaves a request waiting for as long as the browser lets
  // it: a minute and more.
  var READ_DEADLINE = 10000;
  var PROBE_DEADLINE = 5000;

  // fetch, with what its outcome says of the server noted: an answer of
  // the server's own, or none (the request failed, had no answer by its
  // deadline, or the service worker answered it from its store).
  //
  // A read is given up at its deadline, READ_DEADLINE unless another is
  // passed; the deadline is for the whole answer, its body included. A
  // change has none unless one is passed: giving one up says nothing of
  // whether the server has made it.
  async function serverFetch(url, opts, deadline) {
    var method = ((opts && opts.method) || "GET").toUpperCase();
    var timer = null;
    if ((method === "GET" || deadline) && !(opts && opts.signal)) {
      var gaveUp = new AbortController();
      opts = Object.assign({}, opts, { signal: gaveUp.signal });
      timer = setTimeout(function () {
        gaveUp.abort();
      }, deadline || READ_DEADLINE);
    }
    // What the server has said by now. A request that ends without its
    // answer after the server has said something more says nothing of
    // the server as it is: a read sent down a connection that had died
    // is given up long after a later one was answered.
    var heard = serverAnswers;
    var resp;
    try {
      resp = await fetch(url, opts);
    } catch (e) {
      if (timer !== null) clearTimeout(timer);
      if (heard === serverAnswers) serverUnanswered(url);
      throw e;
    }
    if (storedTimeOf(resp) === null) serverAnswered();
    else if (heard === serverAnswers) serverUnanswered(url);
    return resp;
  }

  async function api(path, opts, deadline) {
    return (await apiAnswer(path, opts, deadline)).data;
  }

  // The answer to a request, with the time it was saved where it is not
  // the server's own (see storedTimeOf).
  async function apiAnswer(path, opts, deadline) {
    if (!opts) opts = {};
    opts.headers = authHeaders(opts.headers);
    var sentAs = opts.headers.Authorization;
    var resp = await serverFetch(API + path, opts, deadline);
    if (resp.status === 401 && storedTimeOf(resp) === null) {
      tokenRefused(sentAs);
      var err401 = new Error("Authentication required");
      err401.status = 401;
      err401.body = {};
      throw err401;
    }
    if (!resp.ok) {
      var body = await resp.json().catch(function () {
        return {};
      });
      var err = new Error(body.error || resp.statusText);
      err.status = resp.status;
      err.body = body;
      // The answer the service worker makes up where it has nothing
      // stored is not the server's refusal.
      err.notTheServers = storedTimeOf(resp) !== null;
      throw err;
    }
    var data;
    try {
      data = await resp.json();
    } catch (e) {
      // The answer began and did not end by the deadline.
      if (e && e.name === "AbortError") serverDoubted();
      throw e;
    }
    return { data: data, savedAt: storedTimeOf(resp) };
  }

  // ====================================================================
  // A token the server refuses
  // ====================================================================

  // The server itself refuses the token a request carried (sentAs, the
  // Authorization header; undefined for a request that carried none):
  // the device was removed at the desktop, or was never paired. The
  // token is forgotten, what the device has stored of the server's data
  // goes with it, and the PIN screen comes up.
  //
  // Not for a request sent before the device was paired again: the
  // token it was refused for is not the one held now.
  function tokenRefused(sentAs) {
    if (authHeaders().Authorization !== sentAs) return;
    localStorage.removeItem(AUTH_TOKEN_KEY);
    forgetStoredData();
    showLoginScreen();
  }

  // The service worker's store of the server's answers (sw.js).
  var DATA_CACHE = "pytodo-data";
  // How long the service worker has to say that it has forgotten its
  // stored answers, in milliseconds. One of an earlier version of the
  // page does not answer at all.
  var WORKER_FORGETS_WITHIN = 2000;

  // The forgetting under way, or the last one. A sign-in waits for it,
  // so that what the page reads afterward is not deleted with the rest.
  var forgetting = Promise.resolve();

  // Empties what the device holds of the server's data: the tasks on
  // screen, the service worker's stored answers and the copy in
  // IndexedDB. The changes not yet sent are kept, and so is what the
  // person has chosen on this device: the theme, the view.
  function forgetStoredData() {
    clearShownData();
    // Which list was chosen is the server's data as well.
    forgetChosenList();
    forgetting = forgetting
      .then(function () {
        return Promise.all([
          workerForgets(),
          deleteDataCache(),
          clearStoredLists(),
        ]);
      })
      .catch(function () {
        /* a store that cannot be reached holds nothing to show either */
      });
    return forgetting;
  }

  // Has the service worker delete its stored answers, and store none
  // that is on its way: an answer asked for while the token was still
  // good would otherwise be stored after the rest has gone. Resolves
  // when the worker says it is done; without a worker, or with one that
  // does not say, deleteDataCache has deleted them all the same.
  function workerForgets() {
    var worker = navigator.serviceWorker && navigator.serviceWorker.controller;
    if (!worker || typeof MessageChannel === "undefined") {
      return Promise.resolve();
    }
    return new Promise(function (resolve) {
      var channel = new MessageChannel();
      var timer = null;
      function done() {
        clearTimeout(timer);
        channel.port1.onmessage = null;
        channel.port1.close();
        resolve();
      }
      timer = setTimeout(done, WORKER_FORGETS_WITHIN);
      channel.port1.onmessage = done;
      try {
        worker.postMessage({ type: "forget-data" }, [channel.port2]);
      } catch (e) {
        done();
      }
    });
  }

  function deleteDataCache() {
    if (typeof caches === "undefined") return Promise.resolve();
    return caches.delete(DATA_CACHE).catch(function () {});
  }

  // What the page shows and holds of the server's data. The page is as
  // one that has started with nothing stored; the next read fills it.
  function clearShownData() {
    serverItems = [];
    cachedItems = [];
    serverBoardData = null;
    cachedBoardData = null;
    cachedLists = [];
    dataSavedAt = null;
    listIsServers = false;
    listNotStored = false;
    boardNotStored = false;
    listPending = false;
    shownListId = null;
    lastItemsFingerprint = "";
    lastListsFingerprint = "";
    lastBoardFingerprint = "";
    if (itemsContainer) itemsContainer.innerHTML = "";
    if (boardContainer) boardContainer.innerHTML = "";
    if (calContainer) calContainer.innerHTML = "";
    nameChosenList("Loading...");
  }

  // ====================================================================
  // Login screen
  // ====================================================================

  var loginScreen = document.getElementById("login-screen");
  var loginPinInput = document.getElementById("login-pin-input");
  var loginBtn = document.getElementById("login-btn");
  var loginError = document.getElementById("login-error");
  var appContainer = document.getElementById("app-container");

  // Whether the PIN screen is up. Behind it nothing tries the server:
  // the device holds no token the server accepts, so every request
  // would be refused, and each refusal would come back here. The page
  // starts again from init() once a PIN has been accepted.
  var pinScreenUp = false;

  function showLoginScreen() {
    var wasUp = pinScreenUp;
    pinScreenUp = true;
    if (loginScreen) loginScreen.classList.remove("hidden");
    if (appContainer) appContainer.classList.add("hidden");
    // Not when the screen is up already: a read that was under way
    // comes back refused, and would empty what is being typed.
    if (!wasUp) {
      if (loginPinInput) {
        loginPinInput.value = "";
        loginPinInput.focus();
      }
      if (loginError) loginError.textContent = "";
    }
    stopPolling();
    disconnectWebSocket();
    // A read of the list under way would bring this screen up again
    // and empty what is being typed into it.
    clearTimeout(listReadAgainTimer);
    listReadAgainTimer = null;
  }

  function hideLoginScreen() {
    pinScreenUp = false;
    if (loginScreen) loginScreen.classList.add("hidden");
    if (appContainer) appContainer.classList.remove("hidden");
  }

  // How long the server has to answer a PIN, in milliseconds. The person
  // is waiting at the button, and a server that is not there can keep a
  // request waiting for more than a minute. A PIN given up may have
  // reached the server all the same: it is then used up, and the next
  // try needs the PIN the desktop shows by then.
  var SIGN_IN_DEADLINE = 10000;

  // Sends the PIN typed on the PIN screen, and starts the page with
  // the token the server gives for it.
  async function signIn() {
    var pin = loginPinInput ? loginPinInput.value.trim() : "";
    if (!pin || pin.length < 4) return;
    if (loginError) loginError.textContent = "";
    loginBtn.disabled = true;
    loginBtn.textContent = "Connecting...";
    try {
      // The server is asked first, with a read. A browser that found the
      // server gone remembers it: Firefox then fails a request that it
      // will not send twice, as this one with the PIN, at once and
      // without trying the server, for as long as no read has reached
      // it again. Nothing reads behind the PIN screen, so without this
      // a right PIN would be turned away after the server is back.
      var there = await serverFetch(
        API + "/status",
        { cache: "no-store" },
        PROBE_DEADLINE,
      );
      if (storedTimeOf(there) !== null) {
        throw new Error("No answer of the server's own");
      }
      var resp = await serverFetch(
        API + "/auth",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pin: pin }),
        },
        SIGN_IN_DEADLINE,
      );
      if (resp.ok) {
        var data = await resp.json();
        // Another token than the one held: what the device has stored
        // was read with that one, or with one the server has refused.
        // Every PIN gives a new token, so this is every sign-in; the
        // stores are as a rule empty by now (tokenRefused).
        if (data.token !== getAuthToken()) forgetStoredData();
        await forgetting;
        setAuthToken(data.token);
        hideLoginScreen();
        init();
      } else {
        var err = await resp.json().catch(function () {
          return {};
        });
        if (loginError) loginError.textContent = err.error || "Invalid PIN";
      }
    } catch (e) {
      // The server went away after it asked for the PIN, or kept the
      // request waiting to its deadline. Nothing the device has stored
      // is touched for that.
      if (loginError) {
        loginError.textContent =
          "Can't reach the server. Try again when it is back.";
      }
    }
    loginBtn.disabled = false;
    loginBtn.textContent = "Connect";
  }

  if (loginBtn) loginBtn.addEventListener("click", signIn);

  if (loginPinInput) {
    loginPinInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        if (loginBtn) loginBtn.click();
      }
    });
    // Auto-submit when 6 digits entered
    loginPinInput.addEventListener("input", function () {
      if (loginPinInput.value.length === 6 && loginBtn) loginBtn.click();
    });
  }

  function getItemUpdatedAt(itemId) {
    for (var i = 0; i < cachedItems.length; i++) {
      if (cachedItems[i].id === itemId) return cachedItems[i].updated_at;
    }
    if (cachedBoardData && cachedBoardData.columns) {
      var cols = Object.keys(cachedBoardData.columns);
      for (var c = 0; c < cols.length; c++) {
        var items = cachedBoardData.columns[cols[c]];
        for (var j = 0; j < items.length; j++) {
          if (items[j].id === itemId) return items[j].updated_at;
        }
      }
    }
    return undefined;
  }

  function getListUpdatedAt(listId) {
    for (var i = 0; i < cachedLists.length; i++) {
      if (cachedLists[i].id === listId) return cachedLists[i].updated_at;
    }
    if (cachedBoardData && cachedBoardData.id === listId)
      return cachedBoardData.updated_at;
    return undefined;
  }

  function updateCachedItemTimestamp(itemId, newUpdatedAt) {
    for (var i = 0; i < cachedItems.length; i++) {
      if (cachedItems[i].id === itemId) {
        cachedItems[i].updated_at = newUpdatedAt;
        return;
      }
    }
  }

  // ====================================================================
  // IndexedDB cache (offline data persistence)
  // ====================================================================

  var IDB_NAME = "pytodo_cache";
  var IDB_VERSION = 1;
  var idb = null;

  function openIDB() {
    return new Promise(function (resolve) {
      if (idb) {
        resolve(idb);
        return;
      }
      var req = indexedDB.open(IDB_NAME, IDB_VERSION);
      req.onupgradeneeded = function (e) {
        var db = e.target.result;
        if (!db.objectStoreNames.contains("lists")) {
          db.createObjectStore("lists", { keyPath: "id" });
        }
        if (!db.objectStoreNames.contains("listItems")) {
          db.createObjectStore("listItems", { keyPath: "listId" });
        }
      };
      req.onsuccess = function (e) {
        idb = e.target.result;
        resolve(idb);
      };
      req.onerror = function () {
        resolve(null);
      }; // Graceful degradation
    });
  }

  async function cacheListsData(lists) {
    var db = await openIDB();
    if (!db) return;
    try {
      var tx = db.transaction("lists", "readwrite");
      var store = tx.objectStore("lists");
      store.clear();
      lists.forEach(function (lst) {
        store.put(lst);
      });
    } catch (e) {
      /* best-effort */
    }
  }

  async function getCachedLists() {
    var db = await openIDB();
    if (!db) return null;
    return new Promise(function (resolve) {
      try {
        var tx = db.transaction("lists", "readonly");
        var req = tx.objectStore("lists").getAll();
        req.onsuccess = function () {
          resolve(req.result);
        };
        req.onerror = function () {
          resolve(null);
        };
      } catch (e) {
        resolve(null);
      }
    });
  }

  // --- Every list is kept for use without the server ---
  //
  // What the server answers for a list is stored here whole: its tasks,
  // its columns and their limits, with the server's stamp of the list
  // and the time. The list view and the board are both drawn from it.
  // The list on screen is stored at every read. The others are read
  // and stored in the background (storeLists) whenever the server's
  // stamp for one differs from the stamp stored, so that any list can
  // be opened without the server, visited before or not.

  // The stamp and time of each stored copy, by list id; null until
  // they have been read from IndexedDB.
  var storedCopies = null;

  async function storeListAnswer(listId, data) {
    var record = {
      listId: listId,
      name: data.name,
      updated_at: data.updated_at,
      items: data.items || [],
      board_columns: data.board_columns || [],
      wip_limits: data.wip_limits || {},
      stamp: data.stamp,
      savedAt: Date.now(),
    };
    // Known as stored where IndexedDB cannot be had as well: the
    // service worker has the answer, and the list is not read again
    // at every turn.
    if (storedCopies !== null) {
      storedCopies[listId] = { stamp: record.stamp, savedAt: record.savedAt };
    }
    var db = await openIDB();
    if (!db) return;
    try {
      var tx = db.transaction("listItems", "readwrite");
      tx.objectStore("listItems").put(record);
    } catch (e) {
      /* best-effort */
    }
  }

  // The stamp and time of every copy stored, by list id.
  async function readStoredCopies() {
    var db = await openIDB();
    if (!db) return {};
    return new Promise(function (resolve) {
      var copies = {};
      try {
        var tx = db.transaction("listItems", "readonly");
        var walk = tx.objectStore("listItems").openCursor();
        walk.onsuccess = function () {
          var cursor = walk.result;
          if (!cursor) {
            resolve(copies);
            return;
          }
          copies[cursor.value.listId] = {
            stamp: cursor.value.stamp,
            savedAt: cursor.value.savedAt,
          };
          cursor.continue();
        };
        walk.onerror = function () {
          resolve(copies);
        };
      } catch (e) {
        resolve(copies);
      }
    });
  }

  // A copy that is still the list is read again after this long, in
  // milliseconds: a day, the interval of the sweep, so that no copy of
  // a list the server has comes near the age at which stored data is
  // swept (KEPT_FOR).
  var LIST_COPY_RENEWED_AFTER = 86400000;

  // One round at a time; lists given while it runs are gone through
  // when it ends.
  var storingLists = false;
  var listsToStore = null;

  // Reads and stores every list whose stored copy is not the list as
  // the server now has it. lists is the server's own answer to
  // /lists. One list at a time, and none once the server gives no
  // answer of its own: the round ends, and the next answer to /lists
  // starts another.
  async function storeLists(lists) {
    listsToStore = lists;
    if (storingLists) return;
    storingLists = true;
    try {
      while (listsToStore !== null) {
        var round = listsToStore;
        listsToStore = null;
        if (storedCopies === null) storedCopies = await readStoredCopies();
        for (var i = 0; i < round.length; i++) {
          var lst = round[i];
          // The list on screen is read, and stored, by its own reads.
          if (lst.id === currentListId) continue;
          if (
            QueueRules.listCopyIsCurrent(
              storedCopies[lst.id],
              lst.stamp,
              Date.now(),
              LIST_COPY_RENEWED_AFTER,
            )
          ) {
            continue;
          }
          if (!serverConnected || pinScreenUp) return;
          var answer;
          try {
            answer = await apiAnswer("/lists/" + lst.id);
          } catch (e) {
            // The server's own refusal: the list is gone, and the next
            // answer to /lists no longer has it. Anything else is no
            // answer of the server's.
            if (e.status !== undefined && !e.notTheServers) continue;
            return;
          }
          if (pinScreenUp || answer.savedAt !== null) return;
          await storeListAnswer(lst.id, answer.data);
        }
      }
    } finally {
      storingLists = false;
    }
  }

  // A list's items as last saved here, with the time (savedAt; absent
  // on one saved before times were kept). null when none is saved.
  async function getCachedListRecord(listId) {
    var db = await openIDB();
    if (!db) return null;
    return new Promise(function (resolve) {
      try {
        var tx = db.transaction("listItems", "readonly");
        var req = tx.objectStore("listItems").get(listId);
        req.onsuccess = function () {
          resolve(req.result || null);
        };
        req.onerror = function () {
          resolve(null);
        };
      } catch (e) {
        resolve(null);
      }
    });
  }

  // Empties the copy kept here. Resolves when that is done, or cannot
  // be done.
  async function clearStoredLists() {
    storedCopies = {};
    var db = await openIDB();
    if (!db) return;
    await new Promise(function (resolve) {
      try {
        var tx = db.transaction(["lists", "listItems"], "readwrite");
        tx.objectStore("lists").clear();
        tx.objectStore("listItems").clear();
        tx.oncomplete = resolve;
        tx.onerror = resolve;
        tx.onabort = resolve;
      } catch (e) {
        resolve();
      }
    });
  }

  // ====================================================================
  // Stored data the server no longer renews
  // ====================================================================

  // How long a stored answer, or a list's saved tasks, is kept without
  // being renewed by the server, in milliseconds: 14 days. Each read
  // the server answers renews what is stored for it, so what is older
  // is for something the page no longer reads: a list that was
  // deleted, a week of the calendar looked at once.
  var KEPT_FOR = 1209600000;
  // The least time between two sweeps, in milliseconds: a day.
  var SWEEP_EVERY = 86400000;
  var SWEPT_AT_KEY = "pytodo_swept_at";

  // Whether the tasks of the current list were last read from the
  // server itself.
  var listIsServers = false;

  // Deletes what the server has not renewed for KEPT_FOR, at most once
  // in SWEEP_EVERY. Called when the server itself has just answered
  // with the lists and with the current list, where there is one: what
  // the page shows has then been renewed, and a device that cannot
  // reach the server keeps all it has, however old. lists is the
  // server's answer.
  function sweepStoredData(lists) {
    var now = Date.now();
    var sweptAt = parseInt(localStorage.getItem(SWEPT_AT_KEY) || "", 10) || 0;
    // A time that is yet to come is no time of a sweep: the device's
    // clock was set back.
    if (sweptAt <= now && now - sweptAt < SWEEP_EVERY) return;
    localStorage.setItem(SWEPT_AT_KEY, String(now));
    var before = now - KEPT_FOR;
    var worker = navigator.serviceWorker && navigator.serviceWorker.controller;
    if (worker) {
      try {
        worker.postMessage({ type: "sweep-data", before: before });
      } catch (e) {
        /* the next sweep asks again */
      }
    }
    sweepStoredLists(before, lists);
  }

  // Whether a list's saved tasks are kept at a sweep: the server still
  // has the list (listIds, a map of ids), and the tasks were saved at
  // or after the time given. Tasks saved before times were kept have
  // not been renewed since, and go.
  function listRecordIsKept(record, before, listIds) {
    return Boolean(listIds[record.listId]) && record.savedAt >= before;
  }

  async function sweepStoredLists(before, lists) {
    var db = await openIDB();
    if (!db) return;
    var listIds = {};
    lists.forEach(function (lst) {
      listIds[lst.id] = true;
    });
    try {
      var tx = db.transaction("listItems", "readwrite");
      var walk = tx.objectStore("listItems").openCursor();
      walk.onsuccess = function () {
        var cursor = walk.result;
        if (!cursor) return;
        if (!listRecordIsKept(cursor.value, before, listIds)) cursor.delete();
        cursor.continue();
      };
    } catch (e) {
      /* best-effort */
    }
  }

  // ====================================================================
  // Offline queue
  // ====================================================================

  function getOfflineQueue() {
    try {
      return JSON.parse(localStorage.getItem(OFFLINE_QUEUE_KEY) || "[]");
    } catch (e) {
      return [];
    }
  }

  // Stores the queue and draws the list again, since what is shown
  // follows from it. While the queue is being sent the list is left as
  // it is (quiet): it is reloaded when the run ends.
  function saveOfflineQueue(queue, quiet) {
    storeQueue(queueCounter() + 1, queue);
    updatePendingBadge();
    updateConnectionIndicator();
    if (!quiet) {
      showQueuedChanges();
      // What a search found in the stored lists follows from the queue
      // as well.
      searchAgain();
    }
  }

  // --- The queue is stored twice ---
  //
  // localStorage is the copy the page works from: it is read and
  // written at once, and every open copy of the page sees it. But a
  // browser writes it to disk some time after the page's write, 20 s
  // and more in Chrome, and one that is killed in that time (swiped
  // away on a phone, or ended by the system) starts again with the
  // queue as it was before: changes shown as not sent are gone, and
  // changes that had been sent are in the queue again. IndexedDB is on
  // disk when it says so. Each save therefore goes to both, with a
  // counter that rises by one, and the page starts from the copy with
  // the higher counter (QueueRules.savedIsNewer).
  var QUEUE_COUNTER_KEY = "pytodo_offline_queue_n";
  // A database of its own: the one for lists and tasks is emptied when
  // the server refuses the device, and the queue is kept then.
  var QUEUE_DB_NAME = "pytodo_queue";
  var QUEUE_STORE = "copy";
  var QUEUE_RECORD = "queue";
  // How long the start of the page waits for the copy in IndexedDB,
  // in milliseconds. A database that does not answer must not keep the
  // page from starting.
  var QUEUE_COPY_WITHIN = 2000;

  // The counter of the queue in localStorage; 0 for a queue stored
  // before there was one.
  function queueCounter() {
    return parseInt(localStorage.getItem(QUEUE_COUNTER_KEY) || "", 10) || 0;
  }

  // Both writes to localStorage are made in one go, so that the browser
  // puts them on disk together.
  function storeQueue(n, queue) {
    localStorage.setItem(OFFLINE_QUEUE_KEY, JSON.stringify(queue));
    localStorage.setItem(QUEUE_COUNTER_KEY, String(n));
    keepQueueCopy(n, queue);
  }

  var queueDb = null;

  function openQueueDb() {
    return new Promise(function (resolve) {
      if (queueDb) {
        resolve(queueDb);
        return;
      }
      var req;
      try {
        req = indexedDB.open(QUEUE_DB_NAME, 1);
      } catch (e) {
        resolve(null);
        return;
      }
      req.onupgradeneeded = function () {
        req.result.createObjectStore(QUEUE_STORE);
      };
      req.onsuccess = function () {
        queueDb = req.result;
        resolve(queueDb);
      };
      req.onerror = function () {
        resolve(null);
      };
    });
  }

  // Writes the queue to IndexedDB, unless a later save is there
  // already: two open copies of the page write in the order of their
  // saves, but their writes need not arrive in it. The browser is
  // asked to have the write on disk before it reports it done.
  async function keepQueueCopy(n, queue) {
    var db = await openQueueDb();
    if (!db) return;
    try {
      var tx;
      try {
        tx = db.transaction(QUEUE_STORE, "readwrite", { durability: "strict" });
      } catch (e) {
        tx = db.transaction(QUEUE_STORE, "readwrite");
      }
      var store = tx.objectStore(QUEUE_STORE);
      var read = store.get(QUEUE_RECORD);
      read.onsuccess = function () {
        var saved = read.result;
        if (saved && typeof saved.n === "number" && saved.n >= n) return;
        store.put({ n: n, queue: queue, savedAt: Date.now() }, QUEUE_RECORD);
      };
    } catch (e) {
      /* the copy in localStorage stands alone, as it did before */
    }
  }

  // The copy in IndexedDB: {n, queue}, or null where there is none or
  // it cannot be read.
  async function readQueueCopy() {
    var db = await openQueueDb();
    if (!db) return null;
    return new Promise(function (resolve) {
      try {
        var read = db
          .transaction(QUEUE_STORE, "readonly")
          .objectStore(QUEUE_STORE)
          .get(QUEUE_RECORD);
        read.onsuccess = function () {
          resolve(read.result || null);
        };
        read.onerror = function () {
          resolve(null);
        };
      } catch (e) {
        resolve(null);
      }
    });
  }

  // At the start of the page, before anything is drawn from the queue
  // or sent from it: the later of the two copies is the queue.
  // Resolves when that is settled, or after QUEUE_COPY_WITHIN; the
  // copy in IndexedDB is still taken up when it comes after that.
  function restoreQueue() {
    var before = queueCounter();
    var late = false;
    var settled = readQueueCopy().then(function (saved) {
      settleQueueCopies(saved, before, late);
    });
    var waited = new Promise(function (resolve) {
      setTimeout(function () {
        late = true;
        resolve();
      }, QUEUE_COPY_WITHIN);
    });
    return Promise.race([settled, waited]).catch(function () {});
  }

  // saved is the copy in IndexedDB; before is the counter in
  // localStorage when it was asked for.
  function settleQueueCopies(saved, before, late) {
    var n = queueCounter();
    if (!QueueRules.savedIsNewer(n, saved)) {
      // IndexedDB has no copy, or an earlier one: it is given this one.
      keepQueueCopy(n, getOfflineQueue());
      return;
    }
    if (n !== before) {
      // The queue was stored here while IndexedDB was being read: that
      // is the latest there is, and it goes above the copy read.
      storeQueue(saved.n + 1, getOfflineQueue());
      return;
    }
    localStorage.setItem(OFFLINE_QUEUE_KEY, JSON.stringify(saved.queue));
    localStorage.setItem(QUEUE_COUNTER_KEY, String(saved.n));
    // The page has started meanwhile, with the earlier queue: it
    // follows the stored one, as it follows another copy's write.
    if (late) followStoredQueue(true);
  }

  // Draws the current list from what the server last sent and the
  // queued changes.
  function showQueuedChanges() {
    var queue = waitingChanges();
    var columns = serverBoardData ? serverBoardData.board_columns : [];
    cachedItems = QueueRules.withQueuedChanges(serverItems, queue, columns);
    cachedBoardData = QueueRules.boardWithQueuedChanges(serverBoardData, queue);
    var focused = focusedTask();
    if (viewMode !== "board") {
      renderItems(cachedItems);
    } else {
      renderBoard(cachedBoardData);
    }
    if (viewMode === "calendar") refreshCalendar();
    focusTaskAgain(focused);
    followShownTask();
  }

  // The rules of the queue are in offline-queue.js, loaded before this
  // script.
  var QueueRules = window.PytodoOfflineQueue;

  // An id for a task the page adds, a random UUID as the server's own
  // are. The page gives the id and sends it with the add, so that the
  // server can tell a second delivery of the same add from another
  // task with the same text, and creates the task once.
  function newItemId() {
    var bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    var hex = "";
    for (var i = 0; i < 16; i++) {
      hex += (bytes[i] + 0x100).toString(16).slice(1);
      if (i === 3 || i === 5 || i === 7 || i === 9) hex += "-";
    }
    return hex;
  }

  // The changes that could not be sent at once: those that are shown
  // as "Not sent" and counted. Every change goes through the queue; one
  // that the server answers at once is in it for a moment only, and is
  // not among these (offline-queue.js).
  function waitingChanges() {
    return QueueRules.waitingOf(getOfflineQueue());
  }

  // Marks what is in the queue as waiting. quiet as for saveOfflineQueue.
  function queueWaitsFromHere(quiet) {
    var queue = getOfflineQueue();
    var waiting = QueueRules.allWaiting(queue);
    if (waiting !== queue) saveOfflineQueue(waiting, quiet);
  }

  // Puts a change into the queue. Returns the time of the queued change
  // that carries it: its own, that of an earlier change it was merged
  // into, or null where it took an earlier change back. One that is
  // apart is merged with no other (QueueRules.withChange).
  function enqueueOfflineEdit(path, opts, apart) {
    var queue = getOfflineQueue();
    var change = {
      path: path,
      opts: opts,
      timestamp: QueueRules.newTimestamp(queue, Date.now()),
    };
    if (apart) change.apart = true;
    var after = QueueRules.withChange(queue, change);
    // Made without the server: it waits from the start.
    if (!serverConnected) after = QueueRules.allWaiting(after);
    saveOfflineQueue(after);
    return QueueRules.carrierOf(after, change);
  }

  function removeQueuedChange(timestamp, quiet) {
    saveOfflineQueue(
      getOfflineQueue().filter(function (entry) {
        return entry.timestamp !== timestamp;
      }),
      quiet,
    );
  }

  // Another open copy of the page stored the queue: a second tab, or
  // the page of a tab closed a moment ago, which the browser keeps for a
  // few seconds. The browser tells every copy but the one that wrote.
  // The count, the connection dot and the list follow the stored queue.
  // The undo steps kept here hold the queue as it was before that write,
  // and putting one back would undo the other copy's work, or queue
  // again a change it has already sent; they are dropped.
  window.addEventListener("storage", function (event) {
    // A cleared storage has no key.
    if (event.key !== null && event.key !== OFFLINE_QUEUE_KEY) return;
    followStoredQueue(
      storedQueueLength(event.newValue) < storedQueueLength(event.oldValue),
    );
  });

  // The stored queue is another than the one this copy of the page
  // drew: shorter is whether it may hold fewer changes than before.
  function followStoredQueue(shorter) {
    clearOfflineUndo();
    updatePendingBadge();
    updateConnectionIndicator();
    // A run that is sending the queue reads the list when it ends, and
    // the notice is kept for then: the run may have begun that read
    // already, with the queue as it was before this write, or may end
    // without one (see replayOfflineQueue). Several notices are kept
    // as one, shorter if any of them was.
    if (replayRunning) {
      queueNoticeKept = {
        shorter:
          shorter || (queueNoticeKept !== null && queueNoticeKept.shorter),
        reads: listReadsBegun,
      };
      return;
    }
    showStoredQueue(shorter);
  }

  // A notice of another copy's write that came while a run was under
  // way here: whether the queue got shorter, and how many reads of the
  // list had begun by then (listReadsBegun). null where none came.
  var queueNoticeKept = null;

  // The list and the board follow the stored queue. A queue that got
  // shorter may have been sent, and the server then has newer data
  // than this copy: the list is read again, and drawn from the answer
  // or, without the server, from the stored one. Otherwise what the
  // server last sent stands, and is drawn now.
  function showStoredQueue(shorter) {
    if (shorter) refreshCurrentList();
    else showQueuedChanges();
    searchAgain();
  }

  function storedQueueLength(text) {
    try {
      return JSON.parse(text || "[]").length || 0;
    } catch (e) {
      return 0;
    }
  }

  // Sends a change to the server. Resolves to what became of it:
  //   "sent"      applied by the server
  //   "queued"    kept, to be sent when the server answers again
  //   "conflict"  the item was changed elsewhere; the list is reloaded
  //   "refused"   the server will not accept it; its reason is shown
  // step, when given, receives the queue before and after a change that
  // is queued: what the Undo of a notice about that change takes back.
  // It also receives the change's id, by which the server knows it, and
  // may ask with "apart" that the change is merged with no other.
  //
  // Every change is put into the queue first, and sent from it at
  // once where the server is there. There is one way to the server:
  // from the moment it is made a change is stored on the device, goes
  // out after the changes made before it, by one copy of the page at a
  // time, and is given up, and kept, when the server falls silent.
  // Sent past the queue, as a change was while the server answered, it
  // was none of that: a page loaded again lost it, and it overtook
  // changes to the same task that were still waiting.
  async function sendOrQueue(path, opts, step) {
    var fate = await queueChange(path, opts, step);
    if (fate.outcome === "conflict") {
      showToast("Updated elsewhere \u2014 refreshing");
      await refreshCurrentList();
    } else if (fate.outcome === "refused") {
      showToast(fate.message || "The change could not be saved");
      await refreshCurrentList();
    }
    return fate.outcome;
  }

  // The changes made whose fate is not known yet: a promise of each.
  var changesUnderWay = [];

  // Resolves once the fate of every change made so far is known, an
  // edit that still waits in the task sheet included: whether all of
  // them are kept, by the server or in the queue. An Undo that went
  // ahead of the change it is meant for took back the one before it.
  async function changesAreKept() {
    flushPendingItemFields();
    var fates = await Promise.all(changesUnderWay);
    return fates.every(function (fate) {
      return fate.outcome === "sent" || fate.outcome === "queued";
    });
  }

  // Makes a change as putThroughQueue does, and counts it among those
  // under way until its fate is known.
  function queueChange(path, opts, step) {
    var change = putThroughQueue(path, opts, step);
    changesUnderWay.push(change);
    function over() {
      changesUnderWay.splice(changesUnderWay.indexOf(change), 1);
    }
    change.then(over, over);
    return change;
  }

  // Puts a change into the queue, has it sent, and resolves to its
  // fate without saying anything of it: {outcome, message, answer},
  // where outcome is as for sendOrQueue, message the server's reason
  // for a refusal, and answer what the server sent back (for a
  // conflict, with the task as the server has it in "current"). The
  // task sheet tells of its own edits in its own place.
  async function putThroughQueue(path, opts, step) {
    var before = getOfflineQueue();
    var carrier = enqueueOfflineEdit(path, opts, Boolean(step && step.apart));
    var after = getOfflineQueue();
    if (step) {
      var carrying = after.find(function (queued) {
        return queued.timestamp === carrier;
      });
      step.changeId = carrying ? QueueRules.changeIdOf(carrying) : null;
    }
    var fate = { outcome: "queued" };
    if (serverConnected && carrier !== null) fate = await changeSent(carrier);
    if (fate.outcome !== "queued") return fate;
    if (step) {
      step.before = before;
      step.after = after;
    }
    // A change that has gone out, with no answer yet, is not taken
    // back by an Undo in the page: the server may have applied it.
    var stillQueued = getOfflineQueue().filter(function (queued) {
      return queued.timestamp === carrier;
    });
    if (stillQueued.length === 0 || !stillQueued[0].sent) {
      pushOfflineUndo(before, after);
    }
    // Queued under a page that counts the server as there: nothing else
    // would send it.
    sendQueueAgainSoon();
    return fate;
  }

  // The changes whose sender waits to hear what became of them: the
  // time of the queued change, and what to call with its fate
  // ({outcome, message}).
  var changeFates = {};

  // Has the queue sent, and resolves to the fate of the change queued
  // at that time: as the server answered it, or "queued" where the
  // runs have ended with it still in the queue.
  function changeSent(timestamp) {
    return new Promise(function (resolve) {
      changeFates[timestamp] = resolve;
      replayOfflineQueue();
    });
  }

  // No run is under way and none follows. What is still queued could
  // not be sent at once: it waits from here on, and is shown. Whoever
  // waits to hear of a change is told: it is still queued, or it is
  // gone from the queue, which another copy of the page has then sent.
  function queueRunsEnded() {
    queueWaitsFromHere();
    var pending = changeFates;
    changeFates = {};
    var queued = {};
    getOfflineQueue().forEach(function (entry) {
      queued[entry.timestamp] = true;
    });
    Object.keys(pending).forEach(function (timestamp) {
      pending[timestamp]({ outcome: queued[timestamp] ? "queued" : "sent" });
    });
    // A search on screen was made without the server, or before the
    // queue was sent to it.
    searchAgain();
  }

  // The queue is sent when the server is found again (resumeWithServer)
  // and when a WebSocket opens. A change can be left in it while
  // neither happens: one that failed under a WebSocket that goes on
  // answering, or a sending cut short. It is therefore sent again
  // after a wait, which doubles while changes stay, for as long as the
  // page counts the server as there.
  var QUEUE_AGAIN_AFTER = 3000;
  var QUEUE_AGAIN_AT_MOST = 60000;
  var queueAgainTimer = null;
  var queueAgainWait = QUEUE_AGAIN_AFTER;
  function sendQueueAgainSoon() {
    if (getOfflineQueue().length === 0) {
      queueAgainWait = QUEUE_AGAIN_AFTER;
      return;
    }
    if (queueAgainTimer !== null || !serverConnected || pinScreenUp) return;
    queueAgainTimer = setTimeout(function () {
      queueAgainTimer = null;
      if (serverConnected && !pinScreenUp) replayOfflineQueue();
    }, queueAgainWait);
    queueAgainWait = Math.min(queueAgainWait * 2, QUEUE_AGAIN_AT_MOST);
  }

  var replayRunning = false;
  // A run was asked for while one was under way.
  var replayAskedFor = false;

  // The lock every open copy of the page holds while it sends the
  // queue: a second tab or window, or the page of a tab closed a moment
  // ago, reads the same stored queue, and two that sent at the same
  // time would both read the same change as the next and both send it.
  var QUEUE_LOCK = "pytodo-queue-send";

  // Runs with the lock held, once it is free: at once without the Web
  // Locks API, as before there was a lock. The browser frees the lock
  // of a copy that is closed.
  function withQueueLock(run) {
    var locks = navigator.locks;
    if (!locks || typeof locks.request !== "function") return run();
    return locks.request(QUEUE_LOCK, run);
  }

  // Sends the queued changes. One run at a time in this copy of the
  // page, and across the copies one at a time by the lock. The server
  // being found again, a WebSocket opening and the queue's own tries
  // all ask for it; a run asked for while one is under way follows
  // when that one ends, since what it was asked for may have come
  // after the run had passed it.
  async function replayOfflineQueue() {
    if (replayRunning) {
      replayAskedFor = true;
      return;
    }
    if (getOfflineQueue().length === 0) {
      queueRunsEnded();
      return;
    }
    replayRunning = true;
    var result = null;
    var asStored = JSON.stringify(getOfflineQueue());
    try {
      result = await withQueueLock(async function () {
        // Read again now that the lock is held: another copy may have
        // sent the queue while this one waited, or the server may have
        // fallen silent.
        if (!serverConnected || getOfflineQueue().length === 0) return null;
        // The server is asked first, with a read. A browser that found
        // the server gone remembers it: Firefox then fails a change at
        // once, without trying the server, until a read has reached it
        // again. A WebSocket that opens is no such read.
        var sentAs = authHeaders().Authorization;
        var there = await serverFetch(
          API + "/status",
          { cache: "no-store", headers: authHeaders() },
          PROBE_DEADLINE,
        );
        // The server refuses the device: the changes are kept, and
        // sent once it has been paired again.
        if (there.status === 401 && storedTimeOf(there) === null) {
          tokenRefused(sentAs);
          return null;
        }
        return await sendQueuedChanges();
      });
    } catch (e) {
      /* no answer to the read: the changes stay queued */
    }
    try {
      // With the lock given back: the list is read here, and a server
      // that is slow to answer that must not keep another copy waiting.
      if (result) {
        await showQueueRun(result);
      } else if (JSON.stringify(getOfflineQueue()) !== asStored) {
        // Another copy sent the queue while this one waited for the
        // lock. This copy did not follow the stored queue meanwhile
        // (followStoredQueue leaves the list to the end of a run), so
        // the list is read now.
        await refreshCurrentList();
      }
    } catch (e) {
      /* the list could not be read; the run has ended all the same */
    } finally {
      replayRunning = false;
      // Another copy stored the queue during this run. A read of the
      // list that began after that shows it; one that began before
      // drew the queue as it was, and with none begun nothing has
      // shown it: the notice is followed now.
      var kept = queueNoticeKept;
      queueNoticeKept = null;
      if (kept !== null && kept.reads === listReadsBegun) {
        showStoredQueue(kept.shorter);
      }
      var again = replayAskedFor;
      replayAskedFor = false;
      if (
        again &&
        serverConnected &&
        !pinScreenUp &&
        getOfflineQueue().length > 0
      ) {
        replayOfflineQueue();
      } else {
        queueRunsEnded();
        // What is left is tried again; an empty queue starts the waits
        // short the next time.
        sendQueueAgainSoon();
      }
    }
  }

  // The queued change that is on its way to the server, where it can
  // be given up: its AbortController.
  var queuedSend = null;

  // The server has fallen silent with a queued change on its way to
  // it. The change is given up, and stays queued: its run ends, and the
  // lock goes to whichever copy sends next. Without this the run would
  // hold the lock for as long as the browser lets the request wait,
  // which is a minute and more.
  function giveUpQueuedSend() {
    if (queuedSend) queuedSend.abort();
  }

  // How long a queued change is on its way before the server is asked
  // whether it is there, in milliseconds; after that it is asked again
  // each time the question before has had its time (PROBE_DEADLINE).
  //
  // A page in view asks over its WebSocket at intervals, and so learns
  // that the server has fallen silent. A page out of view asks nothing,
  // and one without a WebSocket only reads its list: a change sent from
  // such a page would wait, and hold the lock, for as long as the
  // browser lets it. The question is therefore put for the change
  // itself. With no answer the server is taken for silent
  // (probeServer), and the change is given up: 8 s at most after it
  // was sent.
  var QUEUED_SEND_ASKED_AFTER = 3000;
  var queuedSendWatch = null;

  function watchQueuedSend(wait) {
    clearTimeout(queuedSendWatch);
    queuedSendWatch = setTimeout(function () {
      queuedSendWatch = null;
      probeServer();
      watchQueuedSend(PROBE_DEADLINE);
    }, wait);
  }

  // Sends the queue, change by change, and resolves to what became of
  // the run, as far as nobody waits to hear of a change by itself
  // (changeFates): how many changes had waited when the run began, how
  // many the server refused as conflicts, and how many it would not
  // apply.
  async function sendQueuedChanges() {
    var waited = waitingChanges().length;
    if (waited > 0) {
      showToast(
        "Syncing " +
          waited +
          " offline change" +
          (waited > 1 ? "s" : "") +
          "...",
      );
    }
    var tried = {}; // timestamps of the changes sent in this run
    var heldItems = {}; // items with a change that stays queued
    var latest = {}; // item id → updated_at from the replies of this run
    var conflicts = 0;
    var refused = 0;
    for (;;) {
      // Read the stored queue each time round: a change can be queued
      // or removed while the run waits for the server.
      var entry = QueueRules.nextToSend(getOfflineQueue(), tried, heldItems);
      if (!entry) break;
      tried[entry.timestamp] = true;
      entry = readyQueuedChange(entry);
      if (!entry) continue;
      var kind = QueueRules.kindOf(entry);
      var itemId = QueueRules.itemIdOf(entry.path);
      var opts = entry.opts || {};
      if (itemId && latest[itemId] !== undefined) {
        opts = QueueRules.withUpdatedAt(opts, latest[itemId]);
      }
      opts = Object.assign({}, opts, { headers: authHeaders(opts.headers) });
      // A change that is given up may have reached the server, and is
      // sent again later. That does no harm: the server applies a
      // change once, by the id it carries.
      var givenUp = new AbortController();
      opts.signal = givenUp.signal;
      var resp;
      queuedSend = givenUp;
      watchQueuedSend(QUEUED_SEND_ASKED_AFTER);
      try {
        resp = await serverFetch(API + entry.path, opts);
      } catch (e) {
        // No answer: the rest would fail in the same way.
        break;
      } finally {
        queuedSend = null;
        clearTimeout(queuedSendWatch);
        queuedSendWatch = null;
      }
      if (resp.status === 401) {
        // The server refuses the device: the PIN screen comes up, and
        // the changes are kept for when it has been paired again.
        tokenRefused(opts.headers.Authorization);
        break;
      }
      var outcome = QueueRules.replyOutcome(resp.status, kind);
      if (outcome === "kept") {
        if (itemId) heldItems[itemId] = true;
        continue;
      }
      // Removed as soon as the server has answered, so that a page
      // closed during the run does not send the change a second time.
      removeQueuedChange(entry.timestamp, true);
      var answer = null;
      try {
        answer = await resp.json();
      } catch (e) {
        /* no parseable body */
      }
      var fate = { outcome: outcome, answer: answer };
      if (outcome === "refused" && answer) fate.message = answer.error;
      if (outcome === "sent" && itemId && answer && answer.updated_at) {
        latest[itemId] = answer.updated_at;
      }
      var tell = changeFates[entry.timestamp];
      if (tell) {
        // Whoever made the change is waiting, and says what became of it.
        delete changeFates[entry.timestamp];
        tell(fate);
      } else {
        if (outcome === "conflict") conflicts++;
        if (outcome === "refused") refused++;
      }
    }
    return { waited: waited, conflicts: conflicts, refused: refused };
  }

  // Makes a queued change ready to go out, in the stored queue: it has
  // the id the server knows it by, and is marked as sent, before the
  // request is made (QueueRules.readyToSend). Returns the change as it
  // is stored now; null where it is no longer queued.
  function readyQueuedChange(entry) {
    if (entry.sent && QueueRules.hasItsId(entry)) return entry;
    saveOfflineQueue(
      QueueRules.readyToSend(getOfflineQueue(), entry.timestamp, newItemId),
      true,
    );
    // The undo steps kept here hold the queue as it was before this
    // change went out; putting one back would take a change out of the
    // queue that the server may have applied.
    clearOfflineUndo();
    var stored = getOfflineQueue().filter(function (queued) {
      return queued.timestamp === entry.timestamp;
    });
    return stored.length > 0 ? stored[0] : null;
  }

  // Says what became of a run that sent changes which had waited, and
  // reads the list. A run that sent only changes made a moment ago says
  // nothing: sendOrQueue has told whoever made them.
  async function showQueueRun(result) {
    var conflicts = result.conflicts;
    var refused = result.refused;
    if (result.waited === 0 && conflicts === 0 && refused === 0) return;
    var remaining = getOfflineQueue().length;
    if (conflicts > 0) {
      showToast(
        conflicts +
          " change" +
          (conflicts > 1 ? "s" : "") +
          " conflicted (data updated elsewhere)",
      );
    }
    if (refused > 0) {
      showToast(
        refused +
          " change" +
          (refused > 1 ? "s" : "") +
          " could not be applied",
      );
    }
    if (remaining > 0) {
      showToast(
        remaining + " change" + (remaining > 1 ? "s" : "") + " still pending",
      );
    } else if (conflicts === 0 && refused === 0) {
      showToast("All changes synced");
    }
    await refreshCurrentList();
  }

  // Pending changes badge on nav
  function updatePendingBadge() {
    var badge = document.getElementById("nav-pending-badge");
    var queue = waitingChanges();
    if (badge) {
      badge.textContent = String(queue.length);
      badge.classList.toggle("hidden", queue.length === 0);
    }
  }

  // The server gave an answer of its own over HTTP. Nothing else says
  // that it is reached: a WebSocket that opens, or answers, does not.
  // One was seen to answer every "ping" while no read of the page got
  // through to the server, and the page showed stored tasks as current
  // for as long as that lasted (#120).
  function serverAnswered() {
    serverAnswers += 1;
    if (serverConnected) return;
    serverConnected = true;
    // Undo at the server takes over once the queue has been sent.
    clearOfflineUndo();
    showConnection();
    if (appReady && !pinScreenUp) resumeWithServer();
  }

  // A request failed, got no answer by its deadline, or was answered
  // from the service worker's store, and the server has said nothing
  // since it was made. Where it was the question whether the server is
  // there (/status), the server is silent. After any other request the
  // question is put (serverDoubted), and its answer decides.
  function serverUnanswered(url) {
    if (url === API + "/status") serverSilent();
    else serverDoubted();
  }

  // A request other than the question came to nothing. That alone says
  // little of the server as it is: the request may have waited in the
  // browser behind others made while the server was away. The server
  // is asked directly, over HTTP, whatever its WebSocket does. Asked
  // once for however many requests come to nothing meanwhile.
  var doubtAsked = false;
  function serverDoubted() {
    if (!serverConnected || doubtAsked) return;
    doubtAsked = true;
    probeServer().then(function () {
      doubtAsked = false;
    });
  }

  // The server does not answer.
  function serverSilent() {
    if (!serverConnected) return;
    serverConnected = false;
    showConnection();
    giveUpQueuedSend();
    giveUpServerOnly();
    if (appReady && !pinScreenUp) waitForServer();
  }

  // While the server answers the page listens on the WebSocket, asks at
  // intervals until that is open, and sends what was queued.
  function resumeWithServer() {
    // A try that was waiting its turn is dropped: left in place it
    // would hold the next one back by its whole wait.
    clearTimeout(wsReconnectTimer);
    wsReconnectTimer = null;
    wsReconnectDelay = 1000;
    connectWebSocket();
    if (!webSocketOpen()) startPolling();
    replayOfflineQueue();
    refreshCurrentList();
    fetchUndoState();
    // A change sent straight to the server may have been given up
    // while the server was silent, with its outcome unknown: the sort
    // order is read here, as the list, the lists and the undo state
    // are above.
    fetchSortTiers();
  }

  // While it does not, nothing is asked at intervals: the WebSocket is
  // tried again after a growing wait, and the server asked with it.
  function waitForServer() {
    stopPolling();
    // The tries start short: a try left waiting from the time the
    // server answered may be half a minute away.
    clearTimeout(wsReconnectTimer);
    wsReconnectTimer = null;
    wsReconnectDelay = 1000;
    scheduleReconnect();
  }

  // Asks the server whether it is there, over HTTP. What follows from
  // the answer, or from none by PROBE_DEADLINE, is serverFetch's: the
  // server is there, or silent (serverUnanswered). The service worker
  // leaves a read made with "no-store" to the network: what it has
  // stored would be no answer to this. The promise ends when the
  // question does, answered or not.
  function probeServer() {
    return api("/status", { cache: "no-store" }, PROBE_DEADLINE).catch(
      function () {
        /* no answer: serverFetch has seen to it */
      },
    );
  }

  // --- A change that goes straight to the server ---
  //
  // The changes that are not queued (see below: what cannot be done
  // without the server) are sent here. One that is on its way when the
  // server stops answering is not left to wait for as long as the
  // browser lets a request wait, a minute and more: the server is
  // asked whether it is there while the change waits, as for a queued
  // change (watchQueuedSend), and the change is given up when the
  // server is taken for silent. The server may have made the change
  // before it fell silent, so nothing is said of a failure: the page
  // shows the server's state when it is reached again.
  var NO_ANSWER =
    "No answer from the server. What it did will show when it is reached again.";

  // The changes on their way straight to the server, each by the
  // AbortController that gives it up.
  var serverOnlySends = [];
  var serverOnlyWatch = null;

  // The server has fallen silent: every such change is given up.
  function giveUpServerOnly() {
    serverOnlySends.slice().forEach(function (givenUp) {
      givenUp.abort();
    });
  }

  // While such a change is on its way the server is asked whether it
  // is there: after QUEUED_SEND_ASKED_AFTER, then each time the
  // question before has had its time. One watch for however many; it
  // ends with the last of them (serverOnly).
  function watchServerOnly(wait) {
    clearTimeout(serverOnlyWatch);
    serverOnlyWatch = setTimeout(function () {
      serverOnlyWatch = null;
      probeServer();
      watchServerOnly(PROBE_DEADLINE);
    }, wait);
  }

  // Sends a change straight to the server, and gives its answer as
  // api() does. Where the server gave no answer of its own (the
  // request failed, or was given up) the person is told so here, once,
  // and the error says it (noAnswer): the caller has nothing to add,
  // and nothing to put back.
  async function serverOnly(path, opts) {
    var givenUp = new AbortController();
    opts = Object.assign({}, opts, { signal: givenUp.signal });
    serverOnlySends.push(givenUp);
    if (serverOnlyWatch === null) watchServerOnly(QUEUED_SEND_ASKED_AFTER);
    try {
      return await api(path, opts);
    } catch (e) {
      if (e.status === undefined || e.notTheServers) {
        e.noAnswer = true;
        showToast(NO_ANSWER);
      }
      throw e;
    } finally {
      serverOnlySends.splice(serverOnlySends.indexOf(givenUp), 1);
      if (serverOnlySends.length === 0) {
        clearTimeout(serverOnlyWatch);
        serverOnlyWatch = null;
      }
    }
  }

  // --- What cannot be done without the server ---
  //
  // A change to a task is kept and sent later. A change to what the
  // tasks are kept in is not: creating, renaming and deleting a list,
  // renaming a column, its limit and its deletion, a board layout, the
  // sort order, a restore from the trash, and the Undo and Redo of what
  // the server did. Each refers to a state that every waiting change
  // was made on. Their controls stay where they are and, while the
  // server cannot be reached, look disabled, say why, and do nothing:
  // pressed, they failed with a notice before.
  var NEEDS_SERVER = "Not available while the server can't be reached";

  // Marks a control as one that needs the server. It follows the
  // connection from then on (showServerOnlyControls).
  function needsServer(control) {
    control.setAttribute("data-needs-server", "");
    showWhetherAvailable(control, serverConnected);
    return control;
  }

  // The look of a control that needs the server: while it is not
  // available, muted text on the page's own fill inside a dashed line
  // (style.css, .needs-server-off), with the reason in words where it
  // has a line for it.
  function showWhetherAvailable(control, available) {
    control.classList.toggle("needs-server-off", !available);
    if (available) control.removeAttribute("aria-disabled");
    else control.setAttribute("aria-disabled", "true");
    // The list of a select opens before any click is heard: it is
    // disabled as the browser does it, and the line above it says why.
    if (control.tagName === "SELECT") control.disabled = !available;
    var reason = control.querySelector(".needs-server-reason");
    if (reason) reason.classList.toggle("hidden", available);
  }

  function showServerOnlyControls() {
    document
      .querySelectorAll("[data-needs-server]")
      .forEach(function (control) {
        showWhetherAvailable(control, serverConnected);
      });
    document.querySelectorAll(".needs-server-note").forEach(function (note) {
      note.classList.toggle("hidden", serverConnected);
    });
    updateUndoButtons();
  }

  // A line for the top of a sheet whose controls need the server,
  // shown while it cannot be reached.
  function createNeedsServerNote(text) {
    var note = document.createElement("p");
    note.className = "needs-server-note";
    note.setAttribute("role", "status");
    note.textContent = text;
    note.classList.toggle("hidden", serverConnected);
    return note;
  }

  // For a change that needs the server and was begun while it was
  // there: a name being typed, a question being answered, a key. True,
  // having said why, when the server cannot be reached.
  function withoutServer() {
    if (serverConnected) return false;
    showToast(NEEDS_SERVER);
    return true;
  }

  // A control that is not available does nothing when it is pressed,
  // whatever is listening on it, and says why. Before any listener of
  // the control itself: it is asked first, on the document.
  function refuseWithoutServer(e) {
    var control =
      e.target && e.target.closest
        ? e.target.closest(".needs-server-off")
        : null;
    if (!control) return;
    e.preventDefault();
    e.stopPropagation();
    showToast(NEEDS_SERVER);
  }
  document.addEventListener("click", refuseWithoutServer, true);

  // The notice, the dot and the count of unsent changes follow the
  // state.
  function showConnection() {
    if (offlineBanner) {
      offlineBanner.classList.toggle("hidden", serverConnected);
      if (!serverConnected) {
        // Tasks the server gave are as old as its last answer.
        var savedAt = dataSavedAt === null ? lastSyncTime : dataSavedAt;
        if (offlineBannerText) {
          offlineBannerText.textContent = connectionNotice(
            navigator.onLine,
            savedAt,
            new Date(),
          );
        }
      }
    }
    updateConnectionIndicator();
    updatePendingBadge();
    showServerOnlyControls();
  }

  // What the notice says while the server does not answer. savedAt is
  // the time the tasks on screen were saved, in milliseconds; 0 when it
  // is not known.
  function connectionNotice(deviceOnline, savedAt, now) {
    var text = deviceOnline ? "Can't reach the server." : "Offline.";
    if (savedAt) {
      text += " Showing data saved " + savedWhen(new Date(savedAt), now) + ".";
    }
    return text;
  }

  // "at 16:34" for a time today, "at 16:34 yesterday", and "on Nov 17
  // at 16:34" for an earlier day, with the year when it is another.
  function savedWhen(saved, now) {
    var time =
      "at " +
      String(saved.getHours()).padStart(2, "0") +
      ":" +
      String(saved.getMinutes()).padStart(2, "0");
    var savedDay = new Date(saved);
    savedDay.setHours(0, 0, 0, 0);
    var today = new Date(now);
    today.setHours(0, 0, 0, 0);
    var days = Math.round((today - savedDay) / 86400000);
    if (days === 0) return time;
    if (days === 1) return time + " yesterday";
    var format = { month: "short", day: "numeric" };
    if (saved.getFullYear() !== now.getFullYear()) format.year = "numeric";
    return "on " + saved.toLocaleDateString(undefined, format) + " " + time;
  }

  // The tasks on screen are from this time (see dataSavedAt).
  function setDataSavedAt(savedAt) {
    dataSavedAt = savedAt;
    if (!serverConnected) showConnection();
  }

  function updateConnectionIndicator() {
    if (!connectionDot) return;
    var queue = waitingChanges();
    var hasPending = queue.length > 0;
    connectionDot.classList.remove("online", "pending", "offline");
    if (!serverConnected) {
      connectionDot.classList.add("offline");
      connectionDot.title = navigator.onLine
        ? "Can't reach the server"
        : "Offline";
    } else if (hasPending) {
      connectionDot.classList.add("pending");
      connectionDot.title =
        queue.length + " change" + (queue.length > 1 ? "s" : "") + " pending";
    } else {
      connectionDot.classList.add("online");
      connectionDot.title = "Connected";
    }
    updateLastSyncedText();
  }

  function markSynced() {
    lastSyncTime = Date.now();
    updateConnectionIndicator();
  }

  function updateLastSyncedText() {
    if (!lastSyncedEl) return;
    if (!serverConnected) {
      lastSyncedEl.textContent = "Offline";
      return;
    }
    if (lastSyncTime === 0) {
      lastSyncedEl.textContent = "";
      return;
    }
    var ago = Math.round((Date.now() - lastSyncTime) / 1000);
    if (ago < 5) {
      lastSyncedEl.textContent = "Just now";
    } else if (ago < 60) {
      lastSyncedEl.textContent = ago + "s ago";
    } else {
      var mins = Math.round(ago / 60);
      lastSyncedEl.textContent = mins + "m ago";
    }
  }

  // The device has a network again: the server is tried now, without
  // the wait that had built up. What follows is the answer's.
  window.addEventListener("online", function () {
    showConnection();
    if (pinScreenUp) return;
    wsReconnectDelay = 1000;
    connectWebSocket();
    probeServer();
  });

  // Without a network the server cannot answer, and it is not tried
  // again until there is one.
  window.addEventListener("offline", function () {
    serverSilent();
    showConnection();
    stopPolling();
    disconnectWebSocket();
  });

  // ====================================================================
  // Hash routing
  // ====================================================================

  function getRoute() {
    var hash = location.hash || "#/";
    if (hash === "#" || hash === "#/") return { view: "home", id: null };
    if (hash.startsWith("#/search")) return { view: "search", id: null };
    if (hash.startsWith("#/settings")) return { view: "settings", id: null };
    if (hash.startsWith("#/item/"))
      return { view: "item", id: hash.substring(7) };
    return { view: "home", id: null };
  }

  function navigateTo(view) {
    if (view === "home") location.hash = "#/";
    else location.hash = "#/" + view;
  }

  var prevView = "home";
  var viewOrder = ["home", "search", "settings"];

  // Puts a view on screen.
  function showView(activeView) {
    document.querySelectorAll("#main > .view").forEach(function (el) {
      el.classList.remove("active", "slide-in-left", "slide-in-right");
    });
    var viewEl = document.getElementById("view-" + activeView);
    if (viewEl) {
      viewEl.classList.add("active");
      // Slide direction based on nav order
      if (activeView !== prevView) {
        var fromIdx = viewOrder.indexOf(prevView);
        var toIdx = viewOrder.indexOf(activeView);
        viewEl.classList.add(
          toIdx > fromIdx ? "slide-in-right" : "slide-in-left",
        );
      }
      prevView = activeView;
    }

    // Update nav buttons
    bottomNav.querySelectorAll(".nav-btn[data-view]").forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.view === activeView);
    });

    // Show view toggle only on home
    if (viewToggle) {
      viewToggle.classList.toggle("hidden", activeView !== "home");
    }

    showHeaderTitle();
    markChosenList();
    // The room may have changed while the calendar was not on screen.
    if (activeView === "home") _fitCalendar();
  }

  function onRouteChange() {
    var route = getRoute();
    var before = prevView;
    // A result opened in a wide window opens beside the results. The
    // address's own entry in the history says so: Back and Forward come
    // to it as it was, and so does a page loaded again.
    if (
      route.view === "item" &&
      tappedTask === route.id &&
      before === "search" &&
      wideWindow.matches
    ) {
      history.replaceState({ over: "search" }, "");
    }
    var activeView = shownView();
    showView(activeView);
    if (route.view === "item") {
      openDetailSheet(route.id);
    } else {
      // Away from a task by the browser's Back, for one: its sheet
      // stayed over the view the address had gone back to.
      leaveDetailSheet();
    }

    // Trigger view-specific actions. Results that were on screen beside
    // a task stay, and are only brought up to date.
    if (activeView === "search") {
      if (before !== "search") refreshSearch();
      else if (route.view === "search") searchAgain();
    }
    if (activeView === "settings") refreshSettings();
    if (searchFieldAwaited) goToSearchField();
    // The address has changed: a tap is not counted for a later one.
    tappedTask = null;
  }

  window.addEventListener("hashchange", onRouteChange);

  // ====================================================================
  // The arrangement of a wide window (#66)
  // ====================================================================

  // The view the address is of. A task opens over the home view, or in
  // a wide window beside the results it was found among (see
  // onRouteChange).
  function shownView() {
    var view = getRoute().view;
    if (view !== "item") return view;
    var over = history.state && history.state.over;
    return wideWindow.matches && over === "search" ? "search" : "home";
  }

  // The header names the view. In a wide window the home view is named
  // by its list: the button that names it in a narrow one is not there.
  function showHeaderTitle() {
    if (!headerTitle) return;
    var view = shownView();
    var titles = { home: "PyTodo-Qt", search: "Search", settings: "Settings" };
    var title = titles[view] || "PyTodo-Qt";
    if (view === "home" && wideWindow.matches) {
      var chosen = cachedLists.find(function (lst) {
        return lst.id === currentListId;
      });
      if (chosen) title = chosen.name;
    }
    headerTitle.textContent = title;
  }

  // Marks the list on screen among the lists. In a wide window none is
  // marked beside Search or Settings: the view is of no one list there.
  function markChosenList() {
    if (!listSheetBody) return;
    var shown = !wideWindow.matches || shownView() === "home";
    listSheetBody.querySelectorAll(".list-row").forEach(function (row) {
      var chosen = shown && row.dataset.listId === currentListId;
      row.classList.toggle("active", chosen);
      var name = row.querySelector(".list-row-name");
      if (!name) return;
      if (chosen) name.setAttribute("aria-current", "true");
      else name.removeAttribute("aria-current");
    });
  }

  // The words on the list button, and what follows the chosen list
  // with them: the header's title and the mark among the lists.
  function nameChosenList(text) {
    if (listPickerName) listPickerName.textContent = text;
    showHeaderTitle();
    markChosenList();
  }

  // Puts the lists and the bar where the window's width has them. In a
  // wide window the bar stands at the side with the lists in it, and
  // comes first in the page, for Tab and a screen reader as for the
  // eye. In a narrow one it is at the bottom and last, and the lists
  // are in their sheet.
  function arrangePage() {
    if (!bottomNav || !navLists || !listPanel || !listSheet) return;
    var container = bottomNav.parentElement;
    if (wideWindow.matches) {
      releaseFocusTrap(listSheet);
      listSheet.classList.remove("closing");
      listSheet.classList.add("hidden");
      navLists.appendChild(listPanel);
      container.insertBefore(bottomNav, container.firstChild);
      renderListSheetBody(cachedLists);
    } else {
      listSheet.querySelector(".sheet-content").appendChild(listPanel);
      container.appendChild(bottomNav);
    }
    arrangeDetailSheet();
    showHeaderTitle();
    markChosenList();
  }

  // The task sheet is a dialog over the page in a narrow window. In a
  // wide one it is a part of the page beside the view: nothing is
  // behind it, and Tab goes in and out of it.
  function arrangeDetailSheet() {
    if (!detailSheet) return;
    if (wideWindow.matches) {
      releaseFocusTrap(detailSheet);
      detailSheet.setAttribute("role", "region");
      detailSheet.removeAttribute("aria-modal");
      return;
    }
    detailSheet.setAttribute("role", "dialog");
    detailSheet.setAttribute("aria-modal", "true");
    if (detailSheet.classList.contains("hidden")) return;
    holdFocus(detailSheet);
    // The page behind it is out of reach now, and the focus with it.
    var active = document.activeElement;
    if (!active || !active.closest(".sheet")) focusInPlace(detailClose);
  }

  // The window made wider or narrower across that width.
  wideWindow.addEventListener("change", function () {
    var before = prevView;
    arrangePage();
    showView(shownView());
    markOpenTask();
    // A page loaded in a narrow window has not searched yet.
    if (appReady && shownView() === "search" && before !== "search") {
      refreshSearch();
    }
  });

  // ====================================================================
  // View mode toggle (list <-> board)
  // ====================================================================

  // The person chose a kind of view: it is kept for this tab and for
  // the device. Showing the view a page starts with keeps nothing new.
  function chooseViewMode(mode) {
    keepPlace(VIEW_MODE_KEY, mode);
    setViewMode(mode);
  }

  function setViewMode(mode) {
    viewMode = mode;

    var listView = document.getElementById("list-view");
    var boardView = document.getElementById("board-view");
    var calendarView = document.getElementById("calendar-view");
    if (listView) listView.classList.toggle("active", mode === "list");
    if (boardView) boardView.classList.toggle("active", mode === "board");
    if (calendarView)
      calendarView.classList.toggle("active", mode === "calendar");

    viewBtns.forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.view === mode);
    });

    if (mode === "board") {
      renderBoard(cachedBoardData, true);
    } else if (mode === "calendar") {
      renderCalendar();
    } else {
      renderItems(cachedItems, true);
    }
  }

  viewBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      chooseViewMode(btn.dataset.view);
    });
  });

  // Keyboard shortcut for desktop web users
  document.addEventListener("keydown", function (e) {
    if (e.ctrlKey && e.shiftKey && e.key === "B") {
      e.preventDefault();
      var modes = ["list", "board", "calendar"];
      var nextIdx = (modes.indexOf(viewMode) + 1) % modes.length;
      chooseViewMode(modes[nextIdx]);
    }
  });

  // ====================================================================
  // Three-tier sorting (matches desktop _sort_fragment)
  // ====================================================================

  var currentSortTiers = [
    { dimension: "completion", reverse: false },
    { dimension: "due_date", reverse: false },
    { dimension: "priority", reverse: false },
  ];
  var sortUpdatedAt = 0;
  // The order the server last gave or took, as text: what a save that
  // fails goes back to.
  var confirmedSortTiers = JSON.stringify(currentSortTiers);

  // Fetch sort tiers from API (non-blocking, falls back to defaults)
  function fetchSortTiers() {
    serverFetch(API + "/sort", { headers: authHeaders() })
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (data) {
        if (data && data.sort_tiers && data.sort_tiers.length === 3) {
          // Another order than the one on screen: the tasks are drawn
          // in it. So after a save whose answer never came, and at a
          // start where the list was drawn before this was answered.
          var other =
            JSON.stringify(data.sort_tiers) !==
            JSON.stringify(currentSortTiers);
          currentSortTiers = data.sort_tiers;
          confirmedSortTiers = JSON.stringify(currentSortTiers);
          if (data.updated_at != null) sortUpdatedAt = data.updated_at;
          if (other) {
            syncSortSheetUI();
            showSortOrder();
          } else {
            updateSortButtonLabel();
          }
        }
      })
      .catch(function () {
        /* keep defaults */
      });
  }

  function updateSortButtonLabel() {
    if (!sortBtn) return;
    var dim = currentSortTiers[0].dimension;
    var labels = {
      completion: "Completion",
      due_date: "Due Date",
      priority: "Priority",
    };
    var arrow = currentSortTiers[0].reverse ? "\u2193" : "\u2191";
    sortBtn.textContent = "Sort: " + (labels[dim] || dim) + " " + arrow;
  }

  /**
   * Compute a comparable sort-key array for an item, matching the desktop
   * _sort_fragment() function exactly.
   *
   * Each tier appends one or more values to the key array. The resulting
   * arrays are compared element-by-element in sortItems().
   */
  function sortKey(item, tiers) {
    var key = [];
    for (var i = 0; i < tiers.length; i++) {
      var dim = tiers[i].dimension;
      var rev = tiers[i].reverse;
      if (dim === "completion") {
        var val = item.complete ? 1 : 0;
        key.push(rev ? -val : val);
      } else if (dim === "due_date") {
        if (!item.due_date) {
          // No date — always sorts last (regardless of reverse)
          key.push(1, 0, 0);
        } else {
          // Date ordinal from ISO string (days since epoch for comparison)
          var d = new Date(item.due_date + "T00:00:00");
          var dateOrd = Math.floor(d.getTime() / 86400000);
          var timeSecs = -1;
          if (item.due_time) {
            var parts = item.due_time.split(":");
            timeSecs =
              parseInt(parts[0], 10) * 3600 +
              parseInt(parts[1], 10) * 60 +
              (parts[2] ? parseInt(parts[2], 10) : 0);
          }
          key.push(0, rev ? -dateOrd : dateOrd, rev ? -timeSecs : timeSecs);
        }
      } else if (dim === "priority") {
        var p = item.priority || 2;
        key.push(rev ? -p : p);
      }
    }
    return key;
  }

  function sortItems(items) {
    var tiers = currentSortTiers;
    var arr = items.slice();
    arr.sort(function (a, b) {
      var ka = sortKey(a, tiers);
      var kb = sortKey(b, tiers);
      for (var i = 0; i < ka.length; i++) {
        if (ka[i] !== kb[i]) return ka[i] < kb[i] ? -1 : 1;
      }
      // Tie-breaker: reminder text (case-insensitive)
      return a.reminder.toLowerCase().localeCompare(b.reminder.toLowerCase());
    });
    return arr;
  }

  fetchSortTiers();

  // ====================================================================
  // Sort configuration sheet
  // ====================================================================

  function syncSortSheetUI() {
    for (var i = 0; i < sortTierSelects.length; i++) {
      sortTierSelects[i].value = currentSortTiers[i].dimension;
    }
    for (var j = 0; j < sortDirBtns.length; j++) {
      sortDirBtns[j].textContent = currentSortTiers[j].reverse
        ? "\u2193"
        : "\u2191";
    }
  }

  function openSortSheet() {
    if (!sortSheet) return;
    syncSortSheetUI();
    sortSheet.classList.remove("hidden");
    trapFocus(sortSheet);
  }

  function closeSortSheet() {
    animateSheetClose(sortSheet);
  }

  // Sends the order just chosen and shows the tasks in it. An order
  // the server refuses is not kept: the last one it confirmed is put
  // back, with a notice. It was dropped without a word before, and
  // came back at the next read.
  function saveSortTiers() {
    var sent = JSON.stringify(currentSortTiers);
    var payload = { tiers: currentSortTiers, updated_at: sortUpdatedAt };
    serverOnly("/sort", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then(function (data) {
        confirmedSortTiers = sent;
        if (data && data.updated_at != null) sortUpdatedAt = data.updated_at;
      })
      .catch(function (e) {
        // No answer: the server may have taken the order. It stays as
        // chosen, and is read when the server is reached again
        // (resumeWithServer).
        if (e.noAnswer) return;
        var theirs = e.status === 409 && e.body ? e.body.current : null;
        if (theirs && theirs.sort_tiers) {
          currentSortTiers = theirs.sort_tiers;
          confirmedSortTiers = JSON.stringify(currentSortTiers);
          if (theirs.updated_at != null) sortUpdatedAt = theirs.updated_at;
          syncSortSheetUI();
          showSortOrder();
        }
        if (e.status === 409) {
          showToast("Sort was changed elsewhere \u2014 refreshed");
          return;
        }
        // The server's own refusal: the last order it confirmed.
        currentSortTiers = JSON.parse(confirmedSortTiers);
        syncSortSheetUI();
        showSortOrder();
        showToast("The sort order was not saved");
      });
    showSortOrder();
  }

  // The sort button's label and the current view, in the current order.
  function showSortOrder() {
    updateSortButtonLabel();
    if (viewMode === "list") {
      renderItems(cachedItems, true);
    } else if (cachedBoardData) {
      renderBoard(cachedBoardData, true);
    }
  }

  if (sortBtn) {
    needsServer(sortBtn);
    sortBtn.addEventListener("click", function () {
      openSortSheet();
    });
  }

  if (sortSheetClose) sortSheetClose.addEventListener("click", closeSortSheet);
  if (sortSheet) {
    var sortBackdrop = sortSheet.querySelector(".sheet-backdrop");
    if (sortBackdrop) sortBackdrop.addEventListener("click", closeSortSheet);
  }

  // The sheet may be open when the server is lost.
  var sortSheetBody = document.getElementById("sort-sheet-body");
  if (sortSheetBody) {
    sortSheetBody.insertBefore(
      createNeedsServerNote(
        "The sort order can't be changed while the server can't be reached.",
      ),
      sortSheetBody.firstChild,
    );
  }

  // Tier dimension change with auto-swap (no duplicates)
  for (var si = 0; si < sortTierSelects.length; si++) {
    needsServer(sortTierSelects[si]);
    sortTierSelects[si].addEventListener(
      "change",
      (function (changedIdx) {
        return function () {
          if (withoutServer()) {
            syncSortSheetUI();
            return;
          }
          var newDim = sortTierSelects[changedIdx].value;
          // Find if another tier already has this dimension
          for (var k = 0; k < currentSortTiers.length; k++) {
            if (k !== changedIdx && currentSortTiers[k].dimension === newDim) {
              // Swap: give the other tier the dimension we're leaving
              currentSortTiers[k].dimension =
                currentSortTiers[changedIdx].dimension;
              break;
            }
          }
          currentSortTiers[changedIdx].dimension = newDim;
          syncSortSheetUI();
          saveSortTiers();
        };
      })(si),
    );
  }

  // Direction toggle buttons
  for (var di = 0; di < sortDirBtns.length; di++) {
    needsServer(sortDirBtns[di]);
    sortDirBtns[di].addEventListener(
      "click",
      (function (tierIdx) {
        return function () {
          currentSortTiers[tierIdx].reverse =
            !currentSortTiers[tierIdx].reverse;
          syncSortSheetUI();
          saveSortTiers();
        };
      })(di),
    );
  }

  // Board layout preset button
  if (boardLayoutBtn) {
    needsServer(boardLayoutBtn);
    boardLayoutBtn.addEventListener("click", function () {
      openPresetPicker();
    });
  }

  // ====================================================================
  // Data fingerprinting (skip re-render when unchanged)
  // ====================================================================

  function fingerprint(data) {
    return JSON.stringify(data);
  }

  // ====================================================================
  // Haptic feedback
  // ====================================================================

  function haptic(duration) {
    if (navigator.vibrate) {
      try {
        navigator.vibrate(duration || 10);
      } catch (e) {
        /* best-effort */
      }
    }
  }

  // ====================================================================
  // Context menu (reusable bottom action sheet)
  // ====================================================================

  var activeContextMenu = null;

  /**
   * Show a context menu bottom sheet.
   * @param {string} title - Title shown at the top
   * @param {Array} actions - Array of action objects:
   *   { icon, label, onTap }                — simple action
   *   { icon, label, submenu: [...] }       — opens sub-menu
   *   { divider: true }                     — separator line
   *   { icon, label, checked: true/false }  — radio/check item
   *   { icon, label, danger: true, onTap }  — destructive action
   *
   * at: where on screen it opens, { x, y }, for a mouse or a key; without
   * it the menu is the sheet that a finger opens.
   */
  function showContextMenu(title, actions, at) {
    closeContextMenu();
    haptic(10);

    var overlay = document.createElement("div");
    overlay.className = "context-menu";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-label", title);

    var backdrop = document.createElement("div");
    backdrop.className = "context-menu-backdrop";
    backdrop.addEventListener("click", function () {
      closeContextMenu();
    });
    overlay.appendChild(backdrop);
    overlay.addEventListener("contextmenu", askBehindMenu);
    overlay.addEventListener("keydown", menuKey);

    var content = document.createElement("div");
    content.className = "context-menu-content";

    var titleEl = document.createElement("div");
    titleEl.className = "context-menu-title";
    titleEl.textContent = title;
    content.appendChild(titleEl);

    renderContextActions(content, actions, at);

    if (at) {
      // Closed by a press beside it or by Escape, as such menus are.
      overlay.classList.add("at-pointer");
      overlay.appendChild(content);
      document.body.appendChild(overlay);
      activeContextMenu = overlay;
      overlay._place = function () {
        placeMenu(content, at);
      };
      overlay._place();
      noteFocus(overlay);
      holdFocus(overlay);
      focusInPlace(focusStops(overlay)[0] || content);
      return;
    }

    var cancelBtn = document.createElement("button");
    cancelBtn.className = "context-menu-cancel";
    cancelBtn.textContent = "Cancel";
    cancelBtn.addEventListener("click", function () {
      closeContextMenu();
    });
    content.appendChild(cancelBtn);

    overlay.appendChild(content);
    document.body.appendChild(overlay);
    activeContextMenu = overlay;

    // Focus trap
    trapFocus(overlay);
  }

  // Puts a menu's corner where it was asked for, or as near to it as
  // the whole of the menu is on screen.
  function placeMenu(content, at) {
    var EDGE = 8;
    var x = Math.min(at.x, window.innerWidth - content.offsetWidth - EDGE);
    var y = Math.min(at.y, window.innerHeight - content.offsetHeight - EDGE);
    content.style.left = Math.max(EDGE, x) + "px";
    content.style.top = Math.max(EDGE, y) + "px";
  }

  // The window made smaller under an open menu.
  window.addEventListener("resize", function () {
    if (activeContextMenu && activeContextMenu._place) {
      activeContextMenu._place();
    }
  });

  // Up, Down, Home and End go through a menu's entries.
  function menuKey(e) {
    var entries = Array.from(focusStops(e.currentTarget));
    var at = entries.indexOf(document.activeElement);
    var last = entries.length - 1;
    var goes = {
      ArrowDown: at === last ? 0 : at + 1,
      ArrowUp: at <= 0 ? last : at - 1,
      Home: 0,
      End: last,
    };
    if (!(e.key in goes) || !entries.length) return;
    e.preventDefault();
    entries[goes[e.key]].focus();
  }

  // The right button pressed beside an open menu: the menu closes, and
  // what is there behind it is asked for its own. On the menu itself it
  // does nothing: the browser's menu came up over it.
  function askBehindMenu(e) {
    if (askedByTouch()) return;
    e.preventDefault();
    var menu = activeContextMenu;
    if (!menu || e.target.closest(".context-menu-content")) return;
    closeContextMenu();
    var behind = document
      .elementsFromPoint(e.clientX, e.clientY)
      .find(function (el) {
        return !menu.contains(el);
      });
    if (!behind) return;
    behind.dispatchEvent(
      new MouseEvent("contextmenu", {
        bubbles: true,
        cancelable: true,
        clientX: e.clientX,
        clientY: e.clientY,
      }),
    );
  }

  function renderContextActions(container, actions, at) {
    actions.forEach(function (action) {
      if (action.divider) {
        var div = document.createElement("div");
        div.className = "context-menu-divider";
        container.appendChild(div);
        return;
      }

      var btn = document.createElement("button");
      btn.className = "context-menu-action";
      if (action.danger) btn.classList.add("danger");

      if (action.icon) {
        var icon = document.createElement("span");
        icon.className = "ctx-icon";
        icon.textContent = action.icon;
        btn.appendChild(icon);
      }

      var label = document.createElement("span");
      label.className = "ctx-label";
      label.textContent = action.label;
      btn.appendChild(label);
      if (action.needsServer) {
        // The reason in words under the label, while it applies.
        var reason = document.createElement("span");
        reason.className = "needs-server-reason";
        reason.textContent = NEEDS_SERVER;
        label.appendChild(reason);
        needsServer(btn);
      }

      if (action.checked !== undefined) {
        var check = document.createElement("span");
        check.className = "ctx-check";
        check.textContent = action.checked ? "\u2713" : "";
        btn.appendChild(check);
      }

      if (action.submenu) {
        var arrow = document.createElement("span");
        arrow.className = "ctx-arrow";
        arrow.textContent = "\u203A";
        btn.appendChild(arrow);
        btn.addEventListener("click", function () {
          haptic(5);
          showContextMenu(action.label, action.submenu, at);
        });
      } else if (action.onTap) {
        btn.addEventListener("click", function () {
          haptic(10);
          closeContextMenu();
          action.onTap();
        });
      }

      container.appendChild(btn);
    });
  }

  function closeContextMenu() {
    if (!activeContextMenu) return;
    var menu = activeContextMenu;
    activeContextMenu = null;
    releaseFocusTrap(menu);
    giveFocusBack(menu);

    var reducedMotion = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches;
    if (reducedMotion) {
      menu.remove();
      return;
    }
    menu.classList.add("closing");
    setTimeout(function () {
      menu.remove();
    }, 150);
  }

  // ====================================================================
  // A press in progress holds the redraw
  // ====================================================================

  // The list, the board and the calendar are drawn again when their
  // data changes, and a redraw replaces every row and card. One that
  // came while a row was pressed left the release with a new element:
  // the tap opened nothing, since a click needs its press and release
  // on the same element, a swipe or a drag lost what it was moving, and
  // the long-press timer of the old row, never canceled, opened the
  // task menu.
  //
  // While a pointer is down in one of the views or in an open task, a
  // redraw that is not forced waits, and is made when the press is
  // over. A press that did not move ends with a click, by mouse and by
  // a tap; the redraw waits for it, so that the click finds the element
  // that was pressed. A long press by touch sends none, and the wait
  // for it is bounded.
  var pressHeld = false;
  var pressByMouse = false;
  var pressMoved = false;
  var pressStartX = 0;
  var pressStartY = 0;
  var pressEndTimer = null;
  var redrawWaiting = false;
  // The draw of the search's results that waits for a press to end:
  // the server's answers, come after the stored ones were shown, do
  // not take a task away from under a finger. null where none waits.
  var searchDrawWaiting = null;
  var PRESS_MOVE_THRESHOLD = 10;
  var PRESS_CLICK_WAIT_MS = 300;

  // Whether a redraw must wait for a press to end. One that must is
  // remembered, and made by endPress.
  function redrawHeld() {
    if (!pressHeld) return false;
    redrawWaiting = true;
    return true;
  }

  function endPress() {
    clearTimeout(pressEndTimer);
    pressEndTimer = null;
    if (!pressHeld) return;
    pressHeld = false;
    if (redrawWaiting) {
      redrawWaiting = false;
      showQueuedChanges();
    }
    if (searchDrawWaiting !== null) {
      var draw = searchDrawWaiting;
      searchDrawWaiting = null;
      draw();
    }
  }

  window.addEventListener(
    "pointerdown",
    function (e) {
      // The primary button, a finger or a pen; the release of another
      // button can go to the browser's own menu.
      if (e.button !== 0) return;
      if (!e.target || !e.target.closest) return;
      if (
        !e.target.closest(
          "#list-view, #board-view, #calendar-view, #search-results, #detail-body",
        )
      )
        return;
      // A field of an open task stays in the page whatever is drawn,
      // and the release of a press that opens the browser's own list or
      // calendar for it can go there.
      var field = isTypedIn(e.target) || e.target.tagName === "SELECT";
      if (field && e.target.closest("#detail-body")) return;
      clearTimeout(pressEndTimer);
      pressEndTimer = null;
      pressHeld = true;
      pressByMouse = e.pointerType === "mouse";
      pressMoved = false;
      pressStartX = e.clientX;
      pressStartY = e.clientY;
    },
    true,
  );

  window.addEventListener(
    "pointermove",
    function (e) {
      if (!pressHeld || pressMoved) return;
      if (
        Math.abs(e.clientX - pressStartX) > PRESS_MOVE_THRESHOLD ||
        Math.abs(e.clientY - pressStartY) > PRESS_MOVE_THRESHOLD
      ) {
        pressMoved = true;
      }
    },
    true,
  );

  window.addEventListener(
    "pointerup",
    function () {
      if (!pressHeld) return;
      // After the handlers of the release itself; and, for a press that
      // did not move, after the click that follows it.
      clearTimeout(pressEndTimer);
      pressEndTimer = setTimeout(
        endPress,
        pressMoved ? 0 : PRESS_CLICK_WAIT_MS,
      );
    },
    true,
  );

  window.addEventListener(
    "click",
    function () {
      if (!pressEndTimer) return;
      // The click the press was waiting for: after its handlers.
      clearTimeout(pressEndTimer);
      pressEndTimer = setTimeout(endPress, 0);
    },
    true,
  );

  // A press the browser takes over (a scroll, its own menu) has no
  // release for the page; nor has one on a page that is put away.
  window.addEventListener("pointercancel", endPress, true);
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) endPress();
  });
  // The browser's menu takes the release of a mouse press that opens
  // it. A finger held down sends the same event, on a phone before the
  // long press here is due, and its press goes on: ending it there
  // would redraw the row a moment before its menu was to open.
  window.addEventListener(
    "contextmenu",
    function () {
      if (pressByMouse) endPress();
    },
    true,
  );

  // ====================================================================
  // Long-press detection
  // ====================================================================

  // The click that ends a long press. Releasing a mouse button sends a
  // click after the pointerup, and the browser gives it to whatever is
  // then under the pointer: the pressed element (Firefox), or the menu
  // the long press has just opened over it (Chrome, WebKit). It is
  // discarded wherever it lands, before any handler sees it. A long
  // press by touch sends no click, so the wait for one ends at the next
  // press, and a click that belongs to something else is not taken.
  var discardedClick = null;

  function discardNextClick() {
    stopDiscardingClick();
    discardedClick = function (e) {
      e.preventDefault();
      e.stopPropagation();
      stopDiscardingClick();
    };
    window.addEventListener("click", discardedClick, true);
    window.addEventListener("pointerdown", stopDiscardingClick, true);
  }

  function stopDiscardingClick() {
    if (!discardedClick) return;
    window.removeEventListener("click", discardedClick, true);
    window.removeEventListener("pointerdown", stopDiscardingClick, true);
    discardedClick = null;
  }

  /**
   * Attach long-press detection to an element.
   * @param {Element} el - Target element
   * @param {Function} onLongPress - Called with the original event when long-press fires
   */
  function attachLongPress(el, onLongPress) {
    var timer = null;
    var startX = 0,
      startY = 0;
    var HOLD_MS = 500;
    var MOVE_THRESHOLD = 10;
    var fired = false;

    function onDown(e) {
      if (e.button && e.button !== 0) return; // Only primary button
      fired = false;
      var point = e.touches ? e.touches[0] : e;
      startX = point.clientX;
      startY = point.clientY;
      el.classList.add("long-press-active");
      timer = setTimeout(function () {
        timer = null;
        el.classList.remove("long-press-active");
        // Drawn again while it was pressed, by a redraw that does not
        // wait: the release went to the element that took its place,
        // and this one never heard of it.
        if (!el.isConnected) return;
        fired = true;
        discardNextClick();
        onLongPress(e);
      }, HOLD_MS);
    }

    function onMove(e) {
      if (!timer) return;
      var point = e.touches ? e.touches[0] : e;
      var dx = Math.abs(point.clientX - startX);
      var dy = Math.abs(point.clientY - startY);
      if (dx > MOVE_THRESHOLD || dy > MOVE_THRESHOLD) {
        cancel();
      }
    }

    function cancel() {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      el.classList.remove("long-press-active");
    }

    function onUp(e) {
      cancel();
      // Keep the release from the handlers above (a swipe, a drag). The
      // click that follows a mouse release is not stopped by this; see
      // discardNextClick.
      if (fired) {
        e.preventDefault();
        e.stopPropagation();
      }
    }

    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointermove", onMove);
    el.addEventListener("pointerup", onUp);
    el.addEventListener("pointercancel", cancel);
    // Cancel on scroll (parent scroll can move without pointermove firing)
    el.addEventListener("touchmove", onMove, { passive: true });
    // Ctrl and a click on a Mac is a press of the primary button that
    // asks for the menu at once. Its release goes to that menu, and the
    // press held on here opened it a second time.
    el.addEventListener("contextmenu", function () {
      if (!askedByTouch()) cancel();
    });
  }

  // ====================================================================
  // The right button
  // ====================================================================

  // Whether the contextmenu event at hand came of a finger held down.
  // Its menu is the long press's, which opens it as a sheet.
  function askedByTouch() {
    return !lastWasKey && lastPointer === "touch";
  }

  // Where a press of the mouse is, for the menu it opens; nothing for a
  // finger or a pen, whose menu is a sheet.
  function mousePlace(e) {
    if (e.pointerType !== "mouse") return undefined;
    return { x: e.clientX, y: e.clientY };
  }

  // Calls openMenu with the place where an element's menu is asked for:
  // by the right button, by Ctrl and a click on a Mac, or by the key
  // for it. In a field the browser's own menu has what is needed there.
  function attachRightClick(el, openMenu) {
    el.addEventListener("contextmenu", function (e) {
      if (askedByTouch() || isTypedIn(e.target)) return;
      e.preventDefault();
      e.stopPropagation();
      openMenu(lastWasKey ? menuPlaceAt(el) : { x: e.clientX, y: e.clientY });
    });
  }

  // ====================================================================
  // Context menu actions for items
  // ====================================================================

  // The columns a task can be moved to: those of its own list, which
  // for a task the search found need not be the chosen one.
  function columnsFor(itemId) {
    var found = foundTasks[itemId];
    if (found && found.listId !== currentListId) return found.columns;
    return (cachedBoardData && cachedBoardData.board_columns) || [];
  }

  function buildItemContextActions(item) {
    var actions = [];

    // Edit (open detail)
    actions.push({
      icon: "\u270F\uFE0F",
      label: "Edit",
      onTap: function () {
        tappedTask = item.id;
        location.hash = "#/item/" + item.id;
      },
    });

    // Toggle complete
    actions.push({
      icon: item.complete ? "\u25CB" : "\u2713",
      label: item.complete ? "Mark Incomplete" : "Mark Complete",
      onTap: function () {
        onToggle(item.id);
      },
    });

    actions.push({ divider: true });

    // Set priority sub-menu
    var priorities = [
      { label: "High", value: 1, icon: "\u{1F534}" },
      { label: "Normal", value: 2, icon: "\u{1F535}" },
      { label: "Low", value: 3, icon: "\u26AA" },
    ];
    actions.push({
      icon: "\u{1F3F7}\uFE0F",
      label: "Priority",
      submenu: priorities.map(function (p) {
        return {
          icon: p.icon,
          label: p.label,
          checked: item.priority === p.value,
          onTap: function () {
            setPriority(item.id, p.value);
          },
        };
      }),
    });

    // Move to column sub-menu (if board data is available)
    var columns = columnsFor(item.id);
    if (columns.length > 0) {
      actions.push({
        icon: "\u{1F4CB}",
        label: "Move to Column",
        submenu: columns.map(function (col) {
          return {
            icon:
              col === columns[0]
                ? "\u{1F4E5}"
                : col === columns[columns.length - 1]
                  ? "\u2705"
                  : "\u25AB",
            label: col,
            checked: item.board_column === col,
            onTap: function () {
              moveToColumn(item.id, col);
            },
          };
        }),
      });
    }

    // Recurrence submenu
    var recPresets = [
      { label: "Every 25 min", type: "minutely", interval: 25 },
      { label: "Every hour", type: "minutely", interval: 60 },
      { label: "Daily", type: "daily", interval: 1 },
      { label: "Weekly", type: "weekly", interval: 1 },
      { label: "Monthly", type: "monthly", interval: 1 },
      { label: "None", type: null, interval: 1 },
    ];
    actions.push({
      icon: "\u{1F504}",
      label: "Recurrence",
      submenu: recPresets.map(function (p) {
        return {
          icon: p.type === null ? "\u274C" : "\u{1F504}",
          label: p.label,
          checked:
            p.type === null
              ? !item.recurrence_type
              : item.recurrence_type === p.type &&
                item.recurrence_interval === p.interval,
          onTap: function () {
            setRecurrence(item.id, p.type, p.interval);
          },
        };
      }),
    });

    actions.push({ divider: true });

    // Delete
    actions.push({
      icon: "\u{1F5D1}\uFE0F",
      label: "Delete",
      danger: true,
      onTap: function () {
        var cardEl = document.querySelector('[data-id="' + item.id + '"]');
        onDelete(item.id, item.reminder, cardEl);
      },
    });

    return actions;
  }

  async function setPriority(itemId, priority) {
    var path = "/items/" + itemId;
    var fields = { priority: priority };
    var ua = getItemUpdatedAt(itemId);
    if (ua !== undefined) fields.updated_at = ua;
    var opts = {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    };
    var outcome = await sendOrQueue(path, opts);
    if (outcome === "sent") await refreshCurrentList();
  }

  async function setRecurrence(itemId, recType, recInterval) {
    var path = "/items/" + itemId;
    var fields = {
      recurrence_type: recType,
      recurrence_interval: recInterval || 1,
    };
    var ua = getItemUpdatedAt(itemId);
    if (ua !== undefined) fields.updated_at = ua;
    var opts = {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    };
    var outcome = await sendOrQueue(path, opts);
    if (outcome === "sent") {
      await refreshCurrentList();
      showToast(recType ? "Recurrence set" : "Recurrence removed");
    }
  }

  async function moveToColumn(itemId, column) {
    var path = "/items/" + itemId + "/move";
    var fields = { column: column };
    var ua = getItemUpdatedAt(itemId);
    if (ua !== undefined) fields.updated_at = ua;
    var tick = tickByMove(itemId, column);
    if (tick) fields.change_id = newItemId();
    var opts = {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    };
    var step = { apart: Boolean(tick) };
    var outcome = await sendOrQueue(path, opts, step);
    if (outcome === "queued" && tick) sayTicked(tick, step);
    if (outcome === "sent") {
      await refreshCurrentList();
      if (tick) sayTicked(tick, step);
      else showToast("Moved to " + column);
      // By key the focus went along with the card, which may be in a
      // column that is out of sight.
      var moved = taskOnScreen(itemId);
      if (lastWasKey && moved && moved === document.activeElement) {
        goToTask(moved);
      }
    }
  }

  function openItemContextMenu(item, at) {
    var title =
      item.reminder.length > 40
        ? item.reminder.substring(0, 40) + "\u2026"
        : item.reminder;
    showContextMenu(title, buildItemContextActions(item), at);
  }

  // ====================================================================
  // Column management (context menu + actions)
  // ====================================================================

  function openColumnContextMenu(colName, colIdx, totalColumns, itemCount, at) {
    var isFirst = colIdx === 0;
    var isLast = colIdx === totalColumns - 1;
    var actions = [];

    // Rename (all columns)
    actions.push({
      icon: "\u270F\uFE0F",
      label: "Rename",
      needsServer: true,
      onTap: function () {
        promptRenameColumn(colName);
      },
    });

    // WIP limit (middle columns only)
    if (!isFirst && !isLast) {
      actions.push({
        icon: "\u{1F522}",
        label: "Set WIP Limit",
        needsServer: true,
        onTap: function () {
          promptWipLimit(colName);
        },
      });
    }

    // Delete (middle columns only, min 3 total)
    if (!isFirst && !isLast && totalColumns > 3) {
      actions.push({ divider: true });
      var firstCol = cachedBoardData
        ? cachedBoardData.board_columns[0]
        : "first column";
      actions.push({
        icon: "\u{1F5D1}\uFE0F",
        label: "Delete",
        needsServer: true,
        danger: true,
        onTap: function () {
          var msg =
            itemCount > 0
              ? itemCount +
                " item" +
                (itemCount > 1 ? "s" : "") +
                ' will be moved to "' +
                firstCol +
                '"'
              : "This column is empty";
          var confirmed = [
            { label: msg },
            { divider: true },
            {
              icon: "\u{1F5D1}\uFE0F",
              label: "Delete Column",
              needsServer: true,
              danger: true,
              onTap: function () {
                deleteColumn(colName);
              },
            },
          ];
          showContextMenu('Delete "' + colName + '"?', confirmed, at);
        },
      });
    }

    var icon = isFirst ? "\u{1F4E5}" : isLast ? "\u2705" : "\u{1F4CB}";
    showContextMenu(icon + " " + colName, actions, at);
  }

  function promptRenameColumn(oldName) {
    var newName = prompt("Rename column:", oldName);
    if (!newName || newName.trim() === "" || newName.trim() === oldName) return;
    newName = newName.trim().substring(0, 50);
    renameColumn(oldName, newName);
  }

  function promptWipLimit(colName) {
    var currentLimit =
      cachedBoardData && cachedBoardData.wip_limits
        ? cachedBoardData.wip_limits[colName] || 0
        : 0;
    var input = prompt(
      'WIP limit for "' + colName + '" (0 = no limit):',
      String(currentLimit),
    );
    if (input === null) return;
    var limit = parseInt(input, 10);
    if (isNaN(limit) || limit < 0 || limit > 99) {
      showToast("WIP limit must be 0\u201399");
      return;
    }
    setWipLimit(colName, limit);
  }

  async function renameColumn(oldName, newName) {
    if (withoutServer()) return;
    var colFields = { action: "rename", old_name: oldName, new_name: newName };
    var colUa = getListUpdatedAt(currentListId);
    if (colUa !== undefined) colFields.updated_at = colUa;
    try {
      await serverOnly("/lists/" + currentListId + "/columns", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(colFields),
      });
      await refreshCurrentList();
      showToast('Renamed to "' + newName + '"');
    } catch (e) {
      if (e.status === 409) {
        showToast("Board was modified \u2014 refreshing");
        await refreshCurrentList();
      } else if (!e.noAnswer) {
        showToast("Rename failed: " + e.message);
      }
    }
  }

  async function setWipLimit(colName, limit) {
    if (withoutServer()) return;
    var wipFields = { action: "set_wip_limit", name: colName, limit: limit };
    var wipUa = getListUpdatedAt(currentListId);
    if (wipUa !== undefined) wipFields.updated_at = wipUa;
    try {
      await serverOnly("/lists/" + currentListId + "/columns", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(wipFields),
      });
      await refreshCurrentList();
      showToast(limit > 0 ? "WIP limit set to " + limit : "WIP limit removed");
    } catch (e) {
      if (e.status === 409) {
        showToast("Board was modified \u2014 refreshing");
        await refreshCurrentList();
      } else if (!e.noAnswer) {
        showToast("Failed: " + e.message);
      }
    }
  }

  async function deleteColumn(colName) {
    if (withoutServer()) return;
    var delColFields = { action: "remove", name: colName };
    var delColUa = getListUpdatedAt(currentListId);
    if (delColUa !== undefined) delColFields.updated_at = delColUa;
    try {
      await serverOnly("/lists/" + currentListId + "/columns", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(delColFields),
      });
      await refreshCurrentList();
      showToast('Column "' + colName + '" deleted');
    } catch (e) {
      if (e.status === 409) {
        showToast("Board was modified \u2014 refreshing");
        await refreshCurrentList();
      } else if (!e.noAnswer) {
        showToast("Delete failed: " + e.message);
      }
    }
  }

  // ====================================================================
  // Layout preset picker
  // ====================================================================

  var cachedPresets = null;

  async function openPresetPicker() {
    if (!cachedPresets) {
      try {
        var data = await api("/presets");
        cachedPresets = data.presets;
      } catch (e) {
        showToast("Failed to load presets");
        return;
      }
    }

    var currentCols = cachedBoardData ? cachedBoardData.board_columns : [];
    var actions = cachedPresets.map(function (preset) {
      var isActive =
        JSON.stringify(currentCols) === JSON.stringify(preset.columns);
      return {
        icon: isActive ? "\u2713" : "\u25AB",
        label: preset.name,
        checked: isActive,
        needsServer: true,
        onTap: function () {
          applyPreset(preset.columns, preset.name);
        },
      };
    });

    showContextMenu("Board Layout", actions);
  }

  async function applyPreset(columns, presetName) {
    if (withoutServer()) return;
    var presetFields = { columns: columns };
    var presetUa = getListUpdatedAt(currentListId);
    if (presetUa !== undefined) presetFields.updated_at = presetUa;
    try {
      var result = await serverOnly(
        "/lists/" + currentListId + "/apply-preset",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(presetFields),
        },
      );
      await refreshCurrentList();
      var msg = 'Applied "' + presetName + '"';
      if (result.remapped > 0) {
        msg +=
          " (" +
          result.remapped +
          " item" +
          (result.remapped > 1 ? "s" : "") +
          " remapped)";
      }
      showToast(msg);
    } catch (e) {
      if (e.status === 409) {
        showToast("Board was modified \u2014 refreshing");
        await refreshCurrentList();
      } else if (!e.noAnswer) {
        showToast("Failed: " + e.message);
      }
    }
  }

  // ====================================================================
  // Pick-up-and-place move mode (board cards)
  // ====================================================================

  var moveMode = null; // { itemId, itemReminder }

  function enterMoveMode(itemId, itemReminder) {
    if (moveMode) exitMoveMode();
    moveMode = {
      itemId: itemId,
      itemReminder: itemReminder,
    };
    haptic(15);
    renderMoveUI();
  }

  function exitMoveMode() {
    moveMode = null;
    // Remove banner
    var banner = document.querySelector(".move-banner");
    if (banner) banner.remove();
    // Remove drop zones and held state
    document.querySelectorAll(".board-drop-zone").forEach(function (z) {
      z.remove();
    });
    document.querySelectorAll(".board-card.held").forEach(function (c) {
      c.classList.remove("held");
    });
    // Remove sort indicators
    document.querySelectorAll(".board-sort-indicator").forEach(function (s) {
      s.remove();
    });
  }

  function renderMoveUI() {
    if (!moveMode || !boardContainer) return;

    // Mark held card
    var heldCard = boardContainer.querySelector(
      '[data-id="' + moveMode.itemId + '"]',
    );
    if (heldCard) heldCard.classList.add("held");

    // Add move banner above board
    var existing = document.querySelector(".move-banner");
    if (existing) existing.remove();
    var banner = document.createElement("div");
    banner.className = "move-banner";
    banner.setAttribute("aria-live", "polite");
    var bannerText = document.createElement("span");
    bannerText.className = "move-banner-text";
    var truncated =
      moveMode.itemReminder.length > 30
        ? moveMode.itemReminder.substring(0, 30) + "\u2026"
        : moveMode.itemReminder;
    bannerText.textContent = "Moving: " + truncated;
    banner.appendChild(bannerText);
    var cancelBtn = document.createElement("button");
    cancelBtn.className = "move-banner-cancel";
    cancelBtn.textContent = "\u2715 Cancel";
    cancelBtn.addEventListener("click", function () {
      exitMoveMode();
    });
    banner.appendChild(cancelBtn);
    boardContainer.parentElement.insertBefore(banner, boardContainer);

    // Add drop zones to each column
    var columns = boardContainer.querySelectorAll(".board-column");
    var boardColumns = cachedBoardData ? cachedBoardData.board_columns : [];
    columns.forEach(function (col, idx) {
      var colName = boardColumns[idx];
      if (!colName) return;
      var isLast = idx === boardColumns.length - 1;
      var itemsDiv = col.querySelector(".board-column-items");
      if (!itemsDiv) return;

      var zone = document.createElement("div");
      zone.className = "board-drop-zone";
      if (isLast) zone.classList.add("completion-zone");
      zone.setAttribute("role", "button");
      zone.setAttribute("aria-label", "Drop in " + colName);
      zone.textContent = isLast ? "Drop to complete \u2713" : "Drop here";

      zone.addEventListener("click", function () {
        haptic(10);
        executeDrop(colName);
      });

      // Insert sort position indicator
      var colItems =
        cachedBoardData && cachedBoardData.columns
          ? cachedBoardData.columns[colName] || []
          : [];
      var sortPos = computeSortPosition(moveMode.itemId, colItems);
      var cards = itemsDiv.querySelectorAll(".board-card");

      if (sortPos >= cards.length) {
        itemsDiv.appendChild(createSortIndicator());
        itemsDiv.appendChild(zone);
      } else {
        itemsDiv.insertBefore(zone, cards[sortPos]);
        itemsDiv.insertBefore(createSortIndicator(), zone);
      }
    });
  }

  function createSortIndicator() {
    var indicator = document.createElement("div");
    indicator.className = "board-sort-indicator";
    return indicator;
  }

  function computeSortPosition(movingItemId, colItems) {
    // Find where the moving item would land in this column's sorted order
    // by comparing sort keys
    var movingItem = null;
    cachedItems.forEach(function (item) {
      if (item.id === movingItemId) movingItem = item;
    });
    if (!movingItem) return colItems.length;

    var tiers = currentSortTiers;
    var movingKey = sortKey(movingItem, tiers);
    var movingReminder = movingItem.reminder.toLowerCase();

    for (var i = 0; i < colItems.length; i++) {
      if (colItems[i].id === movingItemId) continue;
      var otherKey = sortKey(colItems[i], tiers);
      var cmp = 0;
      for (var k = 0; k < movingKey.length; k++) {
        if (movingKey[k] !== otherKey[k]) {
          cmp = movingKey[k] < otherKey[k] ? -1 : 1;
          break;
        }
      }
      if (cmp === 0) {
        cmp = movingReminder.localeCompare(colItems[i].reminder.toLowerCase());
      }
      if (cmp < 0) return i;
    }
    return colItems.length;
  }

  async function executeDrop(targetColumn) {
    if (!moveMode) return;
    var itemId = moveMode.itemId;
    exitMoveMode();

    var dropFields = { column: targetColumn };
    var dropUa = getItemUpdatedAt(itemId);
    if (dropUa !== undefined) dropFields.updated_at = dropUa;
    var tick = tickByMove(itemId, targetColumn);
    if (tick) dropFields.change_id = newItemId();
    var step = { apart: Boolean(tick) };
    // Sent or queued as a move from a task's menu is: without the
    // server the card stays in its new column, marked "Not sent".
    var outcome = await sendOrQueue(
      "/items/" + itemId + "/move",
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(dropFields),
      },
      step,
    );
    // Refused: sendOrQueue has said why, and the board is drawn again.
    if (outcome !== "sent" && outcome !== "queued") return;
    if (outcome === "sent") await refreshCurrentList();
    if (tick) {
      sayTicked(tick, step);
      return;
    }
    var msg = 'Moved to "' + targetColumn + '"';
    if (outcome === "queued") msg += " (offline)";
    showToast(msg);
  }

  // ====================================================================
  // Direct drag-and-drop (tablet/desktop)
  // ====================================================================

  function attachCardDrag(gripEl, card, item) {
    var dragging = false;
    var ghostEl = null;
    var startX = 0,
      startY = 0;
    var scrollInterval = null;

    gripEl.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      startX = e.clientX;
      startY = e.clientY;
      dragging = false;

      function onPointerMove(ev) {
        var dx = Math.abs(ev.clientX - startX);
        var dy = Math.abs(ev.clientY - startY);
        if (!dragging && (dx > 5 || dy > 5)) {
          dragging = true;
          startDirectDrag(card, item, ev);
        }
        if (dragging) {
          updateDragPosition(ev);
        }
      }

      function onPointerUp(ev) {
        document.removeEventListener("pointermove", onPointerMove);
        document.removeEventListener("pointerup", onPointerUp);
        if (dragging) {
          endDirectDrag(ev);
          dragging = false;
        } else {
          // Was a tap, not a drag — enter pick-up-and-place mode
          enterMoveMode(item.id, item.reminder);
        }
      }

      document.addEventListener("pointermove", onPointerMove);
      document.addEventListener("pointerup", onPointerUp);
    });

    function startDirectDrag(cardEl, dragItem, ev) {
      cardEl.classList.add("dragging");
      haptic(10);

      // Create ghost
      ghostEl = cardEl.cloneNode(true);
      ghostEl.classList.remove("dragging");
      ghostEl.style.position = "fixed";
      ghostEl.style.width = cardEl.offsetWidth + "px";
      ghostEl.style.pointerEvents = "none";
      ghostEl.style.zIndex = "500";
      ghostEl.style.opacity = "0.9";
      ghostEl.style.transform = "rotate(2deg) scale(1.05)";
      ghostEl.style.boxShadow = "0 8px 24px rgba(0,0,0,0.2)";
      ghostEl.style.transition = "none";
      document.body.appendChild(ghostEl);
      updateGhostPosition(ev);

      // Show drop zones (reuse move mode rendering partially)
      if (!moveMode) {
        moveMode = {
          itemId: dragItem.id,
          itemReminder: dragItem.reminder,
        };
      }
      // Add drop zones to columns
      var columns = boardContainer.querySelectorAll(".board-column");
      var boardColumns = cachedBoardData ? cachedBoardData.board_columns : [];
      columns.forEach(function (col, idx) {
        var colName = boardColumns[idx];
        if (!colName) return;
        var isLast = idx === boardColumns.length - 1;
        var itemsDiv = col.querySelector(".board-column-items");
        if (!itemsDiv) return;

        var zone = document.createElement("div");
        zone.className = "board-drop-zone";
        zone.dataset.column = colName;
        if (isLast) zone.classList.add("completion-zone");
        zone.setAttribute("role", "button");
        zone.setAttribute("aria-label", "Drop in " + colName);
        zone.textContent = isLast ? "Drop to complete \u2713" : "Drop here";
        itemsDiv.appendChild(zone);
      });

      // Start edge auto-scroll
      scrollInterval = setInterval(function () {
        autoScrollBoard(ev);
      }, 16);
    }

    function updateGhostPosition(ev) {
      if (!ghostEl) return;
      ghostEl.style.left = ev.clientX - 40 + "px";
      ghostEl.style.top = ev.clientY - 20 + "px";
    }

    function updateDragPosition(ev) {
      updateGhostPosition(ev);
      // Highlight drop zone under cursor
      var zones = document.querySelectorAll(".board-drop-zone");
      zones.forEach(function (z) {
        var rect = z.getBoundingClientRect();
        var over =
          ev.clientX >= rect.left &&
          ev.clientX <= rect.right &&
          ev.clientY >= rect.top &&
          ev.clientY <= rect.bottom;
        z.classList.toggle("drag-over", over);
      });
      // Update auto-scroll reference
      if (scrollInterval) {
        autoScrollBoard._lastEv = ev;
      }
    }

    function endDirectDrag(ev) {
      if (scrollInterval) {
        clearInterval(scrollInterval);
        scrollInterval = null;
      }
      // Find drop zone under cursor
      var targetCol = null;
      var zones = document.querySelectorAll(".board-drop-zone");
      zones.forEach(function (z) {
        var rect = z.getBoundingClientRect();
        if (
          ev.clientX >= rect.left &&
          ev.clientX <= rect.right &&
          ev.clientY >= rect.top &&
          ev.clientY <= rect.bottom
        ) {
          targetCol = z.dataset.column;
        }
      });

      // Clean up
      if (ghostEl) {
        ghostEl.remove();
        ghostEl = null;
      }
      card.classList.remove("dragging");

      if (targetCol && moveMode) {
        executeDrop(targetCol);
      } else {
        exitMoveMode();
      }
    }
  }

  function autoScrollBoard(ev) {
    if (!boardContainer) return;
    var refEv = autoScrollBoard._lastEv || ev;
    var rect = boardContainer.getBoundingClientRect();
    var edgeSize = 100;
    var speed = 8;

    if (refEv.clientX < rect.left + edgeSize) {
      boardContainer.scrollLeft -= speed;
    } else if (refEv.clientX > rect.right - edgeSize) {
      boardContainer.scrollLeft += speed;
    }
  }
  autoScrollBoard._lastEv = null;

  // Escape key also cancels move mode (handled in existing Escape handler)

  // ====================================================================
  // Swipe gestures on item cards
  // ====================================================================

  function attachSwipe(el, itemId, itemReminder) {
    var startX = 0,
      startY = 0,
      currentX = 0;
    var pressed = false,
      swiping = false,
      locked = false;
    var threshold = 120; // Require deliberate swipe (was 80)

    // Create swipe action indicators
    var leftAction = document.createElement("div");
    leftAction.className = "swipe-action swipe-action-left";
    leftAction.textContent = "\u2713";
    var rightAction = document.createElement("div");
    rightAction.className = "swipe-action swipe-action-right";
    rightAction.textContent = "\u00D7";
    el.appendChild(leftAction);
    el.appendChild(rightAction);

    el.addEventListener("pointerdown", function (e) {
      // Swiping is a touch and pen gesture. A mouse has the checkbox and
      // the delete button on the row.
      if (e.pointerType === "mouse") return;
      if (e.target.closest(".item-checkbox, .item-actions, button")) return;
      pressed = true;
      startX = e.clientX;
      startY = e.clientY;
      currentX = 0;
      swiping = false;
      locked = false;
      el.style.transition = "none";
    });

    el.addEventListener("pointermove", function (e) {
      // A pointer that hovers moves over the task without being pressed.
      if (!pressed || locked) return;
      var dx = e.clientX - startX;
      var dy = e.clientY - startY;

      // Lock direction after 10px movement
      if (!swiping && Math.abs(dx) > 10) {
        if (Math.abs(dy) > Math.abs(dx)) {
          locked = true;
          return;
        }
        swiping = true;
        el.setPointerCapture(e.pointerId);
      }
      if (!swiping) return;

      e.preventDefault();
      currentX = dx;
      // Dampen the movement
      var dampened = currentX * 0.6;
      el.style.transform = "translateX(" + dampened + "px)";
      leftAction.classList.toggle("visible", dampened > threshold * 0.4);
      rightAction.classList.toggle("visible", dampened < -threshold * 0.4);
    });

    el.addEventListener("pointerup", function () {
      pressed = false;
      if (!swiping) return;
      swiping = false;
      el.style.transition = "transform 0.2s ease-out";
      el.style.transform = "";
      leftAction.classList.remove("visible");
      rightAction.classList.remove("visible");

      if (currentX * 0.6 > threshold) {
        haptic(15);
        onToggle(itemId);
      } else if (currentX * 0.6 < -threshold) {
        haptic(15);
        onDelete(itemId, itemReminder, el);
      }
    });

    el.addEventListener("pointercancel", function () {
      pressed = false;
      swiping = false;
      el.style.transition = "transform 0.2s ease-out";
      el.style.transform = "";
      leftAction.classList.remove("visible");
      rightAction.classList.remove("visible");
    });
  }

  // ====================================================================
  // Pull to refresh
  // ====================================================================

  var ptrIndicator = document.getElementById("ptr-indicator");

  (function initPullToRefresh() {
    var viewHome = document.getElementById("view-home");
    if (!viewHome) return;
    var startY = 0,
      pulling = false,
      refreshing = false;

    viewHome.addEventListener(
      "touchstart",
      function (e) {
        if (refreshing) return;
        // Only trigger when scrolled to top
        var scrollTop =
          document.getElementById("main").scrollTop || window.scrollY;
        if (scrollTop > 5) return;
        // Nor from inside a part of the page that scrolls by itself and
        // is not at its top: there a finger moving down scrolls it back.
        for (var el = e.target; el && el !== viewHome; el = el.parentElement) {
          if (el.scrollTop > 5) return;
        }
        startY = e.touches[0].clientY;
        pulling = true;
      },
      { passive: true },
    );

    viewHome.addEventListener(
      "touchmove",
      function (e) {
        if (!pulling || refreshing) return;
        var dy = e.touches[0].clientY - startY;
        if (dy > 60 && ptrIndicator) {
          ptrIndicator.classList.add("active");
        }
      },
      { passive: true },
    );

    viewHome.addEventListener("touchend", function () {
      if (!pulling) return;
      pulling = false;
      if (ptrIndicator && ptrIndicator.classList.contains("active")) {
        refreshing = true;
        haptic(10);
        refreshCurrentList().then(function () {
          ptrIndicator.classList.remove("active");
          refreshing = false;
          showToast("Refreshed");
        });
      }
    });
  })();

  // ====================================================================
  // Date formatting helpers
  // ====================================================================

  function formatDueDate(item, now) {
    var dateStr = item.due_date;
    var timeStr = item.due_time;
    var timeEndStr = item.due_time_end;
    var timeBlock = item.due_time_block;
    var today = new Date(now);
    today.setHours(0, 0, 0, 0);
    var due = new Date(dateStr + "T00:00:00");
    // Two local midnights can be 23 or 25 hours apart.
    var diff = Math.round((due - today) / 86400000);

    // Build time suffix: block label, range, or specific time
    var timeSuffix = "";
    if (timeBlock) {
      var label = timeBlock.replace(/_/g, " ");
      label = label.charAt(0).toUpperCase() + label.slice(1);
      timeSuffix = " (" + label + ")";
    } else if (timeStr && timeEndStr) {
      timeSuffix =
        " " + timeStr.substring(0, 5) + "-" + timeEndStr.substring(0, 5);
    } else if (timeStr) {
      timeSuffix = " " + timeStr.substring(0, 5);
    }

    if (item.complete) {
      return { text: dateStr.substring(5) + timeSuffix, cls: "" };
    }
    if (dueIsPast(item, now)) {
      var daysLate = diff < 0 ? " (" + Math.abs(diff) + "d)" : "";
      return { text: "Overdue" + daysLate + timeSuffix, cls: "overdue" };
    }
    if (diff === 0) {
      return { text: "Today" + timeSuffix, cls: "today" };
    }
    if (diff === 1) {
      return { text: "Tomorrow" + timeSuffix, cls: "upcoming" };
    }
    if (diff < 7) {
      var days = [
        "Sunday",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
      ];
      return { text: days[due.getDay()] + timeSuffix, cls: "upcoming" };
    }
    return { text: dateStr.substring(5) + timeSuffix, cls: "" };
  }

  function setDueDate(task, label, now) {
    var info = formatDueDate(task.taskItem, now);
    task.classList.toggle("overdue", info.cls === "overdue");
    var cls = "item-due " + info.cls;
    if (label.className !== cls) label.className = cls;
    if (label.textContent !== info.text) label.textContent = info.text;
  }

  function addDueDate(task, meta) {
    if (!task.taskItem.due_date) return;
    var label = document.createElement("span");
    setDueDate(task, label, new Date());
    meta.appendChild(label);
  }

  // A deadline can pass with no change to the list. Leave the rows
  // and cards in place so the focus and any open subtasks stay put.
  function refreshDueDates() {
    if (document.hidden) return;
    var now = new Date();
    document.querySelectorAll(".item-due").forEach(function (label) {
      var task = label.closest(".item, .board-card");
      // The copy of a card under the pointer has no task of its own.
      if (task && task.taskItem) setDueDate(task, label, now);
    });
  }
  document.addEventListener("visibilitychange", refreshDueDates);

  // ====================================================================
  // Render: list view items
  // ====================================================================

  // The rows of the last draw of the list: the list they were of, and
  // for each row what it was drawn from. A redraw builds every row
  // anew, and a row comes in with the entry animation only when it was
  // not there before, or its task has changed since. Given to every
  // row, the animation made the whole list dip to transparent each time
  // a change arrived.
  var drawnRows = { list: null, rows: {} };

  // The tasks of the list in the order they are shown, each with those
  // of its subtasks that have a row: none while they are folded away.
  function tasksInOrder(items) {
    var topLevel = [];
    var childMap = {};
    items.forEach(function (item) {
      if (item.parent_id) {
        if (!childMap[item.parent_id]) childMap[item.parent_id] = [];
        childMap[item.parent_id].push(item);
      } else {
        topLevel.push(item);
      }
    });
    return sortItems(topLevel).map(function (item) {
      var subtasks = childMap[item.id] || [];
      var folded = subtasks.length > 0 && Boolean(collapsedParents[item.id]);
      return {
        item: item,
        hasSubtasks: subtasks.length > 0,
        folded: folded,
        subtasks: folded ? [] : sortItems(subtasks),
      };
    });
  }

  function renderItems(items, force) {
    if (!itemsContainer) return;

    // Tasks added without the server come first, in the order they
    // were added: the server reads their dates and priority when they
    // are sent, so they have no place in the sort yet.
    var waiting = currentListId
      ? QueueRules.queuedAdds(waitingChanges(), currentListId)
      : [];

    // Skip re-render if data hasn't changed (eliminates poll flicker)
    var fp = fingerprint([waiting, items, listNotStored, listPending]);
    if (!force && fp === lastItemsFingerprint) return;
    if (!force && redrawHeld()) return;
    lastItemsFingerprint = fp;

    // Another list's rows are all new to this one.
    var before = drawnRows.list === currentListId ? drawnRows.rows : {};
    var rows = {};
    drawnRows = { list: currentListId, rows: rows };

    function place(el, source) {
      var drawnFrom = fingerprint(source);
      if (before[source.id] !== drawnFrom) el.classList.add("item-enter");
      rows[source.id] = drawnFrom;
      itemsContainer.appendChild(el);
    }

    itemsContainer.innerHTML = "";
    // A list that is not stored here is not a list without tasks. The
    // line stays above tasks added to it since, which are shown.
    if (notStoredMsg) notStoredMsg.classList.toggle("hidden", !listNotStored);
    if ((!items || items.length === 0) && waiting.length === 0) {
      if (emptyMsg) {
        emptyMsg.classList.toggle("hidden", listNotStored || listPending);
      }
      return;
    }
    if (emptyMsg) emptyMsg.classList.add("hidden");

    var tasks = tasksInOrder(items || []);

    // A subtask waiting to be added is drawn under its task, where
    // that is shown; any other waiting task at the top.
    var placed = QueueRules.placedAdds(
      waiting,
      tasks.map(function (task) {
        return task.item.id;
      }),
    );
    placed.atTop.forEach(function (queued) {
      place(createQueuedAddRow(queued), queued);
    });
    if (!items) return;

    tasks.forEach(function (task) {
      var item = task.item;
      place(createItemCard(item, items, task.hasSubtasks, task.folded), item);
      task.subtasks.forEach(function (child) {
        var el = createItemCard(child, items, false, false);
        el.classList.add("subtask");
        place(el, child);
      });
      // Also under a task whose subtasks are folded away: these are
      // not among them yet, and "Not sent" has to be seen.
      placed.under[item.id].forEach(function (queued) {
        var el = createQueuedAddRow(queued);
        el.classList.add("subtask");
        place(el, queued);
      });
    });
    markTabStop(itemsContainer);
  }

  // Marks a task whose change is waiting to be sent to the server.
  // A subtask that is waiting to be added, as a row of its task's list
  // of subtasks in the task sheet or on a board card: it cannot be
  // ticked or opened yet, and can be taken back.
  function createQueuedSubtaskRow(queued, className) {
    var row = document.createElement("div");
    row.className = className + " queued-add";
    var cb = document.createElement("input");
    cb.type = "checkbox";
    cb.disabled = true;
    cb.setAttribute("aria-label", queued.reminder + ", not sent yet");
    row.appendChild(cb);
    var text = document.createElement("span");
    text.textContent = queued.reminder;
    row.appendChild(text);
    row.appendChild(createUnsentLabel());
    var removeButton = createQueuedAddRemoveButton(
      queued,
      "queued-subtask-remove",
    );
    // The list and the board are drawn again when the queue changes;
    // the task sheet is not, so the row goes here.
    removeButton.addEventListener("click", function () {
      row.remove();
    });
    row.appendChild(removeButton);
    row.addEventListener("click", function (e) {
      e.stopPropagation();
    });
    return row;
  }

  function createUnsentLabel() {
    var label = document.createElement("span");
    label.className = "item-unsent";
    label.textContent = "Not sent";
    label.title = "This change is sent when the server can be reached";
    return label;
  }

  // Takes back a task that is waiting to be added.
  function removeQueuedAdd(queued) {
    var step = { before: getOfflineQueue() };
    removeQueuedChange(queued.queued_at);
    step.after = getOfflineQueue();
    pushOfflineUndo(step.before, step.after);
    var name = '"' + queued.reminder + '"';
    showToast(name + " removed", function () {
      showToast(
        takeBackQueuedStep(step) ? name + " restored" : "Nothing to undo",
      );
    });
  }

  function createQueuedAddRemoveButton(queued, className) {
    var button = document.createElement("button");
    button.className = className;
    button.textContent = "\u00D7";
    button.title = "Remove";
    button.setAttribute("aria-label", "Remove " + queued.reminder);
    button.addEventListener("click", function (e) {
      e.stopPropagation();
      removeQueuedAdd(queued);
    });
    return button;
  }

  // The row of a task added without the server: its text as typed and
  // the "Not sent" label. It cannot be ticked, opened or edited until
  // the server has it; it can be removed.
  function createQueuedAddRow(queued) {
    var div = document.createElement("div");
    div.className = "item priority-normal queued-add";

    var cb = document.createElement("input");
    cb.type = "checkbox";
    cb.className = "item-checkbox";
    cb.disabled = true;
    cb.setAttribute("aria-label", queued.reminder + ", not sent yet");
    div.appendChild(cb);

    var content = document.createElement("div");
    content.className = "item-content";
    var reminder = document.createElement("div");
    reminder.className = "item-reminder";
    reminder.textContent = queued.reminder;
    content.appendChild(reminder);
    var meta = document.createElement("div");
    meta.className = "item-meta";
    meta.appendChild(createUnsentLabel());
    content.appendChild(meta);
    div.appendChild(content);

    var actions = document.createElement("div");
    actions.className = "item-actions";
    actions.appendChild(createQueuedAddRemoveButton(queued, "delete"));
    div.appendChild(actions);

    return div;
  }

  function createQueuedAddCard(queued) {
    var card = document.createElement("div");
    card.className = "board-card priority-normal queued-add";

    var text = document.createElement("div");
    text.className = "board-card-text";
    text.textContent = queued.reminder;
    card.appendChild(text);

    var meta = document.createElement("div");
    meta.className = "board-card-meta";
    meta.appendChild(createUnsentLabel());
    card.appendChild(meta);

    card.appendChild(
      createQueuedAddRemoveButton(queued, "board-card-grip queued-add-remove"),
    );
    return card;
  }

  function createItemCard(item, allItems, hasChildren, isCollapsed) {
    var div = document.createElement("div");
    var pClass =
      item.priority === 1
        ? "priority-high"
        : item.priority === 3
          ? "priority-low"
          : "priority-normal";
    div.className = "item " + pClass;
    if (item.complete) div.classList.add("completed");
    div.dataset.id = item.id;
    standsForTask(div, item);
    markIfOpen(div);

    // Checkbox
    var cb = document.createElement("input");
    cb.type = "checkbox";
    cb.className = "item-checkbox";
    cb.checked = item.complete;
    cb.setAttribute("aria-label", "Toggle " + item.reminder);
    cb.addEventListener("click", function (e) {
      e.stopPropagation();
    });
    cb.addEventListener("change", function (e) {
      e.stopPropagation();
      haptic(10);
      cb.classList.add("bounce");
      setTimeout(function () {
        cb.classList.remove("bounce");
      }, 150);
      onToggle(item.id);
    });
    div.appendChild(cb);

    // Content
    var content = document.createElement("div");
    content.className = "item-content";

    var reminder = document.createElement("div");
    reminder.className = "item-reminder";
    reminder.textContent = item.reminder;
    content.appendChild(reminder);

    // Meta row
    var meta = document.createElement("div");
    meta.className = "item-meta";

    if (item.unsent) meta.appendChild(createUnsentLabel());

    addDueDate(div, meta);

    if (item.tags && item.tags.length > 0) {
      item.tags.forEach(function (tag) {
        var span = document.createElement("span");
        span.className = "tag";
        span.textContent = tag;
        meta.appendChild(span);
      });
    }

    if (item.is_recurring) {
      var rec = document.createElement("span");
      rec.className = "item-recurrence";
      rec.textContent = "\u{1F504} " + (item.recurrence_display || "");
      meta.appendChild(rec);
    }

    if (item.missed_recurrences > 0) {
      var missed = document.createElement("span");
      missed.className = "item-missed-badge";
      missed.textContent = item.missed_recurrences + " missed";
      meta.appendChild(missed);
    }

    if (item.estimated_pomodoros > 0) {
      var pom = document.createElement("span");
      pom.className = "item-pomodoro";
      pom.textContent =
        item.pomodoro_count + "/" + item.estimated_pomodoros + " \u{1F345}";
      meta.appendChild(pom);
    } else if (item.pomodoro_count > 0) {
      var pomC = document.createElement("span");
      pomC.className = "item-pomodoro";
      pomC.textContent = item.pomodoro_count + " \u{1F345}";
      meta.appendChild(pomC);
    }

    // Subtask progress badge with collapse toggle
    if (hasChildren && allItems) {
      var childCount = 0,
        childDone = 0;
      allItems.forEach(function (i) {
        if (i.parent_id === item.id) {
          childCount++;
          if (i.complete) childDone++;
        }
      });
      if (childCount > 0) {
        var toggle = document.createElement("button");
        toggle.className = "item-subtask-toggle";
        toggle.textContent = isCollapsed ? "\u25B6" : "\u25BC";
        toggle.setAttribute(
          "aria-label",
          isCollapsed ? "Expand subtasks" : "Collapse subtasks",
        );
        toggle.addEventListener("click", function (e) {
          e.stopPropagation();
          toggleCollapse(item.id);
        });
        meta.appendChild(toggle);

        var badge = document.createElement("span");
        badge.className = "item-subtask-badge";
        badge.textContent = "[" + childDone + "/" + childCount + "]";
        meta.appendChild(badge);
      }
    }

    if (meta.childNodes.length > 0) content.appendChild(meta);
    div.appendChild(content);

    // Delete button
    var actions = document.createElement("div");
    actions.className = "item-actions";
    var delBtn = document.createElement("button");
    delBtn.className = "delete";
    delBtn.textContent = "\u00D7";
    delBtn.title = "Delete";
    delBtn.setAttribute("aria-label", "Delete " + item.reminder);
    delBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      onDelete(item.id, item.reminder, div);
    });
    actions.appendChild(delBtn);
    div.appendChild(actions);

    // Tap card to open detail
    div.addEventListener("click", function () {
      tappedTask = item.id;
      location.hash = "#/item/" + item.id;
    });

    // Long press or the right button for the menu
    attachLongPress(div, function (e) {
      openItemContextMenu(item, mousePlace(e));
    });
    attachRightClick(div, function (at) {
      openItemContextMenu(item, at);
    });

    // Swipe gestures
    attachSwipe(div, item.id, item.reminder);

    return div;
  }

  // ====================================================================
  // Render: kanban board view
  // ====================================================================

  function renderBoard(data, force) {
    if (!boardContainer) return;

    // Skip re-render if data hasn't changed (eliminates poll flicker)
    var fp = fingerprint([data, boardNotStored]);
    if (!force && fp === lastBoardFingerprint) return;
    if (!force && redrawHeld()) return;
    lastBoardFingerprint = fp;

    boardContainer.innerHTML = "";

    // No board to show: the list is not stored here, which is said as
    // that, or it has no columns.
    if (boardNotStoredMsg) {
      boardNotStoredMsg.classList.toggle("hidden", !boardNotStored);
    }
    if (boardEmptyMsg) {
      boardEmptyMsg.classList.toggle(
        "hidden",
        !data || data.board_columns.length > 0,
      );
    }
    if (!data || data.board_columns.length === 0) return;

    var totalColumns = data.board_columns.length;

    data.board_columns.forEach(function (colName, colIdx) {
      var colItems = data.columns[colName] || [];
      var wipLimit = (data.wip_limits || {})[colName] || 0;
      var isFirst = colIdx === 0;
      var isLast = colIdx === totalColumns - 1;

      var col = document.createElement("div");
      col.className = "board-column";

      // Header
      var header = document.createElement("div");
      header.className = "board-column-header";
      var nameSpan = document.createElement("span");
      var colIcon = isFirst ? "\u{1F4E5} " : isLast ? "\u2705 " : "";
      nameSpan.textContent = colIcon + colName;
      header.appendChild(nameSpan);

      var countSpan = document.createElement("span");
      countSpan.className = "board-column-count";
      var countText = String(colItems.length);
      if (wipLimit > 0) {
        countText += "/" + wipLimit;
        if (colItems.length > wipLimit) countSpan.classList.add("over-wip");
      }
      countSpan.textContent = countText;
      header.appendChild(countSpan);

      // Long press or the right button on the header for the column's menu
      function openMenu(at) {
        openColumnContextMenu(
          colName,
          colIdx,
          totalColumns,
          colItems.length,
          at,
        );
      }
      attachLongPress(header, function (e) {
        openMenu(mousePlace(e));
      });
      attachRightClick(header, openMenu);

      // The same menu by a button, for the keyboard and for whoever does
      // not know of the other ways. It is known by its column's place.
      var menuBtn = document.createElement("button");
      menuBtn.type = "button";
      menuBtn.className = "board-column-menu";
      menuBtn.dataset.column = colIdx;
      menuBtn.setAttribute("aria-label", "Menu for the column " + colName);
      menuBtn.textContent = "\u22EF";
      menuBtn.addEventListener("click", function () {
        openMenu(askedByTouch() ? undefined : menuPlaceAt(menuBtn));
      });
      header.appendChild(menuBtn);

      col.appendChild(header);

      // Items
      var itemsDiv = document.createElement("div");
      itemsDiv.className = "board-column-items";
      colItems.forEach(function (item) {
        itemsDiv.appendChild(
          item.provisional ? createQueuedAddCard(item) : createBoardCard(item),
        );
      });
      col.appendChild(itemsDiv);

      // Add button
      var addBtn = document.createElement("button");
      addBtn.className = "board-column-add";
      addBtn.textContent = "+ Add";
      addBtn.addEventListener("click", function () {
        openAddSheet();
      });
      col.appendChild(addBtn);

      boardContainer.appendChild(col);
    });
    markTabStop(boardContainer);

    // Column dots for phone
    var existingDots =
      boardContainer.parentElement.querySelector(".board-dots");
    if (existingDots) existingDots.remove();
    if (data.board_columns.length > 1) {
      var dots = document.createElement("div");
      dots.className = "board-dots";
      data.board_columns.forEach(function (_, idx) {
        var dot = document.createElement("div");
        dot.className = "board-dot" + (idx === 0 ? " active" : "");
        dots.appendChild(dot);
      });
      boardContainer.parentElement.insertBefore(
        dots,
        boardContainer.nextSibling,
      );

      // Update dots on scroll
      boardContainer.addEventListener("scroll", function () {
        var scrollLeft = boardContainer.scrollLeft;
        var colWidth = boardContainer.firstElementChild
          ? boardContainer.firstElementChild.offsetWidth + 12
          : 1;
        var activeIdx = Math.round(scrollLeft / colWidth);
        dots.querySelectorAll(".board-dot").forEach(function (d, i) {
          d.classList.toggle("active", i === activeIdx);
        });
      });
    }
  }

  // The cards whose subtasks are unfolded, by id. A draw folded them
  // away, and with them the subtask that was just ticked.
  var unfoldedCards = {};

  function createBoardCard(item) {
    var card = document.createElement("div");
    var pClass =
      item.priority === 1
        ? "priority-high"
        : item.priority === 3
          ? "priority-low"
          : "priority-normal";
    card.className = "board-card " + pClass;
    if (item.complete) card.classList.add("completed");
    card.dataset.id = item.id;
    standsForTask(card, item);
    markIfOpen(card);

    var text = document.createElement("div");
    text.className = "board-card-text";
    text.textContent = item.reminder;
    card.appendChild(text);

    var meta = document.createElement("div");
    meta.className = "board-card-meta";

    if (item.unsent) meta.appendChild(createUnsentLabel());

    addDueDate(card, meta);

    if (item.tags && item.tags.length > 0) {
      item.tags.forEach(function (tag) {
        var span = document.createElement("span");
        span.className = "tag";
        span.textContent = tag;
        meta.appendChild(span);
      });
    }

    if (item.is_recurring) {
      var boardRec = document.createElement("span");
      boardRec.className = "item-recurrence";
      boardRec.textContent = "\u{1F504} " + (item.recurrence_display || "");
      meta.appendChild(boardRec);
    }

    if (item.missed_recurrences > 0) {
      var boardMissed = document.createElement("span");
      boardMissed.className = "item-missed-badge";
      boardMissed.textContent = item.missed_recurrences + " missed";
      meta.appendChild(boardMissed);
    }

    if (meta.childNodes.length > 0) card.appendChild(meta);

    // Subtask badge and collapsible checklist
    var subtasks = item.subtasks || [];
    if (subtasks.length > 0) {
      var stDone = subtasks.filter(function (s) {
        return s.complete;
      }).length;
      var stBadge = document.createElement("button");
      stBadge.className =
        "board-card-subtask-badge" +
        (stDone === subtasks.length ? " all-done" : "");
      stBadge.textContent =
        "\u2630 " + stDone + "/" + subtasks.length + " subtasks";
      stBadge.addEventListener("click", function (e) {
        e.stopPropagation();
        var container = card.querySelector(".board-card-subtasks");
        if (container) {
          unfoldedCards[item.id] = !container.classList.toggle("hidden");
          markTabStop(boardContainer);
        }
      });
      card.appendChild(stBadge);

      var stContainer = document.createElement("div");
      stContainer.className =
        "board-card-subtasks" + (unfoldedCards[item.id] ? "" : " hidden");
      subtasks.forEach(function (sub) {
        if (sub.provisional) {
          stContainer.appendChild(
            createQueuedSubtaskRow(sub, "board-card-subtask-row"),
          );
          return;
        }
        var row = document.createElement("div");
        row.className =
          "board-card-subtask-row" + (sub.complete ? " completed" : "");
        row.dataset.id = sub.id;
        standsForTask(row, sub);
        markIfOpen(row);
        attachRightClick(row, function (at) {
          if (!moveMode) openItemContextMenu(sub, at);
        });
        var cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = sub.complete;
        cb.setAttribute("aria-label", "Toggle " + sub.reminder);
        cb.addEventListener("click", function (e) {
          e.stopPropagation();
        });
        cb.addEventListener("change", function (e) {
          e.stopPropagation();
          onToggle(sub.id);
        });
        row.appendChild(cb);
        var label = document.createElement("span");
        label.textContent = sub.reminder;
        label.addEventListener("click", function (e) {
          e.stopPropagation();
          location.hash = "#/item/" + sub.id;
        });
        row.appendChild(label);
        stContainer.appendChild(row);
      });
      card.appendChild(stContainer);
    }

    // Grip icon for pick-up-and-place / drag
    var grip = document.createElement("span");
    grip.className = "board-card-grip";
    grip.textContent = "\u2807";
    grip.setAttribute("role", "button");
    grip.setAttribute("aria-label", "Move card");
    grip.addEventListener("click", function (e) {
      e.stopPropagation();
    });
    attachCardDrag(grip, card, item);
    card.appendChild(grip);

    card.addEventListener("click", function () {
      if (moveMode) {
        // Tap held card to cancel
        if (moveMode.itemId === item.id) {
          exitMoveMode();
          return;
        }
      }
      location.hash = "#/item/" + item.id;
    });

    // Long press or the right button for the menu, but not while a card
    // is being moved
    attachLongPress(card, function (e) {
      if (moveMode) return;
      openItemContextMenu(item, mousePlace(e));
    });
    attachRightClick(card, function (at) {
      if (!moveMode) openItemContextMenu(item, at);
    });

    return card;
  }

  // ====================================================================
  // ====================================================================
  // Calendar view
  // ====================================================================

  // The calendar's view in use is kept in the browser, like the page's
  // view, so that a page loaded again opens where it was: opened from
  // the home screen, brought back by the browser, or reloaded by
  // itself for a new version. The date is not kept; the calendar opens
  // on today.
  var CAL_VIEWS = ["month", "week", "day", "timeline"];
  var calSubView = placeKept(CAL_VIEW_KEY);
  if (CAL_VIEWS.indexOf(calSubView) === -1) calSubView = "month";
  // This tab's from here on, as the page's view is.
  keepPlace(CAL_VIEW_KEY, calSubView, true);
  var calDate = new Date();
  // The calendar shows today until the arrows take it to another month,
  // week or day, and again once the arrows or Today bring it back. A
  // page left open overnight then shows the new day; a date that was
  // chosen is kept.
  var calDateChosen = false;

  // Wire up calendar toolbar
  var calToolbar = document.querySelector(".cal-toolbar");
  var calPrev = document.getElementById("cal-prev");
  var calNext = document.getElementById("cal-next");
  var calToday = document.getElementById("cal-today");
  var calTitle = document.getElementById("cal-title");
  var calContainer = document.getElementById("cal-container");
  var calTabs = document.querySelectorAll(".cal-tab");

  if (calPrev)
    calPrev.addEventListener("click", function () {
      navigateCalendar(-1);
    });
  if (calNext)
    calNext.addEventListener("click", function () {
      navigateCalendar(1);
    });
  if (calToday)
    calToday.addEventListener("click", function () {
      calDateChosen = false;
      renderCalendar();
    });
  calTabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      calSubView = tab.dataset.cal;
      keepPlace(CAL_VIEW_KEY, calSubView);
      markCalTab();
      renderCalendar();
    });
  });
  markCalTab();

  // Marks the tab of the view in use, for a screen reader as well.
  function markCalTab() {
    calTabs.forEach(function (tab) {
      var inUse = tab.dataset.cal === calSubView;
      tab.classList.toggle("active", inUse);
      tab.setAttribute("aria-pressed", inUse ? "true" : "false");
    });
  }

  function navigateCalendar(dir) {
    // The Timeline is not about one date; its arrows are hidden.
    if (calSubView === "timeline") return;
    if (calSubView === "month") {
      // The same day of the month before or after, or that month's last
      // day where it is shorter. setMonth alone carries the days a
      // shorter month lacks into the month after it: from January 31
      // the next arrow went to March.
      var day = calDate.getDate();
      calDate.setDate(1);
      calDate.setMonth(calDate.getMonth() + dir);
      var lastDay = new Date(
        calDate.getFullYear(),
        calDate.getMonth() + 1,
        0,
      ).getDate();
      calDate.setDate(Math.min(day, lastDay));
    } else if (calSubView === "week") {
      calDate.setDate(calDate.getDate() + dir * 7);
    } else {
      calDate.setDate(calDate.getDate() + dir);
    }
    calDateChosen = !calShowsToday();
    renderCalendar();
  }

  // Whether today is where the calendar is. On a wide screen the Month
  // and the Week show a calendar month and week, and are there when
  // today is in it. On a narrow screen the Month has a selected day and
  // the Week begins at a day, and they are there, like the Day, when
  // that day is today.
  function calShowsToday() {
    var today = new Date();
    if (!calIsNarrow()) {
      if (calSubView === "month") {
        return (
          calDate.getFullYear() === today.getFullYear() &&
          calDate.getMonth() === today.getMonth()
        );
      }
      if (calSubView === "week") {
        return (
          _startOfWeek(calDate).getTime() === _startOfWeek(today).getTime()
        );
      }
    }
    return _dayKey(calDate) === _dayKey(today);
  }

  // Whether the view on screen is an hour grid, drawn from the server's
  // answer: the Day, and the Week on a wide screen. The others are
  // drawn from the current list's tasks.
  function calShowsHourGrid() {
    return calSubView === "day" || (calSubView === "week" && !calIsNarrow());
  }

  // The calendar is on a day that has passed without having been
  // chosen: the page was loaded, or the calendar last drawn, on an
  // earlier day.
  function calDateIsStale() {
    return !calDateChosen && _dayKey(calDate) !== _dayKey(new Date());
  }

  // Counts the times the calendar has been drawn. An answer from the
  // server that arrives after a later draw is for a calendar that is no
  // longer on screen, and is dropped.
  var calDraws = 0;

  // What had the focus in the calendar as a draw began, until the draw
  // is done, which for an hour grid is when the server has answered. Or
  // "first": the day's first task is to have it.
  var calFocus = null;

  // The one stop of Tab after a draw, and the focus back where it was.
  function focusCalendarAgain() {
    markTabStop(calContainer);
    var focused = calFocus;
    calFocus = null;
    if (focused !== "first") {
      focusTaskAgain(focused);
      return;
    }
    if (document.activeElement !== document.body) return;
    var first = tasksIn(calContainer)[0];
    if (first && lastWasKey) goToTask(first);
    else focusInPlace(first || onScreenIn("")[0]);
  }

  function renderCalendar() {
    if (!calContainer) return;
    calFocus = focusedTask() || calFocus;
    calDraws++;
    if (!calDateChosen) calDate = new Date();
    var dated = calSubView !== "timeline";
    if (calToolbar) calToolbar.classList.toggle("cal-undated", !dated);
    if (calToday) calToday.disabled = !dated || calShowsToday();
    if (calSubView === "month") renderMonthView();
    else if (calSubView === "week") renderWeekView();
    else if (calSubView === "timeline") renderTimelineView();
    else renderDayView();
    calDrawnFrom = calShownFrom();
    if (!calShowsHourGrid()) focusCalendarAgain();
  }

  // What the Month and the Timeline were last drawn from, to tell
  // whether a refresh has anything new for them.
  var calDrawnFrom = "";

  // What the Month and the Timeline show: the view, its date, and the
  // current list's dated tasks, queued changes included.
  function calShownFrom() {
    return fingerprint([calSubView, _dayKey(calDate), _calItems()]);
  }

  // The calendar after a refresh, or a change to the queue: it is drawn
  // again when what it shows has changed, and left alone otherwise. The
  // hour grids and the Timeline's charts are costly to draw, and the
  // Timeline asks the server for its figures each time.
  //
  // The Month and the Timeline are drawn from the current list's tasks.
  // The Week and the Day are drawn from the server's answer for that
  // list, so that answer is what is compared.
  function refreshCalendar() {
    if (!calContainer) return;
    if (redrawHeld()) return;
    if (calShowsHourGrid()) {
      _putBarsBack();
      _refreshHourGrid();
      return;
    }
    if (!calDateChosen) calDate = new Date();
    if (calShownFrom() === calDrawnFrom) return;
    keepingPageScroll(renderCalendar);
  }

  // A task that was deleted is back in the list, by Undo or because the
  // server refused: its bar can be used again. With the same answer from
  // the server the hours are not drawn anew.
  function _putBarsBack() {
    calContainer.querySelectorAll(".cal-bar.item-exit").forEach(function (el) {
      var id = el.dataset.id;
      if (taskById(id) && !deletingHere[id]) el.classList.remove("item-exit");
    });
  }

  // Draws with the page left where it was scrolled to. A calendar that
  // is emptied and filled again is for a moment shorter than the
  // screen, and the page would jump to its top. The page scrolls as a
  // whole, or inside the main area, depending on the layout.
  function keepingPageScroll(draw) {
    var main = document.getElementById("main");
    var inMain = main ? main.scrollTop : 0;
    var inPage = window.scrollY;
    draw();
    if (main && main.scrollTop !== inMain) main.scrollTop = inMain;
    if (window.scrollY !== inPage) window.scrollTo(window.scrollX, inPage);
  }

  function taskById(itemId) {
    return cachedItems.find(function (item) {
      return item.id === itemId;
    });
  }

  function _calItems() {
    return cachedItems.filter(function (i) {
      return i.due_date && !i.parent_id;
    });
  }

  function _itemsByDate(items) {
    var map = {};
    items.forEach(function (item) {
      var d = item.due_date;
      if (!map[d]) map[d] = [];
      map[d].push(item);
    });
    return map;
  }

  function _dayKey(d) {
    var y = d.getFullYear();
    var m = String(d.getMonth() + 1).padStart(2, "0");
    var day = String(d.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + day;
  }

  // A screen as narrow as a phone's. Seven columns of it cannot hold
  // task titles, so the calendar is laid out differently there.
  var calNarrowScreen = window.matchMedia("(max-width: 700px)");

  function calIsNarrow() {
    return calNarrowScreen.matches;
  }

  // The window made wider or narrower across that width, or a phone
  // turned on its side.
  calNarrowScreen.addEventListener("change", function () {
    if (viewMode === "calendar") renderCalendar();
  });

  // The week begins on Monday, as in the desktop application.
  var _WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

  // A date's place in the week: 0 for Monday, 6 for Sunday.
  function _weekdayIndex(d) {
    return (d.getDay() + 6) % 7;
  }

  function renderMonthView() {
    var year = calDate.getFullYear();
    var month = calDate.getMonth();
    var monthNames = [
      "January",
      "February",
      "March",
      "April",
      "May",
      "June",
      "July",
      "August",
      "September",
      "October",
      "November",
      "December",
    ];
    if (calTitle) calTitle.textContent = monthNames[month] + " " + year;

    var byDate = _itemsByDate(_calItems());
    if (calIsNarrow()) _renderCompactMonth(year, month, byDate);
    else _renderWideMonth(year, month, byDate);
  }

  // The month on a wide screen: a cell for each day, holding the titles
  // of its first tasks.
  function _renderWideMonth(year, month, byDate) {
    var leading = _weekdayIndex(new Date(year, month, 1));
    var daysInMonth = new Date(year, month + 1, 0).getDate();
    var todayKey = _dayKey(new Date());

    var html = '<div class="cal-month-grid">';
    _WEEKDAY_NAMES.forEach(function (name) {
      html += '<div class="cal-dow">' + name + "</div>";
    });

    // Empty cells before the first day
    for (var e = 0; e < leading; e++) {
      html += '<div class="cal-day empty"></div>';
    }

    for (var d = 1; d <= daysInMonth; d++) {
      var key = _dayKey(new Date(year, month, d));
      var isToday = key === todayKey;
      var cls = "cal-day" + (isToday ? " today" : "");
      html += '<div class="' + cls + '">';
      html += '<span class="cal-day-num">' + d + "</span>";
      var dayItems = byDate[key] || [];
      for (var j = 0; j < Math.min(dayItems.length, 3); j++) {
        var it = dayItems[j];
        var pCls =
          it.priority === 1
            ? "priority-high"
            : it.priority === 3
              ? "priority-low"
              : "";
        html +=
          '<button type="button" class="cal-item ' +
          pCls +
          (it.complete ? " completed" : "") +
          '" data-id="' +
          it.id +
          '" data-day="' +
          key +
          '">' +
          _escHtml(it.reminder) +
          "</button>";
      }
      if (dayItems.length > 3) {
        html +=
          '<button type="button" class="cal-item-more" data-id="" data-day="' +
          key +
          '">+' +
          (dayItems.length - 3) +
          " more</button>";
      }
      html += "</div>";
    }

    // Empty cells after the last day, to the end of its week
    var trailing = (7 - ((leading + daysInMonth) % 7)) % 7;
    for (var t = 0; t < trailing; t++) {
      html += '<div class="cal-day empty"></div>';
    }
    html += "</div>";
    calContainer.innerHTML = html;

    calContainer.querySelectorAll(".cal-item").forEach(function (el) {
      var item = taskById(el.dataset.id);
      standsForCalTask(
        el,
        item,
        _calLabel(item, item.due_date, _taskTimeLines(item).join(" to ")),
      );
    });
    calContainer.querySelectorAll(".cal-item-more").forEach(function (el) {
      standsForMore(el, el.textContent);
    });
  }

  // A date given as YYYY-MM-DD, in words.
  function _dayInWords(dayKey) {
    return new Date(dayKey + "T00:00:00").toLocaleDateString(undefined, {
      weekday: "long",
      day: "numeric",
      month: "long",
    });
  }

  // What a screen reader says of a task in the calendar: where it stands
  // and how it is drawn are not told otherwise.
  function _calLabel(item, dayKey, when) {
    return (
      item.reminder +
      ", " +
      _dayInWords(dayKey) +
      ", " +
      when +
      (item.complete ? ", done" : "")
    );
  }

  // Makes a button of the calendar stand for a task: pressed it opens
  // it, and it has its menu. The keys know it by its task and by the day
  // it is under (data-id, data-day), as a task of several days has a bar
  // in each.
  function standsForCalTask(el, item, label) {
    el.taskItem = item;
    el.setAttribute("aria-label", label);
    markIfOpen(el);
    el.addEventListener("click", function () {
      location.hash = "#/item/" + item.id;
    });
    attachRightClick(el, function (at) {
      openItemContextMenu(taskOf(el), at);
    });
  }

  // Makes a button stand for the tasks of a day there is no room for:
  // pressed it opens the day. It has no task (an empty data-id), and no
  // menu.
  function standsForMore(el, count) {
    el.setAttribute("aria-label", count + " on " + _dayInWords(el.dataset.day));
    el.addEventListener("click", function () {
      _openCalendarDay(el.dataset.day);
    });
  }

  // The month on a narrow screen: a grid of day numbers, each with a
  // dot for a task due on it, and under the grid the tasks of the day
  // that is selected. The selected day is the calendar's date: the Day
  // view opens on it, and the arrows carry it to the month before or
  // after.
  function _renderCompactMonth(year, month, byDate) {
    calContainer.innerHTML = "";
    var grid = document.createElement("div");
    grid.className = "cal-mini-grid";
    _WEEKDAY_NAMES.forEach(function (name) {
      var head = document.createElement("div");
      head.className = "cal-mini-dow";
      head.textContent = name;
      grid.appendChild(head);
    });

    // Whole weeks: the days of the months before and after that share
    // a week with this one are shown too, dimmed.
    var leading = _weekdayIndex(new Date(year, month, 1));
    var daysInMonth = new Date(year, month + 1, 0).getDate();
    var cells = Math.ceil((leading + daysInMonth) / 7) * 7;
    var todayKey = _dayKey(new Date());
    var selectedKey = _dayKey(calDate);
    for (var i = 0; i < cells; i++) {
      var day = new Date(year, month, 1 - leading + i);
      var key = _dayKey(day);
      grid.appendChild(
        _compactDay(
          day,
          byDate[key] || [],
          {
            other: day.getMonth() !== month,
            today: key === todayKey,
            selected: key === selectedKey,
          },
          selectCalendarDay,
        ),
      );
    }
    calContainer.appendChild(grid);
    calContainer.appendChild(_dayTaskList(calDate, byDate[selectedKey] || []));
  }

  // The most dots a day shows; a day with more says how many more.
  var _MAX_DAY_DOTS = 3;

  // A day as a button: its number, and a dot for each of its first
  // tasks. is says how it stands (other: of another month; today;
  // selected, for a grid that has a selected day), and onTap is given
  // the day when the button is pressed.
  function _compactDay(day, items, is, onTap) {
    var cell = document.createElement("button");
    cell.type = "button";
    cell.className =
      "cal-mini-day" +
      (is.other ? " other" : "") +
      (is.today ? " today" : "") +
      (is.selected ? " selected" : "");
    if (is.selected !== undefined) {
      cell.setAttribute("aria-pressed", is.selected ? "true" : "false");
    }
    cell.setAttribute(
      "aria-label",
      day.toLocaleDateString(undefined, {
        weekday: "long",
        day: "numeric",
        month: "long",
      }) +
        ", " +
        _taskCount(items.length),
    );

    var num = document.createElement("span");
    num.className = "cal-mini-num";
    num.textContent = String(day.getDate());
    cell.appendChild(num);

    var dots = document.createElement("span");
    dots.className = "cal-mini-dots";
    var sorted = _sortDayTasks(items);
    sorted.slice(0, _MAX_DAY_DOTS).forEach(function (item) {
      var dot = document.createElement("span");
      dot.className =
        "cal-mini-dot" +
        (item.complete
          ? " done"
          : item.priority === 1
            ? " high"
            : item.priority === 3
              ? " low"
              : "");
      dots.appendChild(dot);
    });
    if (sorted.length > _MAX_DAY_DOTS) {
      var more = document.createElement("span");
      more.className = "cal-mini-more";
      more.textContent = "+" + (sorted.length - _MAX_DAY_DOTS);
      dots.appendChild(more);
    }
    cell.appendChild(dots);

    cell.addEventListener("click", function () {
      onTap(day);
    });
    return cell;
  }

  // Makes a day the calendar's date. A day of another month takes the
  // month view there.
  function selectCalendarDay(day) {
    calDate = new Date(day.getFullYear(), day.getMonth(), day.getDate());
    calDateChosen = !calShowsToday();
    var hadFocus = calContainer.contains(document.activeElement);
    keepingPageScroll(renderCalendar);
    // The day pressed was drawn again, and the focus fell to the page.
    var selected = calContainer.querySelector(".cal-mini-day.selected");
    if (hadFocus && selected) focusInPlace(selected);
  }

  // Opens a day in the Day view, from a place in another view that
  // stands for that day: the date is given as the server gives it,
  // YYYY-MM-DD.
  function _openCalendarDay(dayKey) {
    var parts = dayKey.split("-");
    calDate = new Date(
      Number(parts[0]),
      Number(parts[1]) - 1,
      Number(parts[2]),
    );
    calSubView = "day";
    keepPlace(CAL_VIEW_KEY, calSubView);
    markCalTab();
    calDateChosen = !calShowsToday();
    renderCalendar();
    calFocus = "first";
  }

  function _taskCount(count) {
    if (count === 0) return "no tasks";
    return count + (count === 1 ? " task" : " tasks");
  }

  // The tasks of one day in the order they are listed: those still to
  // do before those done, a task with a time before one without, then
  // by time, then by priority.
  function _sortDayTasks(items) {
    return items.slice().sort(function (a, b) {
      if (a.complete !== b.complete) return a.complete ? 1 : -1;
      if (Boolean(a.due_time) !== Boolean(b.due_time))
        return a.due_time ? -1 : 1;
      if (a.due_time && a.due_time !== b.due_time) {
        return a.due_time < b.due_time ? -1 : 1;
      }
      return a.priority - b.priority;
    });
  }

  // When in its day a task is due, in one or two short lines: a time,
  // the two ends of a time range, the name of a time block, or all day.
  function _taskTimeLines(item) {
    if (item.due_time && item.due_time_end) {
      return [item.due_time.substring(0, 5), item.due_time_end.substring(0, 5)];
    }
    if (item.due_time) return [item.due_time.substring(0, 5)];
    if (item.due_time_block) {
      var label = item.due_time_block.replace(/_/g, " ");
      return [label.charAt(0).toUpperCase() + label.slice(1)];
    }
    return ["All day"];
  }

  // The part of the narrow Week that is no day, as the day its tasks are
  // under: it sorts before every date.
  var _OVERDUE = "0-overdue";

  // A task as a row of the calendar's lists, under a day. timeLines
  // replaces the time of day where the row stands for something else.
  function _calTaskRow(item, dayKey, timeLines) {
    var row = document.createElement("button");
    row.type = "button";
    row.className =
      "cal-task" +
      (item.priority === 1
        ? " priority-high"
        : item.priority === 3
          ? " priority-low"
          : "") +
      (item.complete ? " completed" : "");
    row.dataset.id = item.id;

    var time = document.createElement("span");
    time.className = "cal-task-time";
    (timeLines || _taskTimeLines(item)).forEach(function (line) {
      var span = document.createElement("span");
      span.textContent = line;
      time.appendChild(span);
    });
    row.appendChild(time);

    var title = document.createElement("span");
    title.className = "cal-task-title";
    title.textContent = item.reminder;
    row.appendChild(title);

    row.dataset.day = dayKey;
    standsForCalTask(
      row,
      item,
      _calLabel(item, item.due_date, _taskTimeLines(item).join(" to ")),
    );
    return row;
  }

  // The tasks of one day under a heading that names it.
  function _dayTaskList(day, items) {
    var section = document.createElement("div");
    section.className = "cal-day-tasks";

    var now = new Date();
    var isToday = _dayKey(day) === _dayKey(now);
    var isTomorrow =
      _dayKey(day) ===
      _dayKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1));
    var heading = document.createElement("div");
    heading.className = "cal-day-heading" + (isToday ? " today" : "");
    var name = document.createElement("span");
    name.className = "cal-day-name";
    name.textContent = day.toLocaleDateString(undefined, {
      weekday: "long",
      day: "numeric",
      month: "long",
    });
    heading.appendChild(name);
    var note = document.createElement("span");
    note.className = "cal-day-note";
    note.textContent =
      (isToday ? "Today \u00B7 " : isTomorrow ? "Tomorrow \u00B7 " : "") +
      _taskCount(items.length);
    heading.appendChild(note);
    section.appendChild(heading);

    _sortDayTasks(items).forEach(function (item) {
      section.appendChild(_calTaskRow(item, _dayKey(day)));
    });
    return section;
  }

  // Hour-grid constants — shared by week and day Canvas 2D views.
  var _HOUR_ROW_HEIGHT = 30;
  var _GRID_HEADER_HEIGHT = 32;
  var _HOUR_LABEL_WIDTH = 50;
  var _CHIP_HEIGHT = 24;
  var _CHIP_SPACING = 2;
  var _ROW_PADDING = 4;
  var _GRID_CANVAS_MIN_WIDTH = 560;

  // The Monday of a date's week.
  function _startOfWeek(dt) {
    var d = new Date(dt);
    d.setDate(d.getDate() - _weekdayIndex(d));
    d.setHours(0, 0, 0, 0);
    return d;
  }

  function _paletteColor(state) {
    var key = (state || "future").replace(/_/g, "-");
    var v = getComputedStyle(document.documentElement)
      .getPropertyValue("--bar-" + key)
      .trim();
    return v || "#60a5fa";
  }

  function _paletteDeviation(state) {
    var key = (state || "future").replace(/_/g, "-");
    var v = getComputedStyle(document.documentElement)
      .getPropertyValue("--bar-" + key + "-deviation")
      .trim();
    return v || _paletteColor(state);
  }

  function _themeColor(name, fallback) {
    var v = getComputedStyle(document.documentElement)
      .getPropertyValue("--" + name)
      .trim();
    return v || fallback;
  }

  // The first day and the number of days of the hour grid on screen.
  function _hourGridRange() {
    if (calSubView === "week") return { start: _startOfWeek(calDate), days: 7 };
    var start = new Date(calDate);
    start.setHours(0, 0, 0, 0);
    return { start: start, days: 1 };
  }

  // The Week. On a wide screen, the hour grid of the calendar week,
  // Monday to Sunday. On a narrow one, seven columns of hours do not
  // fit, and most tasks have no hour: the week is seven days beginning
  // at the calendar's date, today unless another was chosen, with the
  // tasks listed day by day.
  function renderWeekView() {
    var narrow = calIsNarrow();
    var first = narrow
      ? new Date(calDate.getFullYear(), calDate.getMonth(), calDate.getDate())
      : _startOfWeek(calDate);
    var last = new Date(first);
    last.setDate(last.getDate() + 6);
    if (calTitle) {
      calTitle.textContent =
        first.toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
        }) +
        " \u2013 " +
        last.toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
          year: "numeric",
        });
    }
    if (narrow) _renderWeekList(first);
    else _renderHourGrid(first, 7);
  }

  // The week on a narrow screen: a strip of its seven days, each with
  // the dots of its tasks, and under it a section of tasks for each
  // day. A tap on a day of the strip brings its section to the top of
  // the list.
  //
  // The list scrolls inside the room between the strip and the bottom
  // bar. The toolbar and the strip stay where they are: scrolled with
  // the page, they slid under the header, and the arrows and the dates
  // were cut off by it.
  //
  // When today is in the week, the tasks still to do that were due
  // before the week's first day come first, under "Overdue": they are
  // what the days ahead start with.
  function _renderWeekList(first) {
    var firstKey = _dayKey(first);
    // The same week drawn again, after a change to its tasks, stays
    // where its list was scrolled to.
    var shown = calContainer.querySelector(".cal-week-days");
    var scrolled =
      shown && shown.dataset.first === firstKey ? shown.scrollTop : 0;

    calContainer.innerHTML = "";
    var byDate = _itemsByDate(_calItems());
    var todayKey = _dayKey(new Date());

    var days = [];
    for (var i = 0; i < 7; i++) {
      days.push(
        new Date(first.getFullYear(), first.getMonth(), first.getDate() + i),
      );
    }
    var lastKey = _dayKey(days[6]);

    var strip = document.createElement("div");
    strip.className = "cal-mini-grid cal-week-strip";
    var sections = document.createElement("div");
    sections.className = "cal-week-days";
    sections.dataset.first = firstKey;

    if (firstKey <= todayKey && todayKey <= lastKey) {
      var overdue = _calItems().filter(function (item) {
        return !item.complete && item.due_date < firstKey;
      });
      if (overdue.length > 0) sections.appendChild(_overdueTaskList(overdue));
    }

    days.forEach(function (day) {
      var key = _dayKey(day);
      var items = byDate[key] || [];
      var section = _dayTaskList(day, items);
      sections.appendChild(section);

      // A day of the strip moves the list, not the calendar's date.
      var cell = _compactDay(
        day,
        items,
        { other: false, today: key === todayKey },
        function () {
          _showWeekDay(section);
        },
      );
      var name = document.createElement("span");
      name.className = "cal-mini-dow";
      name.textContent = _WEEKDAY_NAMES[_weekdayIndex(day)];
      cell.insertBefore(name, cell.firstChild);
      strip.appendChild(cell);
    });

    calContainer.appendChild(strip);
    calContainer.appendChild(sections);
    _fitWeekList();
    sections.scrollTop = scrolled;
  }

  // The least room worth scrolling a part of the calendar in. A screen
  // with less, a phone on its side, scrolls the whole page as before.
  var _WEEK_LIST_MIN_HEIGHT = 200;

  // The height between the top of an element and the bottom bar.
  function _roomAboveBottomBar(el) {
    var nav = document.getElementById("bottom-nav");
    // In a wide window the bar is at the side: the room ends with the
    // window.
    var bottom =
      nav && !wideWindow.matches
        ? nav.getBoundingClientRect().top
        : window.innerHeight;
    return Math.floor(bottom - el.getBoundingClientRect().top - 8);
  }

  // Gives the week's list the room between the strip and the bottom
  // bar, to scroll in. Space is left after the last day, enough for it
  // to reach the top like any other day of the strip.
  function _fitWeekList() {
    var list = calContainer && calContainer.querySelector(".cal-week-days");
    if (!list) return;
    var room = _roomAboveBottomBar(list);
    list.style.paddingBottom = "";
    if (room < _WEEK_LIST_MIN_HEIGHT) {
      list.classList.remove("scrolls");
      list.style.height = "";
      return;
    }
    list.classList.add("scrolls");
    list.style.height = room + "px";
    var last = list.lastElementChild;
    if (last) {
      list.style.paddingBottom = Math.max(0, room - last.offsetHeight) + "px";
    }
  }

  // Gives the hour grid the room down to the bottom bar: its hours
  // scroll inside it, and the page, with the toolbar, stays in place.
  // The style sheet's own limit stands where there is too little room.
  function _fitHourGrid() {
    var wrap =
      calContainer && calContainer.querySelector(".cal-hour-grid-wrap");
    if (!wrap) return;
    var room = _roomAboveBottomBar(wrap);
    wrap.style.maxHeight = room < _WEEK_LIST_MIN_HEIGHT ? "" : room + "px";
  }

  // Paints the hour grid for the width it has now, with the answer it
  // was painted from. A picture does not follow its frame: beside an
  // open task it kept the width of the whole view, and most of the week
  // had to be scrolled to.
  function _fitHourGridWidth() {
    var wrap =
      calContainer && calContainer.querySelector(".cal-hour-grid-wrap");
    if (!wrap || !hourGridShown.data || !isOnScreen(wrap)) return;
    if (_hourGridRoom(wrap) === hourGridShown.room) return;
    _replaceHourGrid(hourGridShown.data, hourGridShown.days);
  }

  function _fitCalendar() {
    _fitWeekList();
    _fitHourGrid();
    _fitHourGridWidth();
  }

  // The window resized, a phone turned on its side, the browser's own
  // bars shown or hidden.
  window.addEventListener("resize", _fitCalendar);

  // An element above the calendar changed its height: a banner shown
  // or dismissed, the header's or the toolbar's buttons wrapped onto
  // another line. The calendar moved with it, and the room down to the
  // bottom bar is no longer the room it was fitted to.
  var _ABOVE_THE_CALENDAR = [
    "#offline-banner",
    "#install-banner",
    "#header",
    "#calendar-view .cal-toolbar",
  ];
  if (typeof ResizeObserver === "function") {
    var calendarMoved = new ResizeObserver(_fitCalendar);
    _ABOVE_THE_CALENDAR.forEach(function (selector) {
      var el = document.querySelector(selector);
      if (el) calendarMoved.observe(el);
    });
  }

  // Brings a day's section to the top of the week's list; where the
  // whole page scrolls, to the top of the page below the header that
  // stays in place.
  function _showWeekDay(section) {
    var list = section.parentElement;
    if (list.classList.contains("scrolls")) {
      list.scrollTo({
        top: section.offsetTop - list.firstElementChild.offsetTop,
        behavior: "smooth",
      });
      return;
    }
    var header = document.getElementById("header");
    section.style.scrollMarginTop =
      (header ? header.offsetHeight : 0) + 8 + "px";
    section.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // The tasks that were due before the days shown, oldest first, each
  // with the day it was due in place of a time.
  function _overdueTaskList(items) {
    var section = document.createElement("div");
    section.className = "cal-day-tasks";
    var heading = document.createElement("div");
    heading.className = "cal-day-heading overdue";
    var name = document.createElement("span");
    name.className = "cal-day-name";
    name.textContent = "Overdue";
    heading.appendChild(name);
    var note = document.createElement("span");
    note.className = "cal-day-note";
    note.textContent = _taskCount(items.length);
    heading.appendChild(note);
    section.appendChild(heading);

    items
      .slice()
      .sort(function (a, b) {
        if (a.due_date !== b.due_date) return a.due_date < b.due_date ? -1 : 1;
        return a.priority - b.priority;
      })
      .forEach(function (item) {
        var due = new Date(item.due_date + "T00:00:00");
        section.appendChild(
          _calTaskRow(item, _OVERDUE, [
            due.toLocaleDateString(undefined, {
              weekday: "short",
              day: "numeric",
            }),
          ]),
        );
      });
    return section;
  }

  function renderDayView() {
    if (calTitle) {
      calTitle.textContent = calDate.toLocaleDateString(undefined, {
        weekday: "long",
        month: "long",
        day: "numeric",
        year: "numeric",
      });
    }
    var start = new Date(calDate);
    start.setHours(0, 0, 0, 0);
    _renderHourGrid(start, 1);
  }

  // The hour grid on screen: the days it was asked for, and the
  // server's answer it was painted from, as text and as it came. Both
  // are null until the first one arrives, and after a request that
  // failed. days is how many it shows, and room the width it was
  // painted for.
  var hourGridShown = {
    range: "",
    answer: null,
    data: null,
    days: 0,
    room: 0,
  };
  // Counts the refreshes asked for: of two answers on their way, the
  // later request's is the one used.
  var hourGridRefreshes = 0;
  // The draw whose grid is on screen with "Loading", waiting for its
  // first answer; 0 when none is.
  var hourGridLoading = 0;

  // The bars of the list chosen in the header. The Month and the
  // narrow Week are drawn from that list's tasks; the hour grid showed
  // those of every list, and a bar of another list could not be opened:
  // the item sheet knows the chosen list's tasks only.
  function _fetchSegments(startDate, days) {
    return api(
      "/calendar/segments?start=" +
        encodeURIComponent(_dayKey(startDate)) +
        "&days=" +
        days +
        _listQuery("&"),
    );
  }

  // The chosen list, as a part of a request's query: led by "&" after
  // other parts, by "?" as the first. Empty when no list is chosen.
  function _listQuery(lead) {
    return currentListId
      ? lead + "list_id=" + encodeURIComponent(currentListId)
      : "";
  }

  // The days of an hour grid and the list they are of, as one key.
  function _hourGridKey(startDate, days) {
    return _dayKey(startDate) + "/" + days + "/" + (currentListId || "");
  }

  // The width inside the padding of an hour grid's frame.
  function _hourGridRoom(wrap) {
    var style = getComputedStyle(wrap);
    return (
      wrap.clientWidth -
      parseFloat(style.paddingLeft) -
      parseFloat(style.paddingRight)
    );
  }

  // Puts an empty hour grid on screen, in place of whatever the
  // calendar showed.
  //
  // The hour-grid view is two stacked canvases sharing the same
  // width so their day columns line up pixel-for-pixel. The pinned
  // canvas carries the header row, the all-day chip row, and the
  // overdue marker row; it stays visible while the user scrolls.
  // The hours canvas carries the 24-hour grid and its bars; it
  // lives inside a scrolling div so the pinned rows stay anchored.
  function _buildHourGrid(days) {
    calContainer.innerHTML = "";
    hourGridShown.days = days;

    var wrap = document.createElement("div");
    wrap.className = "cal-hour-grid-wrap";

    var pinnedCanvas = document.createElement("canvas");
    pinnedCanvas.className = "cal-hour-grid-pinned";
    wrap.appendChild(pinnedCanvas);

    var scrollDiv = document.createElement("div");
    scrollDiv.className = "cal-hour-grid-scroll";
    var hoursCanvas = document.createElement("canvas");
    hoursCanvas.className = "cal-hour-grid-hours";
    scrollDiv.appendChild(hoursCanvas);
    wrap.appendChild(scrollDiv);

    calContainer.appendChild(wrap);
    _fitHourGrid();

    // One day takes the width there is, however narrow. Seven columns
    // need a least width to hold their titles, and scroll sideways
    // where the view has less.
    var room = _hourGridRoom(wrap);
    hourGridShown.room = room;
    if (!(room > 0)) room = 720;
    return {
      wrap: wrap,
      pinned: pinnedCanvas,
      hours: hoursCanvas,
      scroll: scrollDiv,
      width: days === 1 ? room : Math.max(room, _GRID_CANVAS_MIN_WIDTH),
    };
  }

  // The minute of the day the hours open at: the present time when
  // today is among the days shown; otherwise the first bar that has a
  // time, or 08:00 when none has.
  function _openingMinute(data) {
    var now = new Date();
    var todayKey = _dayKey(now);
    var first = null;
    for (var d = 0; d < data.days.length; d++) {
      if (data.days[d].date === todayKey) {
        return now.getHours() * 60 + now.getMinutes();
      }
      data.days[d].segments.forEach(function (seg) {
        if (seg.is_all_day || seg.is_marker) return;
        if (first === null || seg.start_minute < first)
          first = seg.start_minute;
      });
    }
    return first === null ? 8 * 60 : first;
  }

  // Scrolls the hours so that the opening minute is an hour below the
  // top: opened at midnight, the grid showed the empty night.
  function _openHoursAt(scrollDiv, data) {
    var minute = Math.max(0, _openingMinute(data) - 60);
    scrollDiv.scrollTop = Math.round((minute / 60) * _HOUR_ROW_HEIGHT);
  }

  function _renderHourGrid(startDate, days) {
    var grid = _buildHourGrid(days);
    var loading = document.createElement("div");
    loading.className = "cal-hour-grid-loading";
    loading.textContent = "Loading\u2026";
    grid.wrap.appendChild(loading);

    var draw = calDraws;
    hourGridShown.range = _hourGridKey(startDate, days);
    hourGridShown.answer = null;
    hourGridShown.data = null;
    hourGridLoading = draw;
    _fetchSegments(startDate, days)
      .then(function (data) {
        if (hourGridLoading === draw) hourGridLoading = 0;
        if (draw !== calDraws) return;
        loading.remove();
        _paintPinnedAndHours(grid.pinned, grid.hours, data, days, grid.width);
        _openHoursAt(grid.scroll, data);
        hourGridShown.answer = fingerprint(data);
        hourGridShown.data = data;
        // The view may have changed its width since the frame was made.
        _fitHourGridWidth();
        _outlineOpenTask();
        focusCalendarAgain();
      })
      .catch(function () {
        if (hourGridLoading === draw) hourGridLoading = 0;
        if (draw !== calDraws) return;
        loading.textContent = "Failed to load calendar data";
        focusCalendarAgain();
      });
  }

  // The Week or Day grid after a refresh. The server is asked again,
  // and the grid is replaced only when its answer differs from the one
  // on screen: with the answer in hand, so nothing says "Loading", and
  // scrolled to the hour it was at. A request that fails leaves the
  // grid as it is. A grid that is waiting for its first answer is left
  // to it.
  function _refreshHourGrid() {
    if (hourGridLoading === calDraws) return;
    if (!calDateChosen) calDate = new Date();
    var range = _hourGridRange();
    var key = _hourGridKey(range.start, range.days);
    if (key !== hourGridShown.range) {
      // Another list has been chosen, or the day has changed under a
      // calendar that follows today.
      renderCalendar();
      return;
    }
    var draw = calDraws;
    var refresh = ++hourGridRefreshes;
    _fetchSegments(range.start, range.days)
      .then(function (data) {
        // The calendar has been drawn again, or left, since.
        if (draw !== calDraws || refresh !== hourGridRefreshes) return;
        if (viewMode !== "calendar") return;
        var answer = fingerprint(data);
        if (answer === hourGridShown.answer) return;
        // A press that began while the answer was on its way.
        if (redrawHeld()) return;
        _replaceHourGrid(data, range.days);
        hourGridShown.answer = answer;
        hourGridShown.data = data;
      })
      .catch(function () {
        /* the grid on screen stands */
      });
  }

  // Puts a painted grid in the place of the one on screen, scrolled to
  // the hour and the day that one was at.
  function _replaceHourGrid(data, days) {
    var old = calContainer.querySelector(".cal-hour-grid-scroll");
    var scrolled = old ? old.scrollTop : 0;
    var aside = old ? old.parentElement.scrollLeft : 0;
    calFocus = focusedTask() || calFocus;
    keepingPageScroll(function () {
      var grid = _buildHourGrid(days);
      _paintPinnedAndHours(grid.pinned, grid.hours, data, days, grid.width);
      grid.scroll.scrollTop = scrolled;
      grid.wrap.scrollLeft = aside;
    });
    _outlineOpenTask();
    focusCalendarAgain();
  }

  // Outlines the bars of the open task. The grid is a picture: the
  // outline is laid over it, and scrolls with it. A bar that has no lane
  // of its own is in the block that counts it.
  function _outlineOpenTask() {
    if (!calContainer) return;
    calContainer.querySelectorAll(".cal-open-task").forEach(function (el) {
      el.remove();
    });
    var id = openTaskId();
    if (id === null) return;
    calContainer.querySelectorAll("canvas").forEach(function (canvas) {
      (canvas._hitRects || []).forEach(function (r) {
        if (r.item_id !== id && !(r.item_ids || []).includes(id)) return;
        var outline = document.createElement("div");
        outline.className = "cal-open-task";
        outline.dataset.id = id;
        outline.style.left = canvas.offsetLeft + r.x + "px";
        outline.style.top = canvas.offsetTop + r.y + "px";
        outline.style.width = r.w + "px";
        outline.style.height = r.h + "px";
        canvas.parentElement.appendChild(outline);
      });
    });
  }

  function _paintPinnedAndHours(pinned, hours, data, days, W) {
    // Measure the tallest column so the pinned canvas is just the
    // height it actually needs — empty days collapse the row.
    var maxAllDay = 0;
    var maxMarkers = 0;
    for (var d = 0; d < days; d++) {
      var allDayCount = 0;
      var markerCount = 0;
      data.days[d].segments.forEach(function (seg) {
        if (seg.is_all_day) allDayCount++;
        else if (seg.is_marker) markerCount++;
      });
      if (allDayCount > maxAllDay) maxAllDay = allDayCount;
      if (markerCount > maxMarkers) maxMarkers = markerCount;
    }

    var chipSlot = _CHIP_HEIGHT + _CHIP_SPACING;
    var allDayRowH = maxAllDay > 0 ? maxAllDay * chipSlot + _ROW_PADDING : 0;
    var markerRowH = maxMarkers > 0 ? maxMarkers * chipSlot + _ROW_PADDING : 0;

    var pinnedH = _GRID_HEADER_HEIGHT + allDayRowH + markerRowH;
    var hoursH = 24 * _HOUR_ROW_HEIGHT;

    // The Day has every bar in a lane of its own. Where the screen has
    // not the width for them, the grid is wider than the screen and
    // scrolls sideways. The Week keeps its width, and a day of it
    // says how many bars it has no lane for.
    if (days === 1) {
      W = Math.max(W, _HOUR_LABEL_WIDTH + _widthForLanes(_mostLanes(data)));
    }

    // A canvas has as many pixels as the screen gives its size, and is
    // painted in the page's own units. With one pixel to each unit, a
    // phone's screen, which has two or three, showed the text blurred.
    var ratio = window.devicePixelRatio || 1;
    _sizeCanvas(pinned, W, pinnedH, ratio);
    _sizeCanvas(hours, W, hoursH, ratio);

    var layout = {
      W: W,
      pinnedH: pinnedH,
      hoursH: hoursH,
      ratio: ratio,
      days: days,
      colWidth: (W - _HOUR_LABEL_WIDTH) / days,
      todayKey: _dayKey(new Date()),
      allDayRowH: allDayRowH,
      markerRowH: markerRowH,
    };

    _paintPinnedZone(pinned, data, layout);
    _paintHoursZone(hours, data, layout);

    _layBars(pinned, data, layout, pinnedH);
    _layBars(hours, data, layout, hoursH);
  }

  // Lays a button without a look of its own over every bar of a picture
  // of the hours, for the pointer, the keys and a screen reader: day by
  // day, and in each by the hour. height is the picture's.
  function _layBars(canvas, data, layout, height) {
    var after = canvas.nextSibling;
    canvas._hitRects
      .map(function (r) {
        var d = Math.floor((r.x - _HOUR_LABEL_WIDTH) / layout.colWidth);
        return { at: r, day: data.days[d].date };
      })
      .sort(function (a, b) {
        if (a.day !== b.day) return a.day < b.day ? -1 : 1;
        return a.at.y - b.at.y || a.at.x - b.at.x;
      })
      .forEach(function (bar) {
        var r = bar.at;
        var el = document.createElement("button");
        el.type = "button";
        el.className = "cal-bar";
        el.style.left = canvas.offsetLeft + r.x + "px";
        el.style.top = canvas.offsetTop + r.y + "px";
        el.style.width = r.w + "px";
        el.style.height = _barReach(r, canvas._hitRects, height) + "px";
        el.dataset.id = r.item_id || "";
        el.dataset.day = bar.day;
        if (r.item_id) {
          var item = data.items[r.item_id];
          standsForCalTask(el, item, _calLabel(item, bar.day, _barTime(r.seg)));
        } else {
          standsForMore(el, "+" + r.item_ids.length + " more");
        }
        canvas.parentElement.insertBefore(el, after);
      });
  }

  // When a bar is, in words: its hours or all day, and that it is
  // overdue, which only its color says. The mark of a task overdue since
  // another day says for how long.
  function _barTime(seg) {
    if (seg.is_marker) return seg.marker_label;
    var overdue = seg.state === "overdue_active" ? ", overdue" : "";
    if (seg.is_all_day) return "All day" + overdue;
    function clock(minute) {
      return (
        String(Math.floor(minute / 60)).padStart(2, "0") +
        ":" +
        String(Math.round(minute % 60)).padStart(2, "0")
      );
    }
    return clock(seg.start_minute) + " to " + clock(seg.end_minute) + overdue;
  }

  // How far down a bar can be pressed. That of a short task is a few
  // pixels high, and reaches into the free room under it: to the least
  // size of something to be tapped (WCAG 2.5.8), the next bar below or
  // the end of the picture.
  function _barReach(r, bars, height) {
    var room = Math.min(_LANE_MIN_WIDTH, height - r.y);
    bars.forEach(function (other) {
      var under = other.x < r.x + r.w && other.x + other.w > r.x;
      if (under && other.y > r.y) room = Math.min(room, other.y - r.y);
    });
    return Math.max(r.h, room);
  }

  // Sizes a canvas in the page's units; its own pixels are ratio times
  // as many each way.
  function _sizeCanvas(canvas, width, height, ratio) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    canvas.style.width = width + "px";
    canvas.style.height = height + "px";
  }

  function _paintPinnedZone(canvas, data, layout) {
    var ctx = canvas.getContext("2d");
    ctx.setTransform(layout.ratio, 0, 0, layout.ratio, 0, 0);
    var W = layout.W;
    var H = layout.pinnedH;
    ctx.clearRect(0, 0, W, H);

    var border = _themeColor("border", "#e0e0e0");
    var textPrimary = _themeColor("text", "#333");
    var bgCard = _themeColor("bg-card", "#fff");
    var todayBg = _themeColor("accent-subtle", "rgba(33,150,243,0.08)");

    var colWidth = layout.colWidth;
    var days = layout.days;
    var headerY = 0;
    var allDayY = _GRID_HEADER_HEIGHT;
    var markerY = allDayY + layout.allDayRowH;
    var todayKey = layout.todayKey;

    // Header background + today-column tint across the full pinned
    // height so the tint stays visible above the scrollable grid.
    ctx.fillStyle = bgCard;
    ctx.fillRect(0, 0, W, H);

    for (var t = 0; t < days; t++) {
      if (data.days[t].date === todayKey) {
        ctx.fillStyle = todayBg;
        ctx.fillRect(_HOUR_LABEL_WIDTH + t * colWidth, 0, colWidth, H);
      }
    }

    // --- Header row: day labels ---
    ctx.strokeStyle = border;
    ctx.lineWidth = 1;
    var dayNames = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    for (var i = 0; i < days; i++) {
      var colX = _HOUR_LABEL_WIDTH + i * colWidth;
      var day = new Date(data.days[i].date + "T00:00:00");
      ctx.fillStyle = textPrimary;
      ctx.font = "bold 13px sans-serif";
      ctx.textAlign = "center";
      var label =
        days === 7
          ? dayNames[day.getDay()] + " " + day.getDate()
          : day.toLocaleDateString(undefined, {
              weekday: "long",
              month: "short",
              day: "numeric",
            });
      ctx.fillText(label, colX + colWidth / 2, headerY + 20);
    }
    ctx.textAlign = "left";

    // Header underline.
    ctx.beginPath();
    ctx.moveTo(0, _GRID_HEADER_HEIGHT);
    ctx.lineTo(W, _GRID_HEADER_HEIGHT);
    ctx.stroke();

    // Row separators — only when the row actually exists.
    if (layout.allDayRowH > 0) {
      ctx.beginPath();
      ctx.moveTo(0, allDayY + layout.allDayRowH);
      ctx.lineTo(W, allDayY + layout.allDayRowH);
      ctx.stroke();
    }
    if (layout.markerRowH > 0) {
      ctx.beginPath();
      ctx.moveTo(0, markerY + layout.markerRowH);
      ctx.lineTo(W, markerY + layout.markerRowH);
      ctx.stroke();
    }

    // Vertical grid lines between day columns.
    for (var v = 0; v <= days; v++) {
      var vx = _HOUR_LABEL_WIDTH + v * colWidth;
      ctx.beginPath();
      ctx.moveTo(vx, _GRID_HEADER_HEIGHT);
      ctx.lineTo(vx, H);
      ctx.stroke();
    }

    // --- All-day chips + markers ---
    canvas._hitRects = [];

    var chipSlot = _CHIP_HEIGHT + _CHIP_SPACING;
    for (var d = 0; d < days; d++) {
      var dayData = data.days[d];
      var colX2 = _HOUR_LABEL_WIDTH + d * colWidth;
      var allDaySlot = 0;
      var markerSlot = 0;

      dayData.segments.forEach(function (seg) {
        var item = data.items[seg.item_id];
        if (!item) return;

        if (seg.is_all_day) {
          var y = allDayY + _ROW_PADDING / 2 + allDaySlot * chipSlot;
          _paintAllDayChip(
            ctx,
            canvas._hitRects,
            item,
            seg,
            colX2 + 2,
            y,
            colWidth - 4,
          );
          allDaySlot++;
        } else if (seg.is_marker) {
          var ym = markerY + _ROW_PADDING / 2 + markerSlot * chipSlot;
          _paintMarkerChip(
            ctx,
            canvas._hitRects,
            item,
            seg,
            colX2 + 2,
            ym,
            colWidth - 4,
          );
          markerSlot++;
        }
      });
    }
  }

  function _paintHoursZone(canvas, data, layout) {
    var ctx = canvas.getContext("2d");
    ctx.setTransform(layout.ratio, 0, 0, layout.ratio, 0, 0);
    var W = layout.W;
    var H = layout.hoursH;
    ctx.clearRect(0, 0, W, H);

    var border = _themeColor("border", "#e0e0e0");
    var textSecondary = _themeColor("text-secondary", "#888");
    var bgCard = _themeColor("bg-card", "#fff");
    var todayBg = _themeColor("accent-subtle", "rgba(33,150,243,0.08)");

    var colWidth = layout.colWidth;
    var days = layout.days;
    var todayKey = layout.todayKey;

    ctx.fillStyle = bgCard;
    ctx.fillRect(0, 0, W, H);

    // Today-column tint inside the hours zone.
    for (var t = 0; t < days; t++) {
      if (data.days[t].date === todayKey) {
        ctx.fillStyle = todayBg;
        ctx.fillRect(_HOUR_LABEL_WIDTH + t * colWidth, 0, colWidth, H);
      }
    }

    // Horizontal hour lines + hour labels.
    ctx.fillStyle = textSecondary;
    ctx.font = "10px sans-serif";
    ctx.strokeStyle = border;
    for (var h = 0; h < 24; h++) {
      var y = h * _HOUR_ROW_HEIGHT;
      ctx.fillText(
        String(h).padStart(2, "0") + ":00",
        6,
        y + _HOUR_ROW_HEIGHT / 2 + 3,
      );
      if (h > 0) {
        ctx.beginPath();
        ctx.moveTo(_HOUR_LABEL_WIDTH, y);
        ctx.lineTo(W, y);
        ctx.stroke();
      }
    }

    // Vertical grid lines between day columns.
    for (var v = 0; v <= days; v++) {
      var vx = _HOUR_LABEL_WIDTH + v * colWidth;
      ctx.beginPath();
      ctx.moveTo(vx, 0);
      ctx.lineTo(vx, H);
      ctx.stroke();
    }

    // --- Paint hour-grid bars per day ---
    canvas._hitRects = [];

    for (var d = 0; d < days; d++) {
      var dayData = data.days[d];
      var colX = _HOUR_LABEL_WIDTH + d * colWidth;

      var known = dayData.segments.filter(function (seg) {
        return data.items[seg.item_id];
      });
      var placed = _placeDayBars(known, colX, colWidth);

      placed.bars.forEach(function (bar) {
        var segTopY = (bar.seg.start_minute / 60) * _HOUR_ROW_HEIGHT;
        var segBottomY = (bar.seg.end_minute / 60) * _HOUR_ROW_HEIGHT;
        _paintHourBar(
          ctx,
          canvas._hitRects,
          data.items[bar.seg.item_id],
          bar.seg,
          bar.x,
          segTopY,
          bar.w,
          Math.max(segBottomY - segTopY, 3),
        );
      });

      placed.more.forEach(function (more) {
        var moreTopY = (more.start_minute / 60) * _HOUR_ROW_HEIGHT;
        var moreBottomY = (more.end_minute / 60) * _HOUR_ROW_HEIGHT;
        _paintMoreBlock(
          ctx,
          canvas._hitRects,
          dayData.date,
          more,
          moreTopY,
          Math.max(moreBottomY - moreTopY, 3),
        );
      });
    }
  }

  // The narrowest a bar is drawn: the least size of something to be
  // tapped (WCAG 2.5.8). The gap between two bars side by side, and
  // the space kept clear at each edge of a day's column.
  var _LANE_MIN_WIDTH = 24;
  var _LANE_GAP = 2;
  var _BAR_INSET = 2;

  // How many bars fit side by side in a day's column of this width.
  function _lanesThatFit(colWidth) {
    var room = colWidth - 2 * _BAR_INSET;
    return Math.max(
      1,
      Math.floor((room + _LANE_GAP) / (_LANE_MIN_WIDTH + _LANE_GAP)),
    );
  }

  // The least width of a day's column that holds this many bars side
  // by side.
  function _widthForLanes(lanes) {
    return 2 * _BAR_INSET + lanes * _LANE_MIN_WIDTH + (lanes - 1) * _LANE_GAP;
  }

  // The most bars any group of the days shown has side by side.
  function _mostLanes(data) {
    var most = 1;
    data.days.forEach(function (day) {
      day.segments.forEach(function (seg) {
        if (seg.is_marker || seg.is_all_day) return;
        if (seg.lanes > most) most = seg.lanes;
      });
    });
    return most;
  }

  // Where the timed bars of one day go across its column. The server
  // gives each bar a lane among the bars it shares hours with, and the
  // number of lanes of that group: the bars of a group have equal
  // widths and stand side by side, and a bar alone has the column to
  // itself. Painted one over the other at the full width, as they
  // were, only the last could be seen or opened.
  //
  // A group with more lanes than fit in the column keeps its first
  // lanes; the bars of the rest share the last one. Where two or more
  // of them share time, a block there says how many they are. One of
  // them alone at its time is drawn as itself.
  //
  // Returns the bars, each with its segment, left edge and width, and
  // the blocks, each with its minutes, the number of bars it stands
  // for, its left edge and its width.
  function _placeDayBars(segments, colX, colWidth) {
    var fit = _lanesThatFit(colWidth);
    var room = colWidth - 2 * _BAR_INSET;

    function place(lane, lanes) {
      var w = (room - (lanes - 1) * _LANE_GAP) / lanes;
      return { x: colX + _BAR_INSET + lane * (w + _LANE_GAP), w: w };
    }

    var bars = [];
    var crowded = [];
    segments.forEach(function (seg) {
      if (seg.is_marker || seg.is_all_day) return;
      // A server that sends no lanes: every bar at the full width.
      var laned = typeof seg.lane === "number" && seg.lanes > 0;
      var lanes = laned ? seg.lanes : 1;
      var lane = laned ? seg.lane : 0;
      var at;
      if (lanes <= fit) at = place(lane, lanes);
      else if (lane < fit - 1) at = place(lane, fit);
      else {
        crowded.push(seg);
        return;
      }
      bars.push({ seg: seg, x: at.x, w: at.w });
    });

    crowded.sort(function (a, b) {
      return a.start_minute - b.start_minute || a.end_minute - b.end_minute;
    });
    var runs = [];
    crowded.forEach(function (seg) {
      var run = runs[runs.length - 1];
      if (run && seg.start_minute < run.end_minute) {
        run.end_minute = Math.max(run.end_minute, seg.end_minute);
        run.segments.push(seg);
      } else {
        runs.push({
          start_minute: seg.start_minute,
          end_minute: seg.end_minute,
          segments: [seg],
        });
      }
    });

    var last = place(fit - 1, fit);
    var more = [];
    runs.forEach(function (run) {
      if (run.segments.length === 1) {
        bars.push({ seg: run.segments[0], x: last.x, w: last.w });
      } else {
        more.push({
          start_minute: run.start_minute,
          end_minute: run.end_minute,
          count: run.segments.length,
          item_ids: run.segments.map(function (seg) {
            return seg.item_id;
          }),
          x: last.x,
          w: last.w,
        });
      }
    });
    return { bars: bars, more: more };
  }

  // The block that stands for the bars of a day that have no lane of
  // their own in the Week: how many they are, on the color of the
  // page's lesser text. It opens the day, where a bar has the room.
  function _paintMoreBlock(ctx, hitRects, dayKey, more, y, h) {
    var fill = _themeColor("text-secondary", "#6c6c6c");
    ctx.fillStyle = fill;
    ctx.fillRect(more.x, y, more.w, h);
    if (h >= 14) {
      ctx.font = "11px sans-serif";
      ctx.textAlign = "center";
      _paintLabelOn(ctx, "+" + more.count, more.x + more.w / 2, y + 12, {
        x: more.x,
        y: y,
        w: more.w,
        h: h,
        fill: fill,
      });
      ctx.textAlign = "start";
    }
    hitRects.push({
      x: more.x,
      y: y,
      w: more.w,
      h: h,
      day: dayKey,
      item_ids: more.item_ids,
    });
  }

  // A canvas used to read a color in one form, whatever form the
  // style sheet gives it in.
  var _colorProbe = document.createElement("canvas").getContext("2d");

  // The relative luminance of a color, as WCAG defines it: 0 for
  // black, 1 for white. null for a color that is not opaque or cannot
  // be read.
  function _luminance(color) {
    _colorProbe.fillStyle = "#000000";
    _colorProbe.fillStyle = color;
    var match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(
      _colorProbe.fillStyle,
    );
    if (!match) return null;
    var parts = [1, 2, 3].map(function (n) {
      var c = parseInt(match[n], 16) / 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2];
  }

  // The color of text written on a filled bar or chip: black or
  // white, whichever stands out more from the fill by WCAG's contrast
  // ratio. One of the two always reaches the 4.5:1 asked of text; the
  // worst fill, of middling lightness, gives 4.58:1 to both.
  //
  // The page's own text color does not: it is chosen for the page's
  // background, and the bars are light in the dark theme and saturated
  // in the light one. On the dark theme's bars it measured 1.1:1 to
  // 2.1:1, and on four of the light theme's six, under 4.5:1.
  function _barTextColor(fill) {
    var lum = _luminance(fill);
    if (lum === null) return _themeColor("text", "#333");
    var onWhite = 1.05 / (lum + 0.05);
    var onBlack = (lum + 0.05) / 0.05;
    return onWhite >= onBlack ? "#ffffff" : "#000000";
  }

  // Writes a label on a fill, in the color that fill calls for, and
  // only inside the fill's own rectangle. A bar of two colors has its
  // label written once for each, so that every part of it is on the
  // color it was chosen for.
  function _paintLabelOn(ctx, text, tx, ty, zone) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(zone.x, zone.y, zone.w, zone.h);
    ctx.clip();
    ctx.fillStyle = _barTextColor(zone.fill);
    ctx.fillText(text, tx, ty);
    ctx.restore();
  }

  // Hatches a rectangle with slanted lines of one color: rising to the
  // right for the early zone of a completed bar, falling for the late
  // one, so the two differ by more than their colors.
  function _paintHatch(ctx, x, y, w, h, color, falling) {
    if (w <= 0 || h <= 0) return;
    ctx.save();
    ctx.beginPath();
    ctx.rect(x, y, w, h);
    ctx.clip();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    for (var d = -h; d < w; d += 8) {
      if (falling) {
        ctx.moveTo(x + d, y);
        ctx.lineTo(x + d + h, y + h);
      } else {
        ctx.moveTo(x + d, y + h);
        ctx.lineTo(x + d + h, y);
      }
    }
    ctx.stroke();
    ctx.restore();
  }

  // The height a bar keeps clear of the hatch for its label.
  var _BAR_LABEL_BAND = 16;

  // The narrowest bar that has its reminder written on it: narrower,
  // there is room for three or four letters, which name no task.
  var _BAR_LABEL_MIN_WIDTH = 40;

  function _paintHourBar(ctx, hitRects, item, seg, x, y, w, h) {
    var base = _paletteColor(seg.state);
    var labelColor = _barTextColor(base);
    var labeled = h >= 14 && w >= _BAR_LABEL_MIN_WIDTH;

    ctx.fillStyle = base;
    ctx.fillRect(x, y, w, h);

    // The deviation zone of a completed bar: the stretch between its
    // completion and its planned end, hatched over the bar's color.
    // The server gives the zone in the minutes of the day, as it gives
    // the bar, and the zone lies within the bar. No hatch is drawn
    // behind the label, whose color is chosen for the bar's own.
    var span = seg.end_minute - seg.start_minute;
    if (
      seg.zone_start_minute != null &&
      seg.zone_end_minute != null &&
      span > 0
    ) {
      var perMinute = h / span;
      var zoneTop = y + (seg.zone_start_minute - seg.start_minute) * perMinute;
      var zoneBottom = y + (seg.zone_end_minute - seg.start_minute) * perMinute;
      if (labeled) zoneTop = Math.max(zoneTop, y + _BAR_LABEL_BAND);
      zoneTop = Math.max(zoneTop, y);
      zoneBottom = Math.min(zoneBottom, y + h);
      _paintHatch(
        ctx,
        x,
        zoneTop,
        w,
        zoneBottom - zoneTop,
        _paletteDeviation(seg.state),
        seg.state === "completed_late",
      );
    }

    // Clipped-edge marks for multi-day bars: a thin contrasting
    // stripe at the clipped edge communicates "continues off-screen".
    if (seg.clipped_top) {
      ctx.fillStyle = labelColor;
      ctx.globalAlpha = 0.4;
      ctx.fillRect(x, y, w, 2);
      ctx.globalAlpha = 1;
    }
    if (seg.clipped_bottom) {
      ctx.fillStyle = labelColor;
      ctx.globalAlpha = 0.4;
      ctx.fillRect(x, y + h - 2, w, 2);
      ctx.globalAlpha = 1;
    }

    // Label — only when the bar is tall enough for text to fit.
    if (labeled) {
      ctx.font = "11px sans-serif";
      var text = (item.reminder || "").substring(0, Math.floor(w / 7));
      _paintLabelOn(ctx, text, x + 4, y + 12, {
        x: x,
        y: y,
        w: w,
        h: h,
        fill: base,
      });
    }

    hitRects.push({ x: x, y: y, w: w, h: h, item_id: seg.item_id, seg: seg });
  }

  function _paintAllDayChip(ctx, hitRects, item, seg, x, y, w) {
    var h = _CHIP_HEIGHT;
    var color = _paletteColor(seg.state);

    ctx.fillStyle = color;
    ctx.fillRect(x, y, w, h);

    ctx.font = "11px sans-serif";
    var text = (item.reminder || "").substring(0, Math.floor(w / 7));
    _paintLabelOn(ctx, text, x + 4, y + h - 8, {
      x: x,
      y: y,
      w: w,
      h: h,
      fill: color,
    });

    hitRects.push({ x: x, y: y, w: w, h: h, item_id: seg.item_id, seg: seg });
  }

  function _paintMarkerChip(ctx, hitRects, item, seg, x, y, w) {
    var h = _CHIP_HEIGHT;
    var color = _paletteColor(seg.state);
    ctx.fillStyle = color;
    ctx.fillRect(x, y, w, h);

    ctx.font = "bold 10px sans-serif";
    var text = seg.marker_label || (item.reminder || "").substring(0, 14);
    _paintLabelOn(ctx, text, x + 4, y + h - 7, {
      x: x,
      y: y,
      w: w,
      h: h,
      fill: color,
    });

    hitRects.push({ x: x, y: y, w: w, h: h, item_id: seg.item_id, seg: seg });
  }

  function _escHtml(str) {
    var div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
  }

  // Timeline charts (Canvas 2D)
  // ====================================================================

  function renderTimelineView() {
    calContainer.innerHTML = "";
    calTitle.textContent = "Timeline";
    var items = _calItems();

    var wrap = document.createElement("div");
    wrap.className = "timeline-charts";

    // Gantt chart — tasks with a scheduled bar
    wrap.appendChild(_chartGantt(items));
    // Daily activity — completed items per day (30 days)
    wrap.appendChild(_chartDailyActivity(items));
    // Time block distribution — items per time block
    wrap.appendChild(_chartTimeBlocks(items));
    // Estimate accuracy — estimated vs actual
    wrap.appendChild(_chartAccuracy(items));

    // Completion timing — async, populated from analytics endpoints.
    // The canvas is appended immediately so layout doesn't jump when
    // the data lands; the render call fills in bars and title once
    // the fetch resolves.
    var timingChart = _chartCanvas("Completion Timing", 700, 140);
    timingChart.container
      .querySelector("h3")
      .appendChild(_metricInfoButton(_TIMING_INFO_HTML));
    wrap.appendChild(timingChart.container);
    _loadCompletionTiming(timingChart);

    // Cycle time stat row — mean / median / p90 of completed-task
    // created-to-completed durations. Rendered as a single text row
    // rather than a chart because the underlying data is scalar.
    var cycleRow = document.createElement("div");
    cycleRow.className = "timeline-stat-row";
    var cycleText = document.createElement("span");
    cycleText.textContent = "Cycle time — loading\u2026";
    cycleRow.appendChild(cycleText);
    cycleRow.appendChild(_metricInfoButton(_CYCLE_INFO_HTML));
    wrap.appendChild(cycleRow);
    _loadCycleTime(cycleText);

    _loadReminderOutcomes(wrap);

    calContainer.appendChild(wrap);
  }

  async function _loadCompletionTiming(chart) {
    try {
      var results = await Promise.all([
        api("/analytics/completion_timing" + _listQuery("?")),
        api("/analytics/slip_rate" + _listQuery("?")),
      ]);
      _renderCompletionTiming(chart, results[0], results[1]);
    } catch (e) {
      _renderAnalyticsUnavailable(chart, "Completion Timing");
    }
  }

  function _renderCompletionTiming(chart, timing, slip) {
    var ctx = chart.ctx;
    var W = chart.canvas.width;
    var H = chart.canvas.height;
    ctx.clearRect(0, 0, W, H);

    var rootStyle = getComputedStyle(document.documentElement);
    var labelColor = rootStyle.getPropertyValue("--text").trim() || "#333";
    var mutedColor =
      rootStyle.getPropertyValue("--text-secondary").trim() || "#888";

    if (chart.titleSpan) {
      if (slip && slip.rate != null) {
        chart.titleSpan.textContent =
          "Completion Timing \u2014 slip rate " +
          Math.round(slip.rate * 100) +
          "%";
      } else {
        chart.titleSpan.textContent = "Completion Timing";
      }
    }

    if (!timing || timing.total === 0) {
      ctx.fillStyle = mutedColor;
      ctx.font = "13px sans-serif";
      ctx.fillText("No completed tasks in range", 20, H / 2);
      return;
    }

    var rows = [
      {
        label: "Early",
        count: timing.early_count,
        color: rootStyle.getPropertyValue("--bar-completed-early").trim(),
      },
      {
        label: "On time",
        count: timing.ontime_count,
        color: rootStyle.getPropertyValue("--bar-completed-ontime").trim(),
      },
      {
        label: "Late",
        count: timing.late_count,
        color: rootStyle.getPropertyValue("--bar-completed-late").trim(),
      },
    ];
    var classifiable =
      timing.early_count + timing.ontime_count + timing.late_count;
    var maxCount = Math.max(classifiable, 1);
    var barH = 22;
    var labelW = 80;
    var valueW = 50;
    var chartW = W - labelW - valueW - 20;

    rows.forEach(function (row, idx) {
      var y = 20 + idx * (barH + 8);
      var frac = row.count / maxCount;
      ctx.fillStyle = labelColor;
      ctx.font = "13px sans-serif";
      ctx.fillText(row.label, 10, y + barH - 6);
      ctx.fillStyle = row.color || mutedColor;
      ctx.fillRect(
        labelW,
        y,
        Math.max(frac * chartW, row.count > 0 ? 3 : 0),
        barH,
      );
      ctx.fillStyle = labelColor;
      ctx.fillText(String(row.count), labelW + chartW + 5, y + barH - 6);
    });

    if (timing.unknown_count > 0) {
      ctx.fillStyle = mutedColor;
      ctx.font = "11px sans-serif";
      ctx.fillText(
        "(" + timing.unknown_count + " completed without timestamp)",
        10,
        H - 6,
      );
    }
  }

  async function _loadCycleTime(row) {
    try {
      var data = await api("/analytics/cycle_time" + _listQuery("?"));
      _renderCycleTime(row, data);
    } catch (e) {
      row.textContent = "Cycle time unavailable";
    }
  }

  // What followed the reminders of the last 30 days. The row is added
  // once there is something to say; with few reminders there is not.
  async function _loadReminderOutcomes(wrap) {
    var data;
    try {
      data = await api("/analytics/reminders");
    } catch (e) {
      return;
    }
    if (!data.summary) return;
    var row = document.createElement("div");
    row.className = "timeline-stat-row";
    var text = document.createElement("span");
    text.textContent = data.suggestion
      ? data.summary + " " + data.suggestion + " This is set on the desktop."
      : data.summary;
    row.appendChild(text);
    row.appendChild(_metricInfoButton(_REMINDERS_INFO_HTML));
    wrap.appendChild(row);
  }

  function _renderCycleTime(row, data) {
    if (!data || data.count === 0 || data.mean_minutes == null) {
      row.textContent = "Cycle time \u2014 no data yet";
      return;
    }
    var mean = _formatDurationMinutes(data.mean_minutes);
    var median = _formatDurationMinutes(data.median_minutes);
    var p90 = _formatDurationMinutes(data.p90_minutes);
    row.textContent =
      "Cycle time \u2014 mean " +
      mean +
      ", median " +
      median +
      ", p90 " +
      p90 +
      " (over " +
      data.count +
      " tasks)";
  }

  function _formatDurationMinutes(m) {
    if (m == null) return "\u2014";
    if (m < 60) return Math.round(m) + "m";
    if (m < 1440) return (m / 60).toFixed(1) + "h";
    return (m / 1440).toFixed(1) + "d";
  }

  function _renderAnalyticsUnavailable(chart, title) {
    var ctx = chart.ctx;
    var W = chart.canvas.width;
    var H = chart.canvas.height;
    ctx.clearRect(0, 0, W, H);
    var mutedColor =
      getComputedStyle(document.documentElement)
        .getPropertyValue("--text-secondary")
        .trim() || "#888";
    ctx.fillStyle = mutedColor;
    ctx.font = "13px sans-serif";
    ctx.fillText(title + " unavailable", 20, H / 2);
  }

  function _chartCanvas(title, width, height) {
    var div = document.createElement("div");
    div.className = "timeline-chart-box";
    var h3 = document.createElement("h3");
    var titleSpan = document.createElement("span");
    titleSpan.className = "title-text";
    titleSpan.textContent = title;
    h3.appendChild(titleSpan);
    div.appendChild(h3);
    var canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    canvas.style.width = "100%";
    canvas.style.height = "auto";
    div.appendChild(canvas);
    return {
      container: div,
      canvas: canvas,
      ctx: canvas.getContext("2d"),
      titleSpan: titleSpan,
    };
  }

  // Info-icon popover used by the analytics blocks. Click toggles a
  // floating panel anchored under the icon; click outside dismisses.
  // Mirrors the focus-score popover pattern in the desktop UI.
  var _METRIC_INFO_OPEN = null;
  function _metricInfoButton(htmlText) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "metric-info-btn";
    btn.textContent = "ⓘ";
    btn.setAttribute("aria-label", "What's this?");
    btn.title = "What's this? Click for the full explanation.";
    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (_METRIC_INFO_OPEN && _METRIC_INFO_OPEN.btn === btn) {
        _closeMetricInfoPopover();
        return;
      }
      _closeMetricInfoPopover();
      var pop = document.createElement("div");
      pop.className = "metric-info-popover";
      pop.innerHTML = htmlText;
      document.body.appendChild(pop);
      var rect = btn.getBoundingClientRect();
      var top = rect.bottom + window.scrollY + 6;
      var maxLeft =
        window.scrollX +
        document.documentElement.clientWidth -
        pop.offsetWidth -
        8;
      var left = Math.min(rect.left + window.scrollX, maxLeft);
      pop.style.top = top + "px";
      pop.style.left = Math.max(8, left) + "px";
      _METRIC_INFO_OPEN = { btn: btn, pop: pop };
    });
    return btn;
  }

  function _closeMetricInfoPopover() {
    if (_METRIC_INFO_OPEN) {
      _METRIC_INFO_OPEN.pop.remove();
      _METRIC_INFO_OPEN = null;
    }
  }

  document.addEventListener("click", function (ev) {
    if (!_METRIC_INFO_OPEN) return;
    if (_METRIC_INFO_OPEN.pop.contains(ev.target)) return;
    if (_METRIC_INFO_OPEN.btn.contains(ev.target)) return;
    _closeMetricInfoPopover();
  });

  var _TIMING_INFO_HTML =
    "<b>Completion Timing</b><br/>" +
    "Where completed tasks landed relative to their deadline.<br/><br/>" +
    "<b>Early</b> &nbsp;completed before the deadline<br/>" +
    "<b>On time</b> &nbsp;completed exactly at the deadline<br/>" +
    "<b>Late</b> &nbsp;completed after the deadline<br/><br/>" +
    "The deadline is the task's <code>due_date</code>+<code>due_time</code> " +
    "when set, or end-of-day (next-day midnight) for all-day items.<br/><br/>" +
    "<b>Slip rate</b> = late ÷ (early + on time + late). Tasks completed " +
    "without a recorded timestamp are excluded from both the count and the rate.";

  var _REMINDERS_INFO_HTML =
    "<b>Reminders</b><br/>" +
    "What followed each reminder shown ahead of a task's due time on the " +
    "computer, in all lists.<br/><br/>" +
    "<b>Done later</b> &nbsp;after the due time; for a repeating task, " +
    "before its next one<br/>" +
    "<b>Typically</b> &nbsp;median time from the reminder to done, given " +
    "when most times are close to it<br/><br/>" +
    "Meetings, time blocks and tasks repeating within the day are left out.";

  var _CYCLE_INFO_HTML =
    "<b>Cycle Time</b><br/>" +
    "How long tasks stay open — from creation " +
    "(<code>created_at</code>) to completion (<code>completed_at</code>).<br/><br/>" +
    "<b>Mean</b> &nbsp;arithmetic average across the sample<br/>" +
    "<b>Median</b> &nbsp;middle value (50th percentile); robust to outliers<br/>" +
    "<b>p90</b> &nbsp;90th percentile; 90% of tasks finished at or below " +
    "this duration<br/><br/>" +
    "Only completed tasks with both timestamps are included. Negative " +
    "durations from clock drift or manual edits are excluded.";

  function _chartGantt(items) {
    // Only items that have a temporal window computed server-side
    // (via the core calendar layout rules) are plottable. Items with
    // no due date ship all four bar fields as null and are filtered
    // here.
    var dueItems = items.filter(function (i) {
      return i.bar_origin_ms != null && i.bar_end_ms != null;
    });
    dueItems.sort(function (a, b) {
      return a.bar_origin_ms - b.bar_origin_ms;
    });
    dueItems = dueItems.slice(0, 20);

    var barH = 22;
    var labelW = 140;
    var W = 700;
    var H = Math.max(100, dueItems.length * (barH + 4) + 40);
    var ch = _chartCanvas("Tasks / Gantt", W, H);
    var ctx = ch.ctx;

    var rootStyle = getComputedStyle(document.documentElement);
    var textColor =
      rootStyle.getPropertyValue("--text-secondary").trim() || "#888";

    if (dueItems.length === 0) {
      ctx.fillStyle = textColor;
      ctx.font = "13px sans-serif";
      ctx.fillText("No items with a scheduled bar", 20, 30);
      return ch.container;
    }

    // Look up the base and deviation colors for a lifecycle state.
    // The CSS variable names use dashes (--bar-in-work-window) while
    // the enum values use underscores (in_work_window).
    function palette(state) {
      var key = (state || "future").replace(/_/g, "-");
      var base = rootStyle.getPropertyValue("--bar-" + key).trim();
      var dev = rootStyle
        .getPropertyValue("--bar-" + key + "-deviation")
        .trim();
      return {
        base: base || "#60a5fa",
        deviation: dev || base || "#60a5fa",
      };
    }

    // Chart extent needs to include post-deadline completion time
    // for late completions, otherwise the overflow zone gets clipped
    // off the right edge.
    var minMs = Infinity;
    var maxMs = -Infinity;
    dueItems.forEach(function (item) {
      if (item.bar_origin_ms < minMs) minMs = item.bar_origin_ms;
      var endExtent = item.bar_end_ms;
      if (item.bar_state === "completed_late" && item.completed_at != null) {
        endExtent = Math.max(endExtent, item.completed_at);
      }
      if (endExtent > maxMs) maxMs = endExtent;
    });
    var rangeMs = Math.max(maxMs - minMs, 86_400_000);
    var chartW = W - labelW - 20;

    function xPos(ms) {
      return labelW + ((ms - minMs) / rangeMs) * chartW;
    }

    var labelColor = rootStyle.getPropertyValue("--text").trim() || "#333";

    dueItems.forEach(function (item, idx) {
      var y = idx * (barH + 4) + 10;
      var colors = palette(item.bar_state);
      var origin = item.bar_origin_ms;
      var end = item.bar_end_ms;
      var x1 = xPos(origin);
      var xEnd = xPos(end);

      if (item.bar_state === "completed_early" && item.completed_at != null) {
        // The planned span, with the stretch from the completion to
        // the deadline hatched: the time planned and not used.
        var xMidE = Math.max(xPos(item.completed_at), x1);
        ctx.fillStyle = colors.base;
        ctx.fillRect(x1, y, Math.max(xEnd - x1, 3), barH);
        _paintHatch(ctx, xMidE, y, xEnd - xMidE, barH, colors.deviation, false);
      } else if (
        item.bar_state === "completed_late" &&
        item.completed_at != null
      ) {
        // The bar runs on past the deadline to the completion, and
        // that stretch is hatched: the task ran long.
        var xOverflow = Math.max(xPos(item.completed_at), xEnd + 2);
        ctx.fillStyle = colors.base;
        ctx.fillRect(x1, y, xOverflow - x1, barH);
        _paintHatch(
          ctx,
          xEnd,
          y,
          xOverflow - xEnd,
          barH,
          colors.deviation,
          true,
        );
      } else {
        ctx.fillStyle = colors.base;
        ctx.fillRect(x1, y, Math.max(xEnd - x1, 3), barH);
      }

      ctx.fillStyle = labelColor;
      ctx.font = "11px sans-serif";
      var label = (item.reminder || "").substring(0, 18);
      ctx.fillText(label, 4, y + barH - 6);
    });
    return ch.container;
  }

  function _chartDailyActivity(items) {
    var W = 700;
    var H = 200;
    var ch = _chartCanvas("Daily Activity (30 days)", W, H);
    var ctx = ch.ctx;

    var now = new Date();
    var days = 30;
    var buckets = {};
    for (var d = 0; d < days; d++) {
      var dt = new Date(now);
      dt.setDate(dt.getDate() - (days - 1 - d));
      buckets[_dayKey(dt)] = { high: 0, normal: 0, low: 0 };
    }

    items.forEach(function (i) {
      if (!i.complete) return;
      // Prefer the real completion timestamp when it's available.
      // Tasks completed before schema v19 fall back to the last
      // update time so they still contribute to the historical
      // trend; tasks without any timestamp are skipped rather than
      // guessed.
      var ts = i.completed_at || i.updated_at;
      if (!ts) return;
      var key = new Date(ts).toISOString().substring(0, 10);
      if (buckets[key] !== undefined) {
        if (i.priority === 1) buckets[key].high++;
        else if (i.priority === 3) buckets[key].low++;
        else buckets[key].normal++;
      }
    });

    var keys = Object.keys(buckets).sort();
    var maxVal = 1;
    keys.forEach(function (k) {
      var t = buckets[k].high + buckets[k].normal + buckets[k].low;
      if (t > maxVal) maxVal = t;
    });

    var barW = Math.floor((W - 60) / keys.length);
    var chartH = H - 40;
    keys.forEach(function (k, idx) {
      var x = 40 + idx * barW;
      var b = buckets[k];
      var total = b.high + b.normal + b.low;
      var h = (total / maxVal) * chartH;

      var y = H - 20 - h;
      var seg = 0;
      if (b.high > 0) {
        var sh = (b.high / total) * h;
        ctx.fillStyle = "#ef4444";
        ctx.fillRect(x + 1, y + seg, barW - 2, sh);
        seg += sh;
      }
      if (b.normal > 0) {
        var sn = (b.normal / total) * h;
        ctx.fillStyle = "#3b82f6";
        ctx.fillRect(x + 1, y + seg, barW - 2, sn);
        seg += sn;
      }
      if (b.low > 0) {
        var sl = (b.low / total) * h;
        ctx.fillStyle = "#10b981";
        ctx.fillRect(x + 1, y + seg, barW - 2, sl);
      }

      if (idx % 5 === 0) {
        ctx.fillStyle =
          getComputedStyle(document.documentElement).getPropertyValue(
            "--text-secondary",
          ) || "#888";
        ctx.font = "9px sans-serif";
        ctx.fillText(k.substring(5), x, H - 5);
      }
    });
    return ch.container;
  }

  function _chartTimeBlocks(items) {
    var W = 700;
    var H = 180;
    var ch = _chartCanvas("Time Block Distribution", W, H);
    var ctx = ch.ctx;

    var blocks = [
      "early_morning",
      "morning",
      "late_morning",
      "noon",
      "early_afternoon",
      "afternoon",
      "late_afternoon",
      "early_evening",
      "evening",
      "late_evening",
      "night",
      "late_night",
    ];
    var labels = [
      "Early AM",
      "Morning",
      "Late AM",
      "Noon",
      "Early PM",
      "Afternoon",
      "Late PM",
      "Early Eve",
      "Evening",
      "Late Eve",
      "Night",
      "Late Night",
    ];
    var counts = {};
    blocks.forEach(function (b) {
      counts[b] = 0;
    });

    items.forEach(function (i) {
      var block = i.effective_time_block;
      if (block && counts[block] !== undefined) {
        counts[block]++;
      }
    });

    var maxVal = 1;
    blocks.forEach(function (b) {
      if (counts[b] > maxVal) maxVal = counts[b];
    });

    var barW = Math.floor((W - 60) / blocks.length);
    var chartH = H - 40;
    var gradient = [
      "#1e3a5f",
      "#1e4d7a",
      "#2563a0",
      "#3b82f6",
      "#60a5fa",
      "#93c5fd",
      "#fbbf24",
      "#f59e0b",
      "#d97706",
      "#7c3aed",
      "#4c1d95",
      "#1e1b4b",
    ];

    blocks.forEach(function (b, idx) {
      var x = 40 + idx * barW;
      var h = (counts[b] / maxVal) * chartH;
      ctx.fillStyle = gradient[idx];
      ctx.fillRect(x + 1, H - 20 - h, barW - 2, h);

      ctx.save();
      ctx.fillStyle =
        getComputedStyle(document.documentElement).getPropertyValue(
          "--text-secondary",
        ) || "#888";
      ctx.font = "8px sans-serif";
      ctx.translate(x + barW / 2, H - 5);
      ctx.rotate(-Math.PI / 4);
      ctx.fillText(labels[idx], 0, 0);
      ctx.restore();
    });
    return ch.container;
  }

  function _chartAccuracy(items) {
    var W = 400;
    var H = 400;
    var ch = _chartCanvas("Estimate Accuracy", W, H);
    var ctx = ch.ctx;

    var pts = [];
    items.forEach(function (i) {
      if (i.estimated_minutes > 0 && i.time_spent > 0) {
        pts.push({ est: i.estimated_minutes, actual: i.time_spent / 60 });
      }
    });

    if (pts.length === 0) {
      ctx.fillStyle =
        getComputedStyle(document.documentElement).getPropertyValue(
          "--text-secondary",
        ) || "#888";
      ctx.font = "13px sans-serif";
      ctx.fillText("No items with both estimate and tracked time", 20, 30);
      return ch.container;
    }

    var maxVal = 1;
    pts.forEach(function (p) {
      if (p.est > maxVal) maxVal = p.est;
      if (p.actual > maxVal) maxVal = p.actual;
    });
    maxVal = Math.ceil(maxVal * 1.1);

    var pad = 50;
    var cW = W - pad * 2;
    var cH = H - pad * 2;

    // Reference line (perfect accuracy)
    ctx.strokeStyle =
      getComputedStyle(document.documentElement).getPropertyValue("--border") ||
      "#ccc";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(pad, H - pad);
    ctx.lineTo(pad + cW, H - pad - cH);
    ctx.stroke();
    ctx.setLineDash([]);

    // Points
    pts.forEach(function (p) {
      var x = pad + (p.est / maxVal) * cW;
      var y = H - pad - (p.actual / maxVal) * cH;
      ctx.fillStyle = p.actual > p.est ? "#ef4444" : "#10b981";
      ctx.beginPath();
      ctx.arc(x, y, 5, 0, Math.PI * 2);
      ctx.fill();
    });

    // Axis labels
    ctx.fillStyle =
      getComputedStyle(document.documentElement).getPropertyValue(
        "--text-secondary",
      ) || "#888";
    ctx.font = "11px sans-serif";
    ctx.fillText("Estimated (min)", W / 2 - 40, H - 8);
    ctx.save();
    ctx.translate(12, H / 2 + 30);
    ctx.rotate(-Math.PI / 2);
    ctx.fillText("Actual (min)", 0, 0);
    ctx.restore();

    return ch.container;
  }

  // Smart add sheet
  // ====================================================================

  // What was decided on the chips for words that may be a priority, by
  // the words as typed: true reads them as the priority, false keeps
  // them in the name. Sent with the task.
  var priorityWords = {};
  // The latest question put to the parser; the answer to an earlier one
  // is not shown.
  var parseCount = 0;

  function openAddSheet() {
    if (!addSheet) return;
    addInput.value = "";
    priorityWords = {};
    parseCount++;
    if (addEntities) addEntities.innerHTML = "";
    // Sync list selector
    if (addListSelect) {
      addListSelect.innerHTML = "";
      cachedLists.forEach(function (lst) {
        var opt = document.createElement("option");
        opt.value = lst.id;
        opt.textContent = lst.name;
        if (lst.id === currentListId) opt.selected = true;
        addListSelect.appendChild(opt);
      });
    }
    addSheet.classList.remove("hidden");
    trapFocus(addSheet);
    addInput.focus();
  }

  function closeAddSheet() {
    animateSheetClose(addSheet);
  }

  if (addSheetClose) addSheetClose.addEventListener("click", closeAddSheet);
  if (addSheet) {
    addSheet
      .querySelector(".sheet-backdrop")
      .addEventListener("click", closeAddSheet);
  }

  // NLP preview debounce
  if (addInput) {
    addInput.addEventListener("input", function () {
      clearTimeout(parseDebounceTimer);
      parseCount++;
      // A decision holds while its words are in the text.
      var typed = addInput.value.toLowerCase().split(/\s+/).join(" ");
      Object.keys(priorityWords).forEach(function (words) {
        if (typed.indexOf(words) === -1) delete priorityWords[words];
      });
      if (!addInput.value.trim()) {
        if (addEntities) addEntities.innerHTML = "";
        return;
      }
      parseDebounceTimer = setTimeout(previewParse, 300);
    });

    // Single-line: Enter submits, Shift+Enter for newline
    addInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        addForm.dispatchEvent(new Event("submit"));
      }
    });
  }

  async function previewParse() {
    var text = addInput.value.trim();
    if (!text) return;
    var asked = ++parseCount;
    try {
      // A question, though it is put with POST: given up at the
      // deadline of a read.
      var result = await api(
        "/parse",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: text, priority_words: priorityWords }),
        },
        READ_DEADLINE,
      );
      if (asked === parseCount) renderEntityChips(result);
    } catch (e) {
      // Parsing preview is best-effort
    }
  }

  // Read the words as the priority, or keep them in the name.
  function decidePriority(span, isPriority) {
    priorityWords[span.text.toLowerCase()] = isPriority;
    clearTimeout(parseDebounceTimer);
    previewParse();
  }

  function chipButton(className, text, label, onClick) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = text;
    button.setAttribute("aria-label", label);
    button.title = label;
    // The text keeps the focus, and a phone its keyboard.
    button.addEventListener("mousedown", function (e) {
      e.preventDefault();
    });
    button.addEventListener("click", onClick);
    return button;
  }

  function renderEntityChips(parseResult) {
    if (!addEntities) return;
    // A chip used from the keyboard is replaced by the new one for the
    // same words.
    var active = document.activeElement;
    var focused = addEntities.contains(active) ? active.dataset.start : null;
    addEntities.innerHTML = "";

    (parseResult.spans || []).forEach(function (span) {
      var chip = document.createElement("span");
      chip.className = "entity-chip " + span.kind;
      chip.textContent = span.display;
      if (span.kind === "priority") {
        var keep = chipButton(
          "entity-chip-remove",
          "\u00d7",
          "Keep \u201c" + span.text + "\u201d in the name, with no priority",
          function () {
            decidePriority(span, false);
          },
        );
        keep.dataset.start = span.start;
        chip.appendChild(keep);
      }
      addEntities.appendChild(chip);
    });

    (parseResult.priority_suggestions || []).forEach(function (span) {
      var chip = chipButton(
        "entity-chip priority suggested",
        span.display + "?",
        span.display + "? Read \u201c" + span.text + "\u201d as the priority",
        function () {
          decidePriority(span, true);
        },
      );
      chip.dataset.start = span.start;
      addEntities.appendChild(chip);
    });

    if (focused !== null) {
      var heir = addEntities.querySelector('[data-start="' + focused + '"]');
      (heir || addInput).focus();
    }
  }

  if (addForm) {
    addForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      var text = addInput.value.trim();
      var targetList = addListSelect ? addListSelect.value : currentListId;
      if (!text || !targetList) return;

      var path = "/lists/" + targetList + "/items";
      var body = { id: newItemId(), reminder: text, parse_nlp: true };
      if (Object.keys(priorityWords).length)
        body.priority_words = priorityWords;
      var opts = {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      };

      // A refused task stays in the sheet, to be corrected.
      var outcome = await sendOrQueue(path, opts);
      if (outcome === "sent") {
        closeAddSheet();
        await refreshCurrentList();
        showToast("Task added");
      } else if (outcome === "queued") {
        closeAddSheet();
        showToast("Added (offline)");
      }
    });
  }

  // ====================================================================
  // Item detail sheet
  // ====================================================================

  // The id of the list a task is in, other than the chosen one, or
  // null: as the search found it, else by the stored copies of the
  // lists. An address can be older than the search, or kept from
  // another visit.
  async function otherListOf(itemId) {
    var found = foundTasks[itemId];
    for (var i = 0; i < cachedLists.length; i++) {
      var listId = cachedLists[i].id;
      if (listId === currentListId) continue;
      if (found) {
        if (found.listId === listId) return listId;
        continue;
      }
      var record = await getCachedListRecord(listId);
      var there = ((record && record.items) || []).some(function (item) {
        return item.id === itemId;
      });
      if (there) return listId;
    }
    return null;
  }

  // The task the person tapped in the page, until the address has
  // changed to it (onRouteChange). A task of another list brings its
  // list with it: a tapped one for the device, as a list chosen in the
  // list sheet is; one opened by its address for this tab only.
  var tappedTask = null;

  var STORED_TASK_SHOWN_AFTER = 1000;
  // While a list chosen to open a task in is read: its id, and that of
  // the list chosen before (from), to go back to where the server no
  // longer has it for this page. null otherwise.
  var openingIn = null;

  // Opens a task that is not in the chosen list: one the search found,
  // or an address. Its list is chosen, as the task sheet is about a
  // task of that list, with its columns and its subtasks. The stored
  // copy of the list stands in for an answer that does not come, never
  // for the server's refusal of the list (leaveList).
  async function openTaskOfAnotherList(itemId) {
    var atStart = !appReady;
    // Tapped here, its list is the person's choice. One that came by
    // its address alone, at the start or from a link, is this tab's.
    var byAddress = tappedTask !== itemId;
    // Whether the task is still the one asked for, after each wait.
    function wanted() {
      return getRoute().id === itemId;
    }
    function shown() {
      return cachedItems.some(function (item) {
        return item.id === itemId;
      });
    }
    var listId = await otherListOf(itemId);
    if (listId !== null && wanted()) {
      var opening = { list: listId, from: currentListId };
      openingIn = opening;
      var read = chooseList(listId, byAddress).finally(function () {
        if (openingIn === opening) openingIn = null;
      });
      // As the server has it, or, where the server is slow to answer,
      // as it is stored here.
      await Promise.race([
        read,
        new Promise(function (resolve) {
          setTimeout(resolve, STORED_TASK_SHOWN_AFTER);
        }),
      ]);
      if (!shown()) await read;
      if (currentListId !== listId) {
        // Another list was chosen meanwhile, or the server refused this
        // one, which leaveList has said: the task is let go.
        if (wanted()) navigateTo(shownView());
        return;
      }
    }
    if (!wanted()) return;
    if (shown()) {
      openDetailSheet(itemId);
      return;
    }
    // In no list: deleted a moment ago elsewhere, for one. Saying
    // nothing left a tap without effect, and the address in place, so
    // that a second tap on the same task was not a change of address at
    // all.
    navigateTo(shownView());
    if (!atStart) showToast("That task could not be found");
  }

  // The task in the sheet: its id, its list's, what the sheet was drawn
  // from (as), and the field that was in use when it was last drawn
  // again and was left as it was (kept). null while no task is open.
  var shownTask = null;

  // The tasks this page is deleting: their sheet closes without a word,
  // as the delete has its own. And the task whose sheet closed because
  // it was deleted elsewhere: what was typed there has nowhere to go.
  var deletingHere = {};
  var goneTask = null;

  function subtasksOf(itemId) {
    return cachedItems.filter(function (item) {
      return item.parent_id === itemId;
    });
  }

  function waitingSubtasksOf(itemId) {
    return QueueRules.queuedAdds(waitingChanges(), currentListId).filter(
      function (queued) {
        return queued.parent_id === itemId;
      },
    );
  }

  // A task with the edits made in its sheet that the page's copy of it
  // does not have yet: they are not taken back while they are on their
  // way.
  function withEdits(item) {
    return Object.assign(
      {},
      item,
      sentItemFields[item.id],
      pendingItemFields[item.id],
    );
  }

  // Everything the sheet of a task shows, to tell whether it changed.
  function taskDrawnFrom(item) {
    return fingerprint([
      withEdits(item),
      subtasksOf(item.id),
      waitingSubtasksOf(item.id),
      cachedBoardData && cachedBoardData.board_columns,
    ]);
  }

  function openDetailSheet(itemId) {
    if (!detailSheet || !detailBody) return;
    var item = cachedItems.find(function (it) {
      return it.id === itemId;
    });
    if (!item) {
      if (wideWindow.matches && shownTask) {
        // The panel stays while the task's list is read, and does not
        // take edits for the task it is leaving.
        detailBody.inert = true;
      } else {
        releaseFocusTrap(detailSheet);
        detailSheet.classList.add("hidden");
        shownTask = null;
      }
      openTaskOfAnotherList(itemId);
      return;
    }
    goneTask = null;
    detailBody.inert = false;

    var closed =
      detailSheet.classList.contains("hidden") ||
      detailSheet.classList.contains("closing");
    var again = !closed && shownTask !== null && shownTask.id === itemId;
    var drawn = drawTask(item);
    var kept = null;
    if (again) {
      kept = replaceTask(drawn);
    } else {
      // Another task: a field left with the browser's Back is saved for
      // the one it was typed for.
      if (detailBody.contains(document.activeElement)) {
        document.activeElement.blur();
      }
      detailBody.replaceChildren.apply(
        detailBody,
        Array.from(drawn.childNodes),
      );
    }
    shownTask = {
      id: itemId,
      listId: currentListId,
      as: taskDrawnFrom(item),
      kept: kept,
    };
    if (again) return;

    if (closed) noteFocus(detailSheet);
    keepingTaskInPlace(itemId, function () {
      detailSheet.classList.remove("hidden", "closing");
      _fitCalendar();
      markOpenTask();
    });
    detailSheet.querySelector(".sheet-content").scrollTop = 0;
    if (!wideWindow.matches) holdFocus(detailSheet);
    focusInPlace(detailClose);
  }

  // The task in the sheet as it is now. It can change in its own row,
  // on another device or by Undo, and be deleted: the sheet showed what
  // it was when it was opened, and took edits for a task that was gone.
  function followShownTask() {
    if (!detailSheet || detailSheet.classList.contains("hidden")) return;
    // Closing, or on its way to another task.
    if (!shownTask || getRoute().id !== shownTask.id) return;
    if (shownTask.listId !== currentListId) {
      closeDetailSheet();
      return;
    }
    var item = cachedItems.find(function (it) {
      return it.id === shownTask.id;
    });
    if (!item) {
      // A stored copy can be older than the task, and a list that is
      // still being read has no tasks yet: only the server's own answer
      // says that it is gone.
      var here = deletingHere[shownTask.id];
      if (!here && !(listIsServers && shownListId === currentListId)) return;
      goneTask = shownTask.id;
      delete pendingItemFields[goneTask];
      closeDetailSheet();
      if (!here) showToast("That task was deleted");
      return;
    }
    // An edit that was refused as out of date waits for the person to
    // choose between the two.
    if (detailBody.querySelector(".detail-conflict")) return;
    var left = shownTask.kept && document.activeElement !== shownTask.kept;
    if (!left && taskDrawnFrom(item) === shownTask.as) return;
    if (redrawHeld()) return;
    openDetailSheet(shownTask.id);
  }

  // A field that was in use when the rest was drawn again is drawn once
  // it has been left: what it shows may have changed as well.
  if (detailBody) {
    detailBody.addEventListener("focusout", function () {
      if (shownTask && shownTask.kept) setTimeout(followShownTask, 0);
    });
  }

  // What Tab and the focus are found by when a task is drawn again: a
  // part of the sheet has a label of its own, or a class.
  function partName(part) {
    var label = part.querySelector("label");
    return label ? label.textContent : part.className;
  }

  function partOf(parent, el) {
    return Array.from(parent.children).find(function (part) {
      return part.contains(el);
    });
  }

  function partNamed(parent, name) {
    return Array.from(parent.children).find(function (part) {
      return partName(part) === name;
    });
  }

  // Puts what is in drawn in the place of what is in old, around the
  // part that stays in the page. False, with nothing changed, where
  // drawn has no such part.
  function replaceAround(old, drawn, stays) {
    var kept = partOf(old, stays);
    var twin = partNamed(drawn, partName(kept));
    if (!twin) return false;
    if (kept !== stays && !replaceAround(kept, twin, stays)) return false;
    while (old.firstChild !== kept) old.firstChild.remove();
    while (old.lastChild !== kept) old.lastChild.remove();
    while (drawn.firstChild !== twin) old.insertBefore(drawn.firstChild, kept);
    twin.remove();
    while (drawn.firstChild) old.appendChild(drawn.firstChild);
    return true;
  }

  // Puts a task drawn again in the place of the one in the sheet. A
  // field in use never leaves the page: its text, its caret and a date
  // that is half typed stay, and so does a list the browser has open
  // for it. A button or a check box with the focus gives it to the one
  // that takes its place. Returns the field that stayed, or null.
  function replaceTask(drawn) {
    var active = document.activeElement;
    var inUse = active && detailBody.contains(active) ? active : null;
    var content = detailSheet.querySelector(".sheet-content");
    var scrolled = content.scrollTop;

    // What became of the last edit goes on being said.
    var said = detailBody.querySelector(".detail-save-indicator");
    if (said && said.textContent && !said.querySelector(".item-unsent")) {
      drawn.querySelector(".detail-save-indicator").replaceWith(said);
    }
    // A subtask typed and not added yet is saved nowhere else.
    var adding = detailBody.querySelector(".detail-add-subtask input");
    var addingAgain = drawn.querySelector(".detail-add-subtask input");
    if (adding && addingAgain) addingAgain.value = adding.value;

    if (inUse && (isTypedIn(inUse) || inUse.tagName === "SELECT")) {
      var stays = inUse.closest(
        ".detail-add-subtask, .detail-recurrence-row, .detail-field",
      );
      if (stays && replaceAround(detailBody, drawn, stays)) {
        content.scrollTop = scrolled;
        return inUse;
      }
    }

    var stopsOf = function (part) {
      return [part]
        .concat(Array.from(part.querySelectorAll("*")))
        .filter(function (el) {
          return el.matches("button, input, select, textarea");
        });
    };
    var part = inUse && partOf(detailBody, inUse);
    var name = part && partName(part);
    var at = part && stopsOf(part).indexOf(inUse);
    detailBody.replaceChildren.apply(detailBody, Array.from(drawn.childNodes));
    content.scrollTop = scrolled;
    if (part) {
      var twin = partNamed(detailBody, name);
      var stops = twin ? stopsOf(twin) : [];
      focusInPlace(stops[at] || stops[0] || detailClose);
    }
    return null;
  }

  // The sheet of a task, its fields filled in.
  function drawTask(item) {
    var itemId = item.id;
    var body = document.createElement("div");
    item = withEdits(item);

    // Completion toggle
    var statusDiv = document.createElement("div");
    statusDiv.className = "detail-field";
    var statusLabel = document.createElement("label");
    statusLabel.textContent = "Status";
    statusDiv.appendChild(statusLabel);
    var statusBtn = document.createElement("button");
    statusBtn.type = "button";
    statusBtn.className = "btn-toggle " + (item.complete ? "done" : "active");
    statusBtn.textContent = item.complete
      ? "\u2713 Completed"
      : "Mark Complete";
    // The sheet follows the task (followShownTask).
    statusBtn.addEventListener("click", function () {
      onToggle(itemId);
    });
    statusDiv.appendChild(statusBtn);
    body.appendChild(statusDiv);

    // Completion timestamp — read-only, only shown when set.
    // The timestamp is managed automatically by the toggle path
    // (set on completion, cleared on un-completion), so the UI
    // displays it for transparency rather than offering it as an
    // editable field.
    if (item.completed_at) {
      var completedDiv = document.createElement("div");
      completedDiv.className = "detail-field";
      var completedLabel = document.createElement("label");
      completedLabel.textContent = "Completed";
      completedDiv.appendChild(completedLabel);
      var completedValue = document.createElement("div");
      completedValue.className = "detail-readonly";
      completedValue.textContent = new Date(item.completed_at).toLocaleString();
      completedDiv.appendChild(completedValue);
      body.appendChild(completedDiv);
    }

    // Reminder
    var reminderField = makeField(
      "Task",
      "textarea",
      item.reminder,
      function (val) {
        saveItemField(itemId, { reminder: val });
      },
    );
    body.appendChild(reminderField);

    // Priority
    var prioDiv = document.createElement("div");
    prioDiv.className = "detail-field";
    var prioLabel = document.createElement("label");
    prioLabel.textContent = "Priority";
    prioDiv.appendChild(prioLabel);
    var prioBtns = document.createElement("div");
    prioBtns.className = "detail-priority-btns";
    [
      { label: "High", value: 1, cls: "active-high" },
      { label: "Normal", value: 2, cls: "active-normal" },
      { label: "Low", value: 3, cls: "active-low" },
    ].forEach(function (p) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = p.label;
      if (item.priority === p.value) btn.classList.add(p.cls);
      btn.addEventListener("click", function () {
        prioBtns.querySelectorAll("button").forEach(function (b) {
          b.className = "";
        });
        btn.classList.add(p.cls);
        saveItemField(itemId, { priority: p.value });
      });
      prioBtns.appendChild(btn);
    });
    prioDiv.appendChild(prioBtns);
    body.appendChild(prioDiv);

    // Due date
    body.appendChild(
      makeField("Due Date", "date", item.due_date || "", function (val) {
        saveItemField(itemId, { due_date: val || null });
        remindAhead.setHasDueDate(Boolean(val));
      }),
    );

    // Due time
    body.appendChild(
      makeField(
        "Due Time",
        "time",
        item.due_time ? item.due_time.substring(0, 5) : "",
        function (val) {
          saveItemField(itemId, { due_time: val ? val + ":00" : null });
        },
      ),
    );

    // Remind ahead. It counts back from the due date, so it sits with
    // the date and is told when the date above is set or cleared.
    var remindAhead = makeRemindAhead(item, function (days, cadence) {
      saveItemField(itemId, {
        remind_before_days: days,
        reminder_cadence: cadence,
      });
    });
    body.appendChild(remindAhead.element);

    // Tags
    body.appendChild(
      makeField("Tags", "text", (item.tags || []).join(", "), function (val) {
        var tags = val
          .split(",")
          .map(function (t) {
            return t.trim();
          })
          .filter(Boolean);
        saveItemField(itemId, { tags: tags });
      }),
    );

    // Board column
    if (
      cachedBoardData &&
      cachedBoardData.board_columns &&
      cachedBoardData.board_columns.length > 0
    ) {
      var colField = document.createElement("div");
      colField.className = "detail-field";
      var colLabel = document.createElement("label");
      colLabel.textContent = "Board Column";
      colField.appendChild(colLabel);
      var colSelect = document.createElement("select");
      cachedBoardData.board_columns.forEach(function (col) {
        var opt = document.createElement("option");
        opt.value = col;
        opt.textContent = col;
        if (item.board_column === col) opt.selected = true;
        colSelect.appendChild(opt);
      });
      colSelect.addEventListener("change", function () {
        saveItemField(itemId, { board_column: colSelect.value });
      });
      colField.appendChild(colSelect);
      body.appendChild(colField);
    }

    // Recurrence
    var recDiv = document.createElement("div");
    recDiv.className = "detail-field";
    var recLabel = document.createElement("label");
    recLabel.textContent = "Recurrence";
    recDiv.appendChild(recLabel);
    var recRow = document.createElement("div");
    recRow.className = "detail-recurrence-row";
    var recTypeSelect = document.createElement("select");
    [
      { label: "None", value: "" },
      { label: "Minutes", value: "minutely" },
      { label: "Daily", value: "daily" },
      { label: "Weekly", value: "weekly" },
      { label: "Monthly", value: "monthly" },
      { label: "Yearly", value: "yearly" },
    ].forEach(function (opt) {
      var o = document.createElement("option");
      o.value = opt.value;
      o.textContent = opt.label;
      if ((item.recurrence_type || "") === opt.value) o.selected = true;
      recTypeSelect.appendChild(o);
    });
    recRow.appendChild(recTypeSelect);
    var recIntervalInput = document.createElement("input");
    recIntervalInput.type = "number";
    recIntervalInput.min = "1";
    recIntervalInput.value = item.recurrence_interval || 1;
    recIntervalInput.placeholder = "Interval";
    recIntervalInput.style.width = "70px";
    recIntervalInput.classList.toggle("hidden", !item.recurrence_type);
    recRow.appendChild(recIntervalInput);
    recDiv.appendChild(recRow);

    recTypeSelect.addEventListener("change", function () {
      var val = recTypeSelect.value || null;
      recIntervalInput.classList.toggle("hidden", !val);
      saveItemField(itemId, {
        recurrence_type: val,
        recurrence_interval: parseInt(recIntervalInput.value) || 1,
      });
    });
    recIntervalInput.addEventListener("change", function () {
      saveItemField(itemId, {
        recurrence_interval: parseInt(recIntervalInput.value) || 1,
      });
    });

    // Recurrence end conditions (only show if recurring)
    if (item.recurrence_type) {
      var endDiv = document.createElement("div");
      endDiv.className = "detail-recurrence-end";
      endDiv.appendChild(
        makeField(
          "End After (count)",
          "number",
          item.recurrence_end_count || "",
          function (val) {
            saveItemField(itemId, {
              recurrence_end_count: parseInt(val) || null,
            });
          },
        ),
      );
      endDiv.appendChild(
        makeField(
          "End Date",
          "date",
          item.recurrence_end_date || "",
          function (val) {
            saveItemField(itemId, { recurrence_end_date: val || null });
          },
        ),
      );
      if (item.recurrence_count > 0) {
        var countInfo = document.createElement("div");
        countInfo.className = "detail-meta";
        countInfo.textContent =
          item.recurrence_count + " completed occurrences";
        endDiv.appendChild(countInfo);
      }
      recDiv.appendChild(endDiv);
    }
    body.appendChild(recDiv);

    // Estimated pomodoros
    body.appendChild(
      makeField(
        "Pomodoro Estimate",
        "number",
        item.estimated_pomodoros || "",
        function (val) {
          saveItemField(itemId, { estimated_pomodoros: parseInt(val) || 0 });
        },
      ),
    );

    // Pomodoro progress (read-only)
    if (item.pomodoro_count > 0 || item.estimated_pomodoros > 0) {
      var pomInfo = document.createElement("div");
      pomInfo.className = "detail-meta";
      var total = item.pomodoro_count * (item.work_duration || 25);
      pomInfo.textContent =
        item.pomodoro_count + " sessions completed (" + total + " min focused)";
      body.appendChild(pomInfo);
    }

    // --- v18 fields ---

    // Time Block
    var timeBlockOptions = [
      ["", "None"],
      ["early_morning", "Early Morning"],
      ["morning", "Morning"],
      ["late_morning", "Late Morning"],
      ["noon", "Noon"],
      ["early_afternoon", "Early Afternoon"],
      ["afternoon", "Afternoon"],
      ["late_afternoon", "Late Afternoon"],
      ["early_evening", "Early Evening"],
      ["evening", "Evening"],
      ["late_evening", "Late Evening"],
      ["night", "Night"],
      ["late_night", "Late Night"],
      ["midnight", "Midnight"],
    ];
    body.appendChild(
      makeSelect(
        "Time Block",
        timeBlockOptions,
        item.due_time_block || "",
        function (val) {
          saveItemField(itemId, { due_time_block: val || null });
        },
      ),
    );

    // Event Date
    body.appendChild(
      makeField("Event Date", "date", item.event_date || "", function (val) {
        saveItemField(itemId, { event_date: val || null });
      }),
    );

    // Estimated Minutes
    body.appendChild(
      makeField(
        "Estimated Time (minutes)",
        "number",
        item.estimated_minutes || "",
        function (val) {
          saveItemField(itemId, { estimated_minutes: parseInt(val) || 0 });
        },
      ),
    );

    // Work Duration
    body.appendChild(
      makeField(
        "Session Length (min, 0 = default)",
        "number",
        item.work_duration || "",
        function (val) {
          saveItemField(itemId, { work_duration: parseInt(val) || 0 });
        },
      ),
    );

    // Break Duration
    body.appendChild(
      makeField(
        "Break Length (min, 0 = default)",
        "number",
        item.break_duration || "",
        function (val) {
          saveItemField(itemId, { break_duration: parseInt(val) || 0 });
        },
      ),
    );

    // Long Break Duration
    body.appendChild(
      makeField(
        "Long Break (min, 0 = default)",
        "number",
        item.long_break_duration || "",
        function (val) {
          saveItemField(itemId, { long_break_duration: parseInt(val) || 0 });
        },
      ),
    );

    // Conditions (read-only display)
    if (item.conditions && item.conditions.length > 0) {
      var condDiv = document.createElement("div");
      condDiv.className = "detail-field";
      var condLabel = document.createElement("label");
      condLabel.textContent = "Conditions";
      condDiv.appendChild(condLabel);
      var condList = document.createElement("div");
      condList.className = "detail-conditions";
      item.conditions.forEach(function (cond) {
        var chip = document.createElement("span");
        chip.className = "condition-chip";
        chip.textContent = cond.type + ": " + cond.expression;
        condList.appendChild(chip);
      });
      condDiv.appendChild(condList);
      body.appendChild(condDiv);
    }

    // Subtasks
    var subtaskDiv = document.createElement("div");
    subtaskDiv.className = "detail-field";
    var subtaskLabel = document.createElement("label");
    subtaskLabel.textContent = "Subtasks";
    subtaskDiv.appendChild(subtaskLabel);

    var children = subtasksOf(itemId);
    var waitingSubtasks = waitingSubtasksOf(itemId);
    if (children.length > 0 || waitingSubtasks.length > 0) {
      var subtaskList = document.createElement("div");
      subtaskList.className = "detail-subtask-list";
      children.forEach(function (child) {
        var row = document.createElement("div");
        row.className =
          "detail-subtask-row" + (child.complete ? " completed" : "");
        var cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = child.complete;
        cb.addEventListener("change", function () {
          onToggle(child.id);
        });
        row.appendChild(cb);
        var text = document.createElement("span");
        text.textContent = child.reminder;
        // By its address, as every task opens: Back leads to this one.
        text.addEventListener("click", function () {
          tappedTask = child.id;
          location.hash = "#/item/" + child.id;
        });
        row.appendChild(text);
        subtaskList.appendChild(row);
      });
      waitingSubtasks.forEach(function (queued) {
        subtaskList.appendChild(
          createQueuedSubtaskRow(queued, "detail-subtask-row"),
        );
      });
      subtaskDiv.appendChild(subtaskList);
    }

    // Inline add subtask
    var addSubRow = document.createElement("div");
    addSubRow.className = "detail-add-subtask";
    var addSubInput = document.createElement("input");
    addSubInput.type = "text";
    addSubInput.placeholder = "Add subtask...";
    var addSubBtn = document.createElement("button");
    addSubBtn.type = "button";
    addSubBtn.textContent = "+";
    addSubBtn.className = "btn-small";
    // Sent or queued as any added task is, with an id of its own.
    addSubBtn.addEventListener("click", async function () {
      var text = addSubInput.value.trim();
      if (!text || !currentListId || addSubBtn.disabled) return;
      addSubBtn.disabled = true;
      var outcome = await sendOrQueue("/lists/" + currentListId + "/items", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id: newItemId(),
          reminder: text,
          parent_id: itemId,
        }),
      });
      addSubBtn.disabled = false;
      // Refused: sendOrQueue has said why, and the text stays.
      if (outcome !== "sent" && outcome !== "queued") return;
      // The field is free for the next one, and keeps the focus. It may
      // have been drawn again meanwhile, or be another task's.
      var field = detailBody.querySelector(".detail-add-subtask input");
      if (field && shownTask && shownTask.id === itemId) {
        if (field.value.trim() === text) field.value = "";
      }
      // The sheet follows with the subtask in its list; one that waits
      // is there already, marked "Not sent".
      if (outcome === "sent") await refreshCurrentList();
      else showToast("Added (offline)");
    });
    addSubInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        addSubBtn.click();
      }
    });
    addSubRow.appendChild(addSubInput);
    addSubRow.appendChild(addSubBtn);
    subtaskDiv.appendChild(addSubRow);

    // Only show subtask section for top-level items
    if (!item.parent_id) {
      body.appendChild(subtaskDiv);
    }

    // Metadata
    var metaDiv = document.createElement("div");
    metaDiv.className = "detail-meta";
    metaDiv.innerHTML =
      "Created: " +
      new Date(item.created_at).toLocaleDateString() +
      "<br>Updated: " +
      new Date(item.updated_at).toLocaleDateString();
    body.appendChild(metaDiv);

    // Save indicator
    var saveInd = document.createElement("div");
    saveInd.className = "detail-save-indicator";
    saveInd.id = "detail-save-indicator";
    // An edit made without the server is waiting to be sent.
    if (item.unsent) saveInd.appendChild(createUnsentLabel());
    body.appendChild(saveInd);

    // Delete button
    var delBtn = document.createElement("button");
    delBtn.className = "detail-delete";
    delBtn.textContent = "Delete Item";
    delBtn.addEventListener("click", function () {
      // The task's row or card, when the list or the board is showing.
      var shown = document.querySelector(
        '.item[data-id="' +
          itemId +
          '"], .board-card[data-id="' +
          itemId +
          '"]',
      );
      onDelete(itemId, item.reminder, shown);
      closeDetailSheet();
    });
    body.appendChild(delBtn);
    return body;
  }

  function makeField(label, type, value, onChange) {
    var div = document.createElement("div");
    div.className = "detail-field";
    var lbl = document.createElement("label");
    lbl.textContent = label;
    div.appendChild(lbl);

    var input;
    if (type === "textarea") {
      input = document.createElement("textarea");
      input.rows = 2;
    } else {
      input = document.createElement("input");
      input.type = type;
    }
    input.value = value;
    // Told once of each value. A field that is only passed through, or
    // whose text is as it was again, has no change: saved as one, it
    // left a step for Undo that takes nothing back.
    var told = input.value;
    function tell() {
      if (input.value === told) return;
      told = input.value;
      onChange(told);
    }
    input.addEventListener("change", tell);
    if (type === "text" || type === "textarea") {
      input.addEventListener("blur", tell);
    }
    div.appendChild(input);
    return div;
  }

  function makeSelect(label, options, value, onChange) {
    var div = document.createElement("div");
    div.className = "detail-field";
    var lbl = document.createElement("label");
    lbl.textContent = label;
    div.appendChild(lbl);
    var select = document.createElement("select");
    options.forEach(function (opt) {
      var el = document.createElement("option");
      el.value = opt[0];
      el.textContent = opt[1];
      if (opt[0] === value) el.selected = true;
      select.appendChild(el);
    });
    select.addEventListener("change", function () {
      onChange(select.value);
    });
    div.appendChild(select);
    return div;
  }

  // An advance reminder is two stored fields, a day count and a
  // cadence, that only mean something together: they are edited as one
  // choice and always saved as a pair.
  var REMIND_AHEAD_MIN_DAYS = 1;
  var REMIND_AHEAD_MAX_DAYS = 90;
  var REMIND_AHEAD_CHOICES = [
    ["none", "Off"],
    ["once", "Once"],
    ["daily_until_due", "Every day until due"],
  ];

  function remindAheadDays(value) {
    var days = parseInt(value, 10);
    if (isNaN(days)) return REMIND_AHEAD_MIN_DAYS;
    return Math.min(
      Math.max(days, REMIND_AHEAD_MIN_DAYS),
      REMIND_AHEAD_MAX_DAYS,
    );
  }

  function makeRemindAhead(item, onChange) {
    var div = document.createElement("div");
    div.className = "detail-field";
    var lbl = document.createElement("label");
    lbl.textContent = "Remind ahead";
    lbl.htmlFor = "detail-remind-cadence";
    div.appendChild(lbl);

    var row = document.createElement("div");
    row.className = "detail-remind-row";

    var select = document.createElement("select");
    select.id = "detail-remind-cadence";
    select.setAttribute("aria-describedby", "detail-remind-note");
    REMIND_AHEAD_CHOICES.forEach(function (choice) {
      var opt = document.createElement("option");
      opt.value = choice[0];
      opt.textContent = choice[1];
      select.appendChild(opt);
    });
    row.appendChild(select);

    var count = document.createElement("span");
    count.className = "detail-remind-count";
    var daysInput = document.createElement("input");
    daysInput.type = "number";
    daysInput.min = String(REMIND_AHEAD_MIN_DAYS);
    daysInput.max = String(REMIND_AHEAD_MAX_DAYS);
    daysInput.step = "1";
    daysInput.inputMode = "numeric";
    daysInput.setAttribute("aria-label", "Days before the due date");
    count.appendChild(daysInput);
    var unit = document.createElement("span");
    unit.className = "detail-remind-unit";
    count.appendChild(unit);
    row.appendChild(count);
    div.appendChild(row);

    var note = document.createElement("div");
    note.className = "detail-meta";
    note.id = "detail-remind-note";
    div.appendChild(note);

    // A stored pair that asks for no reminder, an unknown cadence or a
    // day count below one, is shown as "Off".
    var stored = REMIND_AHEAD_CHOICES.some(function (choice) {
      return choice[0] === item.reminder_cadence;
    });
    var on = stored && item.remind_before_days >= REMIND_AHEAD_MIN_DAYS;
    select.value = on ? item.reminder_cadence : "none";
    daysInput.value = remindAheadDays(on ? item.remind_before_days : NaN);
    var hasDueDate = Boolean(item.due_date);

    function refresh() {
      var off = select.value === "none";
      count.classList.toggle("hidden", off);
      unit.textContent =
        parseInt(daysInput.value, 10) === 1 ? "day before" : "days before";
      select.disabled = !hasDueDate;
      daysInput.disabled = !hasDueDate;
      note.textContent = hasDueDate
        ? "Mentions the task in the daily summary on the days before it is due."
        : "Needs a due date.";
    }

    function report() {
      if (select.value === "none") {
        onChange(0, "none");
      } else {
        onChange(remindAheadDays(daysInput.value), select.value);
      }
    }

    select.addEventListener("change", function () {
      refresh();
      report();
    });
    daysInput.addEventListener("input", refresh);
    daysInput.addEventListener("change", function () {
      daysInput.value = remindAheadDays(daysInput.value);
      refresh();
      report();
    });
    refresh();

    return {
      element: div,
      setHasDueDate: function (value) {
        hasDueDate = value;
        refresh();
      },
    };
  }

  // Edits waiting out the debounce, by item id. An edit made while
  // another is waiting joins it; replacing it would lose the first.
  var pendingItemFields = {};
  // Edits that have been sent, by item id, until the task has been read
  // again with them.
  var sentItemFields = {};

  function saveItemField(itemId, fields) {
    // Its sheet closed over a field in use: there is nothing to save to.
    if (itemId === goneTask) return;
    pendingItemFields[itemId] = Object.assign(
      pendingItemFields[itemId] || {},
      fields,
    );
    clearTimeout(saveDebounceTimer);
    saveDebounceTimer = setTimeout(flushPendingItemFields, 500);
  }

  // Sends what the task sheet has waiting. Each edit is in the queue
  // before the first of them is answered: called as the page goes out
  // of view, nothing typed is left behind in the page alone.
  async function flushPendingItemFields() {
    clearTimeout(saveDebounceTimer);
    var waiting = pendingItemFields;
    pendingItemFields = {};
    await Promise.all(
      Object.keys(waiting).map(function (itemId) {
        return sendItemFields(itemId, waiting[itemId]);
      }),
    );
  }

  // Sends an edit made in the task sheet, through the queue as every
  // change goes, and says in the sheet what became of it. Without the
  // server the edit is kept and shown as "Not sent"; it was dropped
  // with "Save failed" before.
  async function sendItemFields(itemId, fields) {
    var indicator = saveLineOf(itemId);
    if (indicator) {
      indicator.textContent = "Saving...";
      indicator.className = "detail-save-indicator";
    }
    var edited = Object.assign({}, fields);
    sentItemFields[itemId] = edited;
    if (fields.updated_at === undefined) {
      fields.updated_at = getItemUpdatedAt(itemId);
    }
    var fate = await queueChange("/items/" + itemId, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    });
    // Unless another edit has been sent since.
    function readAgain() {
      if (sentItemFields[itemId] === edited) delete sentItemFields[itemId];
    }
    if (fate.outcome !== "sent") readAgain();
    // The sheet may have been closed meanwhile, or opened for another
    // task: its line is then another one, and nothing is written there.
    indicator = saveLineOf(itemId);
    if (fate.outcome === "sent") {
      if (fate.answer && fate.answer.updated_at) {
        updateCachedItemTimestamp(itemId, fate.answer.updated_at);
      }
      if (indicator) indicator.textContent = "Saved \u2713";
      var saved = indicator;
      setTimeout(function () {
        if (saved && saved.textContent === "Saved \u2713")
          saved.textContent = "";
      }, 2000);
      // The delete that waited for it reads the list itself; its row
      // came back for a moment.
      if (!deletingHere[itemId]) await refreshCurrentList();
      readAgain();
      // The server may have stored it in another form.
      if (listIsServers) followShownTask();
    } else if (fate.outcome === "queued") {
      if (indicator) {
        indicator.textContent = "";
        indicator.appendChild(createUnsentLabel());
      }
    } else if (!indicator) {
      // Not saved, with the person at another task by now: it was lost
      // without a word.
      var task = cachedItems.find(function (it) {
        return it.id === itemId;
      });
      showToast(
        (task ? 'The edit of "' + task.reminder + '"' : "An edit") +
          " was not saved" +
          (fate.outcome === "conflict"
            ? ": modified on another device"
            : fate.message
              ? ": " + fate.message
              : ""),
      );
      await refreshCurrentList();
    } else if (fate.outcome === "conflict") {
      showDetailConflict(
        itemId,
        (fate.answer && fate.answer.current) || {},
        fields,
      );
    } else {
      indicator.textContent = fate.message
        ? "Save failed: " + fate.message
        : "Save failed";
    }
  }

  // The line of the task sheet that says what became of an edit: null
  // where the sheet is closed, or shows another task by now.
  function saveLineOf(itemId) {
    if (!shownTask || shownTask.id !== itemId) return null;
    return detailBody.querySelector(".detail-save-indicator");
  }

  // Offers the two ways out of an edit refused as out of date: the task
  // as the server has it (currentData), or the edit (fields) on top.
  function showDetailConflict(itemId, currentData, fields) {
    var indicator = saveLineOf(itemId);
    if (!indicator) return;
    indicator.textContent = "";
    indicator.className = "detail-save-indicator detail-conflict";

    var msg = document.createElement("span");
    msg.textContent = "Modified on another device";
    indicator.appendChild(msg);

    var refreshBtn = document.createElement("button");
    refreshBtn.className = "conflict-btn";
    refreshBtn.textContent = "Refresh";
    refreshBtn.addEventListener("click", async function () {
      focusInPlace(detailClose);
      indicator.textContent = "";
      indicator.className = "detail-save-indicator";
      await refreshCurrentList();
      // Drawn whether or not the task has changed since: the sheet
      // still shows the edit.
      if (saveLineOf(itemId)) openDetailSheet(itemId);
    });
    indicator.appendChild(refreshBtn);

    var forceBtn = document.createElement("button");
    forceBtn.className = "conflict-btn conflict-force";
    forceBtn.textContent = "Force Save";
    forceBtn.addEventListener("click", function () {
      focusInPlace(detailClose);
      saveItemFieldForce(
        itemId,
        Object.assign({}, fields, {
          force: true,
          updated_at: currentData.updated_at,
        }),
      );
    });
    indicator.appendChild(forceBtn);
  }

  // Force Save: the edit again, on the task as the server has it now.
  function saveItemFieldForce(itemId, fields) {
    return sendItemFields(itemId, fields);
  }

  // Closes the task sheet, if it is open, with the address left alone.
  function leaveDetailSheet() {
    if (!detailSheet || detailSheet.classList.contains("hidden")) return;
    if (detailSheet.classList.contains("closing")) return;
    hideDetailSheet();
  }

  // Closes it and leaves the task's address: for the results it was
  // opened beside, or for the list.
  function closeDetailSheet() {
    hideDetailSheet(function () {
      if (location.hash.startsWith("#/item/")) navigateTo(shownView());
    });
  }

  function hideDetailSheet(afterClose) {
    var itemId = shownTask && shownTask.id;
    // A field in use is left first, and what was typed there saved.
    giveFocusBack(detailSheet, itemId && taskOnScreen(itemId));
    shownTask = null;
    keepingTaskInPlace(itemId, function () {
      animateSheetClose(detailSheet, afterClose);
      _fitCalendar();
      markOpenTask();
    });
  }

  // ====================================================================
  // The open task in the view beside it
  // ====================================================================

  // The task that is open in the panel of a wide window. In a narrow
  // one the sheet covers the view, and nothing there is marked.
  function openTaskId() {
    return wideWindow.matches && shownTask ? shownTask.id : null;
  }

  // Marks a task's row, card or line where it is the open one. Each is
  // marked as it is made.
  function markIfOpen(el) {
    var open = el.dataset.id === openTaskId();
    el.classList.toggle("open-task", open);
    if (open) el.setAttribute("aria-current", "true");
    else el.removeAttribute("aria-current");
  }

  // Another task was opened, or the panel closed.
  function markOpenTask() {
    document.querySelectorAll("#main [data-id]").forEach(markIfOpen);
    _outlineOpenTask();
  }

  // What is on screen in the main area of this kind.
  function onScreenIn(selector) {
    return Array.from(
      document.querySelectorAll("#main > .view.active " + selector),
    ).filter(isOnScreen);
  }

  // The element a task is shown by in the view on screen: its row, its
  // card or its button in the calendar. There it can be under several
  // days: the one under the day given, or else the one last used.
  function taskOnScreen(itemId, day) {
    var shown = onScreenIn("[data-id]:not(.cal-open-task)").filter(
      function (el) {
        return el.dataset.id === itemId;
      },
    );
    var there = shown.find(function (el) {
      return el.dataset.day === day;
    });
    // What stands for the rest of a day stands for no other day's.
    if (there || !itemId) return there;
    return (
      shown.find(function (el) {
        return el.tabIndex === 0;
      }) || shown[0]
    );
  }

  // Changes the width of the view. Its lines wrap anew, and what was
  // being looked at would move: the task the change is about stays at
  // its height on screen or, where that is out of sight, the first one
  // that is not. A task that is opened is brought into sight as well.
  function keepingTaskInPlace(itemId, change) {
    if (!wideWindow.matches) {
      change();
      return;
    }
    var header = document.getElementById("header");
    var top = header.getBoundingClientRect().bottom;
    var inSight = onScreenIn("[data-id]").filter(function (el) {
      var at = el.getBoundingClientRect();
      return at.bottom > top && at.top < window.innerHeight;
    });
    var anchor =
      inSight.find(function (el) {
        return el.dataset.id === itemId;
      }) || inSight[0];
    var was = anchor && anchor.getBoundingClientRect().top;
    change();
    if (anchor && isOnScreen(anchor)) {
      window.scrollBy(0, anchor.getBoundingClientRect().top - was);
    }
    var opened =
      onScreenIn(".cal-open-task")[0] ||
      (shownTask && taskOnScreen(shownTask.id));
    if (opened) opened.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  // Which task an element is for, and in the calendar under which day.
  function spotOf(el) {
    return { id: el.dataset.id, day: el.dataset.day };
  }

  function isAtSpot(el, spot) {
    return (
      Boolean(spot) && el.dataset.id === spot.id && el.dataset.day === spot.day
    );
  }

  // Which control of which task has the focus in the main area, or the
  // menu button of which column; null for anything else. A draw replaces
  // every row and card, and the focus fell to the page with the one it
  // was on.
  function focusedTask() {
    var el = document.activeElement;
    if (el && el.dataset && el.dataset.column) {
      return { column: el.dataset.column };
    }
    var task = el && el.closest ? el.closest("#main [data-id]") : null;
    if (!task) return null;
    return {
      spot: spotOf(task),
      control: el === task ? "" : el.classList[0],
      near: tasksNear(task).map(spotOf),
    };
  }

  // What stands after a draw for what had the focus before it: the same
  // control of the same task, or where the task is gone the one next to
  // it; the menu button of the column in the same place. null where
  // there is none.
  function taskDrawnAgain(focused) {
    if (!focused) return null;
    if (focused.column) {
      return onScreenIn(".board-column-menu").find(function (el) {
        return el.dataset.column === focused.column;
      });
    }
    var task = taskOnScreen(focused.spot.id, focused.spot.day);
    if (task) {
      var control =
        focused.control && task.getElementsByClassName(focused.control)[0];
      return control || task;
    }
    for (var i = 0; i < focused.near.length; i++) {
      var near = taskOnScreen(focused.near[i].id, focused.near[i].day);
      if (near) return near;
    }
    return null;
  }

  // Gives the focus back after a draw, to the view where no task is
  // left to have it.
  function focusTaskAgain(focused) {
    if (!focused || document.activeElement !== document.body) return;
    var to = taskDrawnAgain(focused) || onScreenIn("")[0];
    if (to) focusInPlace(to);
  }

  // ====================================================================
  // The keys of a task (#66)
  // ====================================================================

  // The rows, cards and buttons of the calendar the keys act on. One
  // that waits to be added has no id yet, and nothing to open.
  var TASK =
    ".item[data-id], .board-card[data-id], .board-card-subtask-row[data-id], " +
    "#cal-container [data-day]";

  // The places that show tasks, each with one stop of Tab for them.
  var TASK_PLACES =
    "#items-container, #board-container, #search-results, #cal-container";

  // For each of them, by its id, the task Tab stops at.
  var tabStops = {};

  // The task an element stands for. The calendar's hours are drawn from
  // an answer of their own, and the list may know more of it since.
  function taskOf(el) {
    return taskById(el.dataset.id) || el.taskItem;
  }

  // Makes a row or card a thing the keys can stand on: named by its
  // task, which it keeps for them.
  function standsForTask(el, item) {
    el.taskItem = item;
    el.setAttribute("role", "group");
    el.setAttribute("aria-label", item.reminder);
  }

  // Leaves one stop of Tab for all the tasks of a place, at the task
  // last used there or the first, and after it that task's own checkbox
  // and buttons. Every task had two or three stops, and what comes
  // after the tasks was that many presses away.
  function markTabStop(place) {
    if (!place) return;
    var tasks = Array.from(place.querySelectorAll(TASK));
    var unfolded = tasks.filter(function (el) {
      return !el.closest(".board-card-subtasks.hidden");
    });
    var stop =
      unfolded.find(function (el) {
        return isAtSpot(el, tabStops[place.id]);
      }) || unfolded[0];
    // A subtask on a card comes after its card, and has the last word on
    // its own controls.
    tasks.forEach(function (el) {
      el.tabIndex = el === stop ? 0 : -1;
      el.querySelectorAll("button, input").forEach(function (control) {
        control.tabIndex = el.tabIndex;
      });
    });
  }

  // The stop goes with the focus, however that came to a task.
  document.getElementById("main").addEventListener("focusin", function (e) {
    var task = e.target.closest(TASK);
    if (!task) return;
    var place = task.closest(TASK_PLACES);
    if (!place || isAtSpot(task, tabStops[place.id])) return;
    tabStops[place.id] = spotOf(task);
    markTabStop(place);
  });

  // The tasks Up and Down go through: a column's on the board, a day's
  // in the calendar, or all of the list's or the results'. One that is
  // on its way out is none.
  function tasksIn(place) {
    return Array.from(place.querySelectorAll(TASK)).filter(function (el) {
      return isOnScreen(el) && !el.classList.contains("item-exit");
    });
  }

  function tasksAround(task) {
    var place = task.closest(".board-column") || task.closest(TASK_PLACES);
    if (!place) return [];
    return tasksIn(place).filter(function (el) {
      return el.dataset.day === task.dataset.day;
    });
  }

  // The tasks of the calendar's days before or after a task's own, the
  // nearest day first. step: 1 for those after, -1 for those before.
  function daysBeside(task, step) {
    var days = {};
    tasksIn(task.closest("#cal-container")).forEach(function (el) {
      var day = el.dataset.day;
      (days[day] = days[day] || []).push(el);
    });
    var inOrder = Object.keys(days).sort();
    if (step < 0) inOrder.reverse();
    return inOrder
      .slice(inOrder.indexOf(task.dataset.day) + 1)
      .map(function (day) {
        return days[day];
      });
  }

  // The tasks around one, the nearest first: those after it, then those
  // before it, then on the board those of the other columns, and in the
  // calendar those of the days after and before. A bar of the same task
  // on another day goes when the task does.
  function tasksNear(task) {
    var around = tasksAround(task);
    var at = around.indexOf(task);
    var near = around.slice(at + 1).concat(around.slice(0, at).reverse());
    if (task.closest("#cal-container")) {
      return near
        .concat(...daysBeside(task, 1), ...daysBeside(task, -1))
        .filter(function (el) {
          return el.dataset.id !== task.dataset.id;
        });
    }
    var board = task.closest("#board-container");
    if (!board) return near;
    return near.concat(
      tasksIn(board).filter(function (el) {
        return around.indexOf(el) === -1;
      }),
    );
  }

  // The tasks of the board's columns beside a task's own, the nearest
  // column first. step: 1 to the right, -1 to the left.
  function columnsBeside(task, step) {
    var next = step > 0 ? "nextElementSibling" : "previousElementSibling";
    var columns = [];
    var col = task.closest(".board-column")[next];
    for (; col; col = col[next]) columns.push(tasksIn(col));
    return columns;
  }

  // The task beside one in the next column of the board or day of the
  // calendar that has any, at the height nearest to its own.
  function taskAcross(task, step) {
    var beside = [];
    if (task.closest(".board-column")) beside = columnsBeside(task, step);
    else if (task.closest("#cal-container")) beside = daysBeside(task, step);
    var top = task.getBoundingClientRect().top;
    function away(el) {
      return Math.abs(el.getBoundingClientRect().top - top);
    }
    var tasks = beside.find(function (some) {
      return some.length > 0;
    });
    if (!tasks) return null;
    return tasks.reduce(function (best, el) {
      return away(el) < away(best) ? el : best;
    });
  }

  // Gives a task the focus and brings it into sight.
  function goToTask(task) {
    if (!task) return;
    focusInPlace(task);
    task.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  // Ticks a task by key. In the list one that is done goes to the end,
  // on the board to the last column: the focus does not go along, and
  // the next task has it where this one was.
  async function tickTask(task) {
    var spot = spotOf(task);
    var next = tasksNear(task)[0];
    var nextSpot = next && spotOf(next);
    haptic(10);
    await onToggle(spot.id);
    var now = document.activeElement;
    if (!now || !now.matches(TASK) || !isAtSpot(now, spot)) return;
    var after = tasksNear(now)[0];
    if (nextSpot && (!after || !isAtSpot(after, nextSpot))) {
      goToTask(taskOnScreen(nextSpot.id, nextSpot.day));
    }
  }

  // Where a menu asked for by key opens: at the task, under its first
  // line.
  function menuPlaceAt(el) {
    var at = el.getBoundingClientRect();
    return { x: at.left + 24, y: at.top + Math.min(at.height, 40) };
  }

  // Whether something lies over the view that the keys belong to: a
  // menu, a sheet, the explanation of a figure or the sign-in. A task
  // open beside the view of a wide window does not.
  function isViewCovered() {
    if (activeContextMenu || moveMode || _METRIC_INFO_OPEN) return true;
    if (pinScreenUp) return true;
    if ([keysSheet, addSheet, listSheet, sortSheet].some(isSheetOpen)) {
      return true;
    }
    return isSheetOpen(detailSheet) && !wideWindow.matches;
  }

  // What a key does on a task. Up, Down, Home and End, and on the board
  // and in the calendar Left and Right, go to another; they do so from a
  // task's checkbox and buttons as well, where every other key is the
  // control's own, as it is on what stands for the rest of a day. True
  // where the key was one of these.
  function taskKey(e, task) {
    var around = tasksAround(task);
    var at = around.indexOf(task);
    var goes = {
      ArrowDown: around[at + 1],
      ArrowUp: around[at - 1],
      Home: around[0],
      End: around[around.length - 1],
    };
    if (task.closest(".board-column, #cal-container")) {
      goes.ArrowRight = taskAcross(task, 1);
      goes.ArrowLeft = taskAcross(task, -1);
    }
    if (e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey)) {
      if (!task.dataset.id) return false;
      openItemContextMenu(taskOf(task), menuPlaceAt(task));
      return true;
    }
    if (e.shiftKey) return false;
    if (e.key in goes) {
      goToTask(goes[e.key]);
      return true;
    }
    if (e.target !== task || !task.dataset.id) return false;
    if (["Enter", " ", "Delete", "Backspace"].indexOf(e.key) === -1) {
      return false;
    }
    // Held down, a key does its work once: Delete went through the list.
    if (e.repeat) return true;
    if (e.key === "Enter") {
      tappedTask = task.dataset.id;
      location.hash = "#/item/" + task.dataset.id;
    } else if (e.key === " ") {
      tickTask(task);
    } else {
      var next = tasksNear(task)[0];
      onDelete(task.dataset.id, taskOf(task).reminder, task);
      goToTask(next);
    }
    return true;
  }

  // ====================================================================
  // Single keys, and the list of all keys (#66)
  // ====================================================================

  // N, / and ? can be turned off, on this device: a person who speaks
  // to the computer, or whose hand rests on the keys, sets them off
  // without meaning to (WCAG 2.1.4).
  function singleKeysOn() {
    return localStorage.getItem(SINGLE_KEYS_KEY) !== "off";
  }

  // Set by "/" in another view, until the search is on screen.
  var searchFieldAwaited = false;

  function goToSearchField() {
    searchFieldAwaited = false;
    if (!searchInput) return;
    searchInput.focus();
    searchInput.select();
  }

  function openKeysSheet() {
    if (!keysSheet) return;
    keysSheet.classList.remove("hidden");
    trapFocus(keysSheet);
  }

  function closeKeysSheet() {
    animateSheetClose(keysSheet);
  }

  // Adds a task, searches or lists the keys. True where the key was one
  // of these.
  function singleKey(e) {
    if (e.key === "?") {
      openKeysSheet();
    } else if (e.key === "/") {
      if (shownView() === "search") {
        goToSearchField();
      } else {
        searchFieldAwaited = true;
        navigateTo("search");
      }
    } else if (e.key.toLowerCase() === "n" && !e.shiftKey) {
      openAddSheet();
    } else {
      return false;
    }
    return true;
  }

  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    if (!e.key || e.isComposing || !e.target.closest) return;
    if (!appReady || isViewCovered()) return;
    var task = e.target.closest(TASK);
    if (task && taskKey(e, task)) {
      e.preventDefault();
      return;
    }
    // A letter in a field is text, and in a list to choose from it goes
    // to the entry that begins with it.
    if (isTypedIn(e.target) || e.target.tagName === "SELECT") return;
    if (e.repeat || !singleKeysOn()) return;
    if (singleKey(e)) e.preventDefault();
  });

  if (keysSheet) {
    document
      .getElementById("keys-sheet-close")
      .addEventListener("click", closeKeysSheet);
    keysSheet
      .querySelector(".sheet-backdrop")
      .addEventListener("click", closeKeysSheet);
  }

  if (detailClose) detailClose.addEventListener("click", closeDetailSheet);
  if (detailSheet) {
    detailSheet
      .querySelector(".sheet-backdrop")
      .addEventListener("click", closeDetailSheet);
  }

  // ====================================================================
  // Search & filter
  // ====================================================================

  var searchFilters = { priority: null, status: "all", due: null, tags: null };

  // The search is made at once, with the filters as they stand; the
  // tags to filter by are asked for meanwhile, and a server that does
  // not answer for them holds no search back.
  async function refreshSearch() {
    doSearch();
    await fetchTags();
    renderSearchTagChips();
  }

  // The search on screen is made again: what it was made from has
  // changed (the queue of changes, the server being back).
  function searchAgain() {
    if (appReady && shownView() === "search") doSearch(true);
  }

  // The tags to filter by: the server's, or without it those of the
  // lists stored here.
  async function fetchTags() {
    try {
      var data = await api("/tags");
      allTags = data.tags || [];
    } catch (e) {
      allTags = await storedTags();
    }
  }

  // Every tag of the tasks stored here, sorted, as the server gives
  // the tags of its own.
  async function storedTags() {
    var tags = {};
    var lists = cachedLists.slice();
    for (var i = 0; i < lists.length; i++) {
      var stored = await storedList(lists[i].id);
      ((stored && stored.items) || []).forEach(function (item) {
        (item.tags || []).forEach(function (tag) {
          tags[tag] = true;
        });
      });
    }
    return Object.keys(tags).sort();
  }

  function renderSearchTagChips() {
    if (!searchTagChips) return;
    searchTagChips.innerHTML = "";
    if (allTags.length === 0) {
      if (searchTagFilters) searchTagFilters.classList.add("hidden");
      return;
    }
    if (searchTagFilters) searchTagFilters.classList.remove("hidden");
    allTags.forEach(function (tag) {
      var chip = document.createElement("button");
      chip.className = "chip";
      chip.dataset.filter = "tags";
      chip.dataset.value = tag;
      chip.textContent = tag;
      if (searchFilters.tags === tag) chip.classList.add("active");
      chip.addEventListener("click", function () {
        searchFilters.tags = chip.classList.contains("active") ? null : tag;
        renderSearchTagChips();
        doSearch();
      });
      searchTagChips.appendChild(chip);
    });
  }

  // Filter chip click handlers
  document.querySelectorAll("#search-filters .chip").forEach(function (chip) {
    chip.addEventListener("click", function () {
      var filterType = chip.dataset.filter;
      var value = chip.dataset.value;

      if (filterType === "status") {
        searchFilters.status = value;
        chip.parentElement.querySelectorAll(".chip").forEach(function (c) {
          c.classList.toggle("active", c.dataset.value === value);
        });
      } else if (filterType === "priority") {
        if (chip.classList.contains("active")) {
          chip.classList.remove("active");
          searchFilters.priority = null;
        } else {
          chip.parentElement.querySelectorAll(".chip").forEach(function (c) {
            c.classList.remove("active");
          });
          chip.classList.add("active");
          searchFilters.priority = value;
        }
      } else if (filterType === "due") {
        if (chip.classList.contains("active")) {
          chip.classList.remove("active");
          searchFilters.due = null;
        } else {
          chip.parentElement.querySelectorAll(".chip").forEach(function (c) {
            c.classList.remove("active");
          });
          chip.classList.add("active");
          searchFilters.due = value;
        }
      }
      doSearch();
    });
  });

  if (searchInput) {
    searchInput.addEventListener("input", function () {
      clearTimeout(parseDebounceTimer);
      parseDebounceTimer = setTimeout(doSearch, 200);
    });
  }

  // What the search on screen found: for each task the task itself, the
  // id and the name of its list and that list's columns.
  var foundTasks = {};
  // Counts the searches. One that is still being answered when the next
  // begins is dropped: both showed their results, one under the other.
  var searchesBegun = 0;

  // How long a search waits for the server, in milliseconds, before it
  // shows what the lists stored here have. The server's answers take
  // their place when they come.
  var SEARCH_STORED_AFTER = 1000;

  // What is searched for: the text as typed, and the filters.
  function searchWanted() {
    return {
      text: searchInput ? searchInput.value.trim() : "",
      priority: searchFilters.priority,
      status: searchFilters.status,
      due: searchFilters.due,
      tags: searchFilters.tags,
    };
  }

  // The address of those tasks of a list that the search is for.
  function searchAddress(listId, wanted) {
    var params = [];
    if (wanted.text) params.push("q=" + encodeURIComponent(wanted.text));
    if (wanted.priority) params.push("priority=" + wanted.priority);
    if (wanted.status !== "all") params.push("status=" + wanted.status);
    if (wanted.due) params.push("due=" + wanted.due);
    if (wanted.tags) params.push("tags=" + encodeURIComponent(wanted.tags));
    return "/lists/" + listId + (params.length ? "?" + params.join("&") : "");
  }

  // Whether a task is one the search is for, by the server's own rules
  // (_apply_filters in web/api.py): the page applies them to a list
  // the server does not answer for. Both are held to the cases in
  // tests/data/search_cases.json. now is a Date, the device's clock.
  function searchMatches(item, wanted, now) {
    var text = String(wanted.text || "")
      .trim()
      .toLowerCase();
    if (text && String(item.reminder).toLowerCase().indexOf(text) === -1) {
      return false;
    }

    // Any of the tags named.
    var tagsNamed = String(wanted.tags || "").trim();
    if (tagsNamed) {
      var itemTags = item.tags || [];
      var hasOne = tagsNamed.split(",").some(function (tag) {
        tag = tag.trim();
        return tag !== "" && itemTags.indexOf(tag) !== -1;
      });
      if (!hasOne) return false;
    }

    // Any of the priorities named. A value that is no number filters
    // nothing.
    var prioritiesNamed = String(wanted.priority || "").trim();
    if (prioritiesNamed) {
      var priorities = prioritiesNamed.split(",").map(function (part) {
        part = part.trim();
        return /^[+-]?[0-9]+$/.test(part) ? parseInt(part, 10) : NaN;
      });
      if (!priorities.some(isNaN) && priorities.indexOf(item.priority) === -1) {
        return false;
      }
    }

    var status = String(wanted.status || "all")
      .trim()
      .toLowerCase();
    if (status === "active" && item.complete) return false;
    if (status === "completed" && !item.complete) return false;

    var due = String(wanted.due || "")
      .trim()
      .toLowerCase();
    var today = _dayKey(now);
    if (due === "overdue") return !item.complete && dueIsPast(item, now);
    if (due === "today") return item.due_date === today;
    if (due === "week") {
      var last = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 7);
      return (
        Boolean(item.due_date) &&
        item.due_date >= today &&
        item.due_date <= _dayKey(last)
      );
    }
    if (due === "none") return !item.due_date;
    return true;
  }

  // Whether a task's due date, and its time on the day itself, is past
  // (is_overdue in core/models.py).
  function dueIsPast(item, now) {
    if (!item.due_date) return false;
    var today = _dayKey(now);
    if (item.due_date < today) return true;
    if (item.due_date !== today || !item.due_time) return false;
    // Both in microseconds of the day, to which the server writes a
    // time: at the time itself the task is not past yet.
    var time = /^(\d+):(\d+)(?::(\d+)(?:\.(\d+))?)?/.exec(item.due_time);
    if (!time) return false;
    var due =
      ((Number(time[1]) * 60 + Number(time[2])) * 60 + Number(time[3] || 0)) *
        1000000 +
      Number(((time[4] || "") + "000000").slice(0, 6));
    var at =
      ((now.getHours() * 60 + now.getMinutes()) * 60 + now.getSeconds()) *
        1000000 +
      now.getMilliseconds() * 1000;
    return at > due;
  }

  // A list as it is kept on this device: its tasks with the changes
  // that wait to be sent, the tasks that wait to be added, and its
  // columns. From the copy the page stores or, where there is none,
  // from the answer the service worker has stored. null when the
  // device has nothing of the list.
  async function storedList(listId) {
    var record = await getCachedListRecord(listId);
    var worker = navigator.serviceWorker && navigator.serviceWorker.controller;
    if (!record && worker) {
      try {
        record = (await apiAnswer("/lists/" + listId)).data;
      } catch (e) {
        record = null;
      }
    }
    if (!record) return null;
    var queue = waitingChanges();
    var columns = record.board_columns || [];
    return {
      items: QueueRules.withQueuedChanges(record.items || [], queue, columns),
      adds: QueueRules.queuedAdds(queue, listId),
      columns: columns,
    };
  }

  // What the search finds in a stored list (see storedList). A task
  // that waits to be added has only its text so far: the server reads
  // its date, tags and priority when it is sent, so it is found by
  // text alone, and by no filter of those.
  function searchStored(stored, wanted, now) {
    var byTextAlone =
      !wanted.priority &&
      !wanted.due &&
      !wanted.tags &&
      wanted.status !== "completed";
    var adds = byTextAlone
      ? stored.adds.filter(function (row) {
          return searchMatches(row, { text: wanted.text }, now);
        })
      : [];
    return {
      items: adds.concat(
        stored.items.filter(function (item) {
          return searchMatches(item, wanted, now);
        }),
      ),
      columns: stored.columns,
    };
  }

  // Searches every list. Each list is asked of the server, all at once,
  // and the answers are shown together. A list the server does not
  // answer for is searched in its stored copy: at once where its read
  // fails or the server is known to be away, and after
  // SEARCH_STORED_AFTER where the server is slow. The server's answer
  // takes the stored one's place when it comes.
  //
  // The reads ask for no stored answer: the service worker neither
  // stores what a search found nor gives an old search's answer for it.
  //
  // A server the page knows to be away is not asked: the search is
  // made again when it is back (resumeWithServer).
  //
  // again is true for a search made again by the page itself
  // (searchAgain): its draw takes the place of the one on screen as a
  // later draw of the same search does.
  //
  // Resolves when every read has ended and its outcome is shown.
  async function doSearch(again) {
    if (!searchResults) return;
    searchesBegun += 1;
    var search = searchesBegun;
    var wanted = searchWanted();
    var now = new Date();
    var lists = cachedLists.slice();
    var away = !serverConnected;
    // What is known of each list: the server's answer (answered), that
    // none came (failed), and what its stored copy has (stored: null
    // where there is none; undefined until read, which storedRead does).
    var known = lists.map(function () {
      return { answered: null, failed: away, stored: undefined };
    });
    var waited = away;
    var follows = again === true;

    async function settle() {
      if (search !== searchesBegun) return;
      var unanswered = known.filter(function (list) {
        return !list.answered;
      });
      var asked = unanswered.some(function (list) {
        return !list.failed;
      });
      if (asked && !waited) return;
      var reads = [];
      unanswered.forEach(function (list) {
        if (!list.storedRead) {
          var at = known.indexOf(list);
          list.storedRead = storedList(lists[at].id).then(function (stored) {
            list.stored = stored && searchStored(stored, wanted, now);
          });
        }
        if (list.stored === undefined) reads.push(list.storedRead);
      });
      if (reads.length > 0) {
        await Promise.all(reads);
        return settle();
      }
      showSearch(search, lists, known, follows);
    }

    var timer = null;
    if (away) {
      await settle();
      return;
    }
    var reads = lists.map(function (lst, at) {
      return api(searchAddress(lst.id, wanted), { cache: "no-store" })
        .then(
          function (data) {
            known[at].answered = {
              items: data.items || [],
              columns: data.board_columns || [],
            };
          },
          function () {
            known[at].failed = true;
          },
        )
        .then(settle);
    });
    timer = setTimeout(function () {
      waited = true;
      settle();
    }, SEARCH_STORED_AFTER);
    await Promise.all(reads);
    clearTimeout(timer);
    if (lists.length === 0) await settle();
  }

  // The last draw of the search's results: the search it was of, what
  // it was drawn from, and the tasks it showed.
  var searchDrawn = { search: 0, from: "", ids: {} };

  // Draws what is known of a search (see doSearch): the tasks found,
  // list by list, and under the filters what was not the server's own.
  // "No results found" is said only when every list was searched.
  //
  // A draw that takes the place of the one on screen (a later draw of
  // the same search, or the first of one that follows it) is left out
  // where it would show the same, waits for a press on a task to end,
  // and brings in only the tasks that were not there.
  function showSearch(search, lists, known, follows) {
    if (search !== searchesBegun) return;
    var groups = [];
    var stored = [];
    var unsearched = [];
    var asked = false;
    lists.forEach(function (lst, at) {
      var list = known[at];
      var found = list.answered || list.stored;
      if (!list.answered) {
        if (list.stored) stored.push(lst.name);
        else if (list.failed) unsearched.push(lst.name);
        else asked = true;
      }
      if (found && found.items.length > 0) {
        groups.push({ list: lst, items: found.items, columns: found.columns });
      }
    });
    var notes = [];
    if (stored.length > 0 && stored.length === lists.length) {
      notes.push(
        "The server has not answered. Searched what is saved on this device.",
      );
    } else if (stored.length > 0) {
      notes.push(
        "The server has not answered for " +
          stored.join(", ") +
          ". Searched what is saved of it on this device.",
      );
    }
    if (unsearched.length > 0) {
      notes.push(
        "Not searched: " +
          unsearched.join(", ") +
          ". The server has not answered, and nothing of it is saved on" +
          " this device.",
      );
    }
    var none = groups.length === 0 && unsearched.length === 0 && !asked;

    var from = fingerprint([groups, notes, none]);
    var replaces = follows || searchDrawn.search === search;
    if (replaces && searchDrawn.from === from) return;
    if (replaces && pressHeld) {
      searchDrawWaiting = function () {
        showSearch(search, lists, known, follows);
      };
      return;
    }
    var before = replaces ? searchDrawn.ids : {};
    searchDrawn = { search: search, from: from, ids: {} };

    if (searchNote) {
      searchNote.textContent = notes.join(" ");
      searchNote.classList.toggle("hidden", notes.length === 0);
    }
    if (searchEmpty) searchEmpty.classList.toggle("hidden", !none);
    var focused = focusedTask();
    searchResults.innerHTML = "";
    foundTasks = {};
    groups.forEach(function (group) {
      var groupDiv = document.createElement("div");
      groupDiv.className = "search-list-group";
      var nameDiv = document.createElement("div");
      nameDiv.className = "search-list-name";
      nameDiv.textContent = group.list.name;
      groupDiv.appendChild(nameDiv);

      group.items.forEach(function (item) {
        var row;
        if (item.provisional) {
          row = createQueuedAddRow(item);
        } else {
          foundTasks[item.id] = {
            item: item,
            listId: group.list.id,
            listName: group.list.name,
            columns: group.columns,
          };
          row = createItemCard(item, null);
        }
        // The results of a search are all new; of a draw that replaces
        // its own, those that were not there before.
        if (!before[item.id]) row.classList.add("item-enter");
        searchDrawn.ids[item.id] = true;
        groupDiv.appendChild(row);
      });
      searchResults.appendChild(groupDiv);
    });
    markTabStop(searchResults);
    focusTaskAgain(focused);
  }

  // Deletes the answers to earlier searches from the service worker's
  // store: the worker kept one for every list and every text searched
  // for, and gave it again for the same search without the server,
  // whatever had changed since. Searches no longer leave any.
  async function forgetSearchAnswers() {
    try {
      var cache = await caches.open(DATA_CACHE);
      var requests = await cache.keys();
      await Promise.all(
        requests.map(function (request) {
          var url = new URL(request.url);
          return url.search !== "" && /^\/api\/lists\/[^/]+$/.test(url.pathname)
            ? cache.delete(request)
            : null;
        }),
      );
    } catch (e) {
      /* a browser without the store, or one that cannot reach it, has
         nothing in it to give */
    }
  }

  // ====================================================================
  // Settings
  // ====================================================================

  async function refreshSettings() {
    // Connection info
    var connStatus = document.getElementById("settings-conn-status");
    if (connStatus) {
      var wsConnected = ws && ws.readyState === WebSocket.OPEN;
      var statusText = !serverConnected
        ? navigator.onLine
          ? "Can't reach the server"
          : "Offline"
        : wsConnected
          ? "Connected (live)"
          : "Connected (polling)";
      var statusClass = serverConnected
        ? "settings-conn-online"
        : "settings-conn-offline";
      connStatus.textContent = statusText;
      connStatus.className = "settings-value " + statusClass;
    }
    var serverUrl = document.getElementById("settings-server-url");
    if (serverUrl) serverUrl.textContent = location.host;
    showOfflineUse();

    // Offline queue
    var offlineRow = document.getElementById("settings-offline-row");
    var offlineCount = document.getElementById("settings-offline-count");
    var queueSection = document.getElementById("settings-queue-section");
    var queue = waitingChanges();
    if (offlineRow)
      offlineRow.style.display = queue.length > 0 ? "flex" : "none";
    if (offlineCount) offlineCount.textContent = String(queue.length);
    if (queueSection)
      queueSection.style.display = queue.length > 0 ? "block" : "none";
    renderQueueList(queue);

    // Display info
    updateThemeLabel();
    var viewModeEl = document.getElementById("settings-view-mode");
    if (viewModeEl) {
      var modeLabels = { list: "List", board: "Board", calendar: "Calendar" };
      viewModeEl.textContent = modeLabels[viewMode] || viewMode;
    }

    // Server data
    try {
      var data = await api("/status");
      if (settingsStatus) {
        settingsStatus.textContent =
          data.list_count +
          " lists \u00B7 " +
          data.total_completed +
          "/" +
          data.total_items +
          " completed";
      }
      if (versionText) versionText.textContent = "Version " + data.version;
    } catch (e) {
      if (settingsStatus) settingsStatus.textContent = "Unable to load status";
    }

    // Recently deleted
    refreshTrash();
  }

  async function refreshTrash() {
    var trashList = document.getElementById("trash-list");
    var trashEmpty = document.getElementById("trash-empty");
    if (!trashList) return;

    try {
      var data = await api("/trash");
      var items = data.items || [];
      trashList.innerHTML = "";

      if (items.length === 0) {
        if (trashEmpty) trashEmpty.style.display = "";
        return;
      }
      if (trashEmpty) trashEmpty.style.display = "none";
      trashList.appendChild(
        createNeedsServerNote(
          "Tasks can't be restored while the server can't be reached.",
        ),
      );

      items.forEach(function (item) {
        var row = document.createElement("div");
        row.className = "trash-item";

        var info = document.createElement("div");
        info.className = "trash-item-info";
        var name = document.createElement("div");
        name.className = "trash-item-name";
        name.textContent = item.reminder;
        info.appendChild(name);
        var meta = document.createElement("div");
        meta.className = "trash-item-meta";
        meta.textContent =
          item.list_name + " \u00B7 " + formatDeletedAgo(item.deleted_ago_ms);
        info.appendChild(meta);
        row.appendChild(info);

        var restoreBtn = document.createElement("button");
        restoreBtn.className = "trash-restore-btn";
        restoreBtn.textContent = "Restore";
        needsServer(restoreBtn);
        restoreBtn.addEventListener("click", async function () {
          try {
            await serverOnly("/items/" + item.id + "/restore", {
              method: "PATCH",
            });
            haptic(10);
            showToast("Item restored");
            refreshTrash();
            refreshCurrentList();
          } catch (e) {
            if (!e.noAnswer) showToast("Failed to restore item");
          }
        });
        row.appendChild(restoreBtn);

        trashList.appendChild(row);
      });
    } catch (e) {
      if (trashEmpty) trashEmpty.textContent = "Unable to load deleted items";
    }
  }

  function formatDeletedAgo(ms) {
    var mins = Math.floor(ms / 60000);
    if (mins < 1) return "just now";
    if (mins < 60) return mins + "m ago";
    var hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + "h ago";
    var days = Math.floor(hrs / 24);
    return days + "d ago";
  }

  // ====================================================================
  // Offline queue viewer (settings)
  // ====================================================================

  function describeQueueAction(entry) {
    var path = entry.path || "";
    var method = (entry.opts && entry.opts.method) || "GET";
    if (method === "PATCH" && path.includes("/toggle")) return "Toggle item";
    if (method === "PATCH" && path.includes("/restore")) return "Restore item";
    if (method === "PATCH" && path.includes("/move")) return "Move item";
    if (method === "DELETE") return "Delete item";
    if (method === "POST" && path.includes("/items")) return "Add item";
    if (method === "PUT") return "Update item";
    return method + " " + path.split("/").pop();
  }

  function renderQueueList(queue) {
    var queueList = document.getElementById("settings-queue-list");
    if (!queueList) return;
    queueList.innerHTML = "";
    queue.forEach(function (entry) {
      var row = document.createElement("div");
      row.className = "queue-item";

      var info = document.createElement("span");
      info.className = "queue-item-info";
      info.textContent = describeQueueAction(entry);
      row.appendChild(info);

      var time = document.createElement("span");
      time.className = "queue-item-time";
      time.textContent = formatDeletedAgo(Date.now() - entry.timestamp);
      row.appendChild(time);

      var removeBtn = document.createElement("button");
      removeBtn.className = "queue-item-remove";
      removeBtn.title = "Remove";
      removeBtn.innerHTML = "&times;";
      removeBtn.addEventListener("click", function () {
        removeQueuedChange(entry.timestamp);
        clearOfflineUndo();
        refreshSettings();
      });
      row.appendChild(removeBtn);

      queueList.appendChild(row);
    });
  }

  // Clear all queued changes button
  var clearQueueBtn = document.getElementById("settings-clear-queue");
  if (clearQueueBtn) {
    clearQueueBtn.addEventListener("click", function () {
      if (!confirm("Discard all pending offline changes?")) return;
      saveOfflineQueue([]);
      clearOfflineUndo();
      showToast("Offline queue cleared");
      refreshSettings();
    });
  }

  // Theme toggle
  var themeRow = document.getElementById("settings-theme-row");
  if (themeRow) {
    themeRow.addEventListener("click", function () {
      cycleTheme();
    });
  }

  var keysRow = document.getElementById("settings-keys-row");
  if (keysRow) keysRow.addEventListener("click", openKeysSheet);

  var singleKeysSwitch = document.getElementById("settings-single-keys");
  if (singleKeysSwitch) {
    singleKeysSwitch.checked = singleKeysOn();
    singleKeysSwitch.addEventListener("change", function () {
      localStorage.setItem(
        SINGLE_KEYS_KEY,
        singleKeysSwitch.checked ? "on" : "off",
      );
    });
  }

  // ====================================================================
  // Event handlers
  // ====================================================================

  // Ticks or unticks a task, from wherever in the page that is asked
  // for. The notice waits until the tick is kept, as a delete's does.
  async function onToggle(itemId) {
    var path = "/items/" + itemId + "/toggle";
    var fields = { change_id: newItemId() };
    var ua = getItemUpdatedAt(itemId);
    if (ua !== undefined) fields.updated_at = ua;
    var tick = tickFrom(itemId);
    var step = {};
    var outcome = await sendOrQueue(
      path,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fields),
      },
      step,
    );
    if (outcome === "sent") await refreshCurrentList();
    if (tick && (outcome === "sent" || outcome === "queued")) {
      sayTicked(tick, step);
    }
  }

  // --- The notice of a tick ---
  //
  // Worded as the desktop's status line is (gui/completion_report.py):
  //
  //   Done: "check snooze" — moved to the finished tasks

  // A longer name is cut short, as the desktop cuts it.
  var TICK_NAME_LIMIT = 40;

  function shortName(name) {
    var words = name.split(/\s+/).filter(Boolean).join(" ");
    if (words.length <= TICK_NAME_LIMIT) return words;
    return words.slice(0, TICK_NAME_LIMIT - 1).trimEnd() + "\u2026";
  }

  // A task the page shows, and its list: one of the chosen list, or one
  // that the search found in another. null for a task it does not show.
  function knownTask(itemId) {
    var item = cachedItems.find(function (it) {
      return it.id === itemId;
    });
    if (item) {
      var list = cachedLists.find(function (one) {
        return one.id === currentListId;
      });
      return {
        item: item,
        listId: currentListId,
        listName: list ? list.name : "",
      };
    }
    return foundTasks[itemId] || null;
  }

  // The tasks of the list view in their order, and those above one of
  // them; null while another view is shown, or the task has no row.
  // Not read from the rows on screen: while a press lasts they are not
  // drawn again (redrawHeld), and a tick is made at the end of one.
  function rowsAbove(itemId) {
    if (shownView() !== "home" || viewMode !== "list") return null;
    var all = [];
    tasksInOrder(cachedItems).forEach(function (task) {
      [task.item].concat(task.subtasks).forEach(function (item) {
        all.push(item.id);
      });
    });
    var at = all.indexOf(itemId);
    return at === -1 ? null : { all: all, above: all.slice(0, at) };
  }

  // Whether a row went past another. Rows that came or went meanwhile,
  // by a change made elsewhere, do not count.
  function rowMoved(then, now) {
    if (!then || !now) return false;
    var aboveThen = then.above.filter(function (id) {
      return now.all.indexOf(id) !== -1;
    });
    var aboveNow = now.above.filter(function (id) {
      return then.all.indexOf(id) !== -1;
    });
    return (
      aboveThen.length !== aboveNow.length ||
      aboveThen.some(function (id) {
        return aboveNow.indexOf(id) === -1;
      })
    );
  }

  // A tick that is about to be made: what it makes of the task, and
  // where the task is before it. null for a task the page does not show.
  function tickFrom(itemId) {
    var known = knownTask(itemId);
    if (!known) return null;
    return {
      id: itemId,
      name: '"' + shortName(known.item.reminder) + '"',
      done: !known.item.complete,
      listId: known.listId,
      listName: known.listName,
      column: known.item.board_column,
      rows: rowsAbove(itemId),
      movedTo: null,
    };
  }

  // The tick a move to a column makes: into the last column a task is
  // done, and out of it no longer. null for a move that does neither.
  function tickByMove(itemId, column) {
    var tick = tickFrom(itemId);
    var columns = columnsFor(itemId);
    var last = columns[columns.length - 1];
    if (!tick || last === undefined) return null;
    if (tick.done ? column !== last : tick.column !== last || column === last) {
      return null;
    }
    tick.movedTo = column;
    return tick;
  }

  // Where a ticked task went, as the page now shows it: the column it
  // was moved to; its list, where that is not the one shown; the column
  // it is in now, on the board; in the list view the finished or the
  // open tasks, when its row moved. Otherwise nothing is said.
  function placeOfTick(tick) {
    if (tick.movedTo !== null) return 'moved to "' + tick.movedTo + '"';
    if (tick.listId !== currentListId) {
      return 'in "' + shortName(tick.listName) + '"';
    }
    var known = knownTask(tick.id);
    // A repeating task whose next date has come is open again.
    if (!known || known.item.complete !== tick.done) return "";
    if (shownView() !== "home") return "";
    if (viewMode === "board") {
      // A subtask stands under its task and is in no column.
      var column = known.item.board_column;
      if (known.item.parent_id || column === tick.column) return "";
      return 'moved to "' + column + '"';
    }
    if (!rowMoved(tick.rows, rowsAbove(tick.id))) return "";
    return tick.done
      ? "moved to the finished tasks"
      : "moved back to the open tasks";
  }

  // The notice of the latest tick; the next one takes its place.
  var tickNotice = null;

  function showTickNotice(message, undo) {
    if (tickNotice) tickNotice.remove();
    tickNotice = showToast(message, undo);
  }

  // Says what a tick did and where the task went. With step, what the
  // tick left in the queue and its id, there is an Undo for it.
  function sayTicked(tick, step) {
    var line = (tick.done ? "Done: " : "Not done: ") + tick.name;
    var place = placeOfTick(tick);
    if (place) line += " \u2014 " + place;
    var waits = waitingChanges().some(function (queued) {
      return QueueRules.itemIdOf(queued.path) === tick.id;
    });
    if (waits || !serverConnected) line += " (offline)";
    showTickNotice(
      line,
      step &&
        function () {
          undoTick(tick, step);
        },
    );
  }

  // Undo on the notice of a tick: takes back that one tick, whatever
  // has been done to other tasks since. The task gets back its column,
  // the time it was done and its count of repeats, which ticking it a
  // second time would not give it. A task that has itself been changed
  // since is left as it is, and that is said.
  async function undoTick(tick, step) {
    // An edit of it in the task sheet is such a change.
    if (pendingItemFields[tick.id]) await changesAreKept();
    await queueRunOver();
    var known = knownTask(tick.id);
    var back = Object.assign({}, tick, {
      done: !tick.done,
      column: known ? known.item.board_column : tick.column,
      rows: rowsAbove(tick.id),
      movedTo: null,
    });
    var became = await withQueueLock(async function () {
      if (QueueRules.changedSince(getOfflineQueue(), tick.id, step.after)) {
        return "changed";
      }
      return step.after && takeBackQueuedStep(step) ? "taken back" : "sent";
    });
    if (became === "taken back") {
      sayTicked(back);
      return;
    }
    var changed = tick.name + " was changed since \u2014 not undone";
    if (became === "changed") {
      showTickNotice(changed);
      return;
    }
    try {
      await serverOnly("/items/" + tick.id + "/undo-tick", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ change_id: step.changeId }),
      });
    } catch (e) {
      if (e.noAnswer) return;
      if (e.status === 409) showTickNotice(changed);
      else if (e.status === 404) showTickNotice("Nothing to undo");
      else showTickNotice(tick.name + " not undone");
      await refreshCurrentList();
      return;
    }
    await refreshCurrentList();
    sayTicked(back);
    fetchUndoState();
  }

  // Deletes a task, from wherever in the page that is asked for. The
  // row or card, when given, starts to leave at once. The notice waits
  // until the delete is kept, applied by the server or queued, so that
  // its Undo has that delete to act on; a delete is announced once.
  // Undo on the notice brings this task back, whatever has been done
  // since; the toolbar's Undo takes back the latest change.
  async function onDelete(itemId, reminderText, cardEl) {
    if (cardEl) cardEl.classList.add("item-exit");
    haptic(10);
    var path = "/items/" + itemId;
    deletingHere[itemId] = true;
    // An edit of it that still waits goes first: after the delete it was
    // refused, and Undo brought the task back without it.
    if (pendingItemFields[itemId]) await changesAreKept();
    var ua = getItemUpdatedAt(itemId);
    var opts = { method: "DELETE" };
    if (ua !== undefined) {
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify({ updated_at: ua });
    }
    var name = reminderText ? '"' + reminderText + '"' : "Item";
    var step = {};
    var outcome = await sendOrQueue(path, opts, step);
    if (outcome === "sent") await refreshCurrentList();
    delete deletingHere[itemId];
    if (outcome === "sent") {
      showToast(name + " deleted", function () {
        restoreDeletedItem(itemId, name);
      });
    } else if (outcome === "queued") {
      showToast(name + " deleted (offline)", function () {
        undoQueuedDelete(step, itemId, name);
      });
    } else if (cardEl) {
      // Not deleted: sendOrQueue has said why. The list is drawn again
      // only when it has changed, so the row is put back here.
      cardEl.classList.remove("item-exit");
    }
  }

  // Takes one earlier step of the queue back, leaving the changes made
  // since. It is a step of its own for the toolbar's Undo and Redo.
  // False when the step is no longer in the queue.
  function takeBackQueuedStep(step) {
    var queue = getOfflineQueue();
    var result = QueueRules.withStepTakenBack(queue, step.before, step.after);
    if (!result) return false;
    saveOfflineQueue(result);
    pushOfflineUndo(queue, result);
    return true;
  }

  // A run that is sending the queue may have a change on its way to the
  // server; whether an Undo of it takes it out of the queue or asks the
  // server is known when the run ends. A run of this copy is waited for
  // here; one of another copy by the lock, under which the step is
  // taken back.
  async function queueRunOver() {
    while (replayRunning) {
      await new Promise(function (resolve) {
        setTimeout(resolve, 100);
      });
    }
  }

  // Undo of a delete that was queued. While it waits, it is taken out
  // of the queue, and the changes to the task that it replaced are put
  // back. Once it has been sent, the server has deleted the task, and
  // is asked to restore it.
  async function undoQueuedDelete(step, itemId, name) {
    await queueRunOver();
    var takenBack = await withQueueLock(async function () {
      return takeBackQueuedStep(step);
    });
    if (takenBack) {
      showToast(name + " restored");
    } else {
      await restoreDeletedItem(itemId, name);
    }
  }

  // Undo of a delete the server has applied: the server restores the
  // task by its id. The application's undo stack is shared with the
  // desktop window and every other device, and its latest command may
  // be someone else's.
  async function restoreDeletedItem(itemId, name) {
    try {
      await serverOnly("/items/" + itemId + "/restore", { method: "PATCH" });
    } catch (e) {
      if (e.noAnswer) return;
      if (e.status === 404) {
        // Not deleted at the server: brought back already.
        showToast("Nothing to undo");
        await refreshCurrentList();
      } else {
        showToast(name + " not restored \u2014 see Recently Deleted");
      }
      return;
    }
    showToast(name + " restored");
    await refreshCurrentList();
    fetchUndoState();
  }

  // ====================================================================
  // Undo / Redo (online via server, offline via client-side stack)
  // ====================================================================

  // Undo without the server works on the queue: each queued change
  // records the queue before and after it, and undo and redo put one or
  // the other back. The list follows, since it is drawn from the queue.
  function pushOfflineUndo(before, after) {
    offlineUndoStack.push({ before: before, after: after });
    offlineRedoStack = []; // new action invalidates redo
    updateUndoButtons();
  }

  function clearOfflineUndo() {
    offlineUndoStack = [];
    offlineRedoStack = [];
    updateUndoButtons();
  }

  // Changes are waiting that the server has not seen: undo and redo act
  // on those, whether or not the browser reports the device offline.
  // Undo and Redo are of the changes still waiting in the page while
  // it has such steps, and of what the server did otherwise.
  function undoIsOffline() {
    return offlineUndoStack.length > 0 || offlineRedoStack.length > 0;
  }

  // Undo and Redo: of the changes still waiting in the page, where
  // there are such steps; else of what the server did, which needs the
  // server.
  function updateUndoButtons() {
    var steps = undoIsOffline();
    var unavailable = !steps && !serverConnected;
    [
      [undoBtn, offlineUndoStack, "Undo", "can_undo", "undo_text"],
      [redoBtn, offlineRedoStack, "Redo", "can_redo", "redo_text"],
    ].forEach(function (one) {
      var btn = one[0];
      if (!btn) return;
      showWhetherAvailable(btn, !unavailable);
      if (unavailable) {
        // Not "disabled": a disabled button says nothing when pressed.
        btn.disabled = false;
        btn.title = NEEDS_SERVER;
      } else if (steps) {
        btn.disabled = one[1].length === 0;
        btn.title = one[1].length > 0 ? one[2] + " (offline)" : one[2];
      } else {
        btn.disabled = !serverUndoState[one[3]];
        btn.title = serverUndoState[one[4]]
          ? one[2] + ": " + serverUndoState[one[4]]
          : one[2];
      }
    });
  }

  async function fetchUndoState() {
    try {
      var resp = await api("/undo-state");
      serverUndoState = resp;
      updateUndoButtons();
    } catch (e) {
      /* server unreachable */
    }
  }

  function offlineUndoAction() {
    if (offlineUndoStack.length === 0) return;
    var entry = offlineUndoStack.pop();
    offlineRedoStack.push(entry);
    saveOfflineQueue(entry.before);
    updateUndoButtons();
    showToast("Undone (offline)");
  }

  function offlineRedoAction() {
    if (offlineRedoStack.length === 0) return;
    var entry = offlineRedoStack.pop();
    offlineUndoStack.push(entry);
    saveOfflineQueue(entry.after);
    updateUndoButtons();
    showToast("Redone (offline)");
  }

  // A change that was refused is not there to be taken back, and the
  // person has been told of it: nothing else is undone in its place.
  async function onUndo() {
    if (!(await changesAreKept())) return;
    if (undoIsOffline()) {
      offlineUndoAction();
      return;
    }
    if (withoutServer()) return;
    try {
      var resp = await serverOnly("/undo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      if (resp && resp.ok) {
        showToast("Undone: " + resp.undone);
        refreshCurrentList();
        serverUndoState.can_undo = resp.can_undo;
        serverUndoState.can_redo = resp.can_redo;
        updateUndoButtons();
      }
    } catch (e) {
      /* ignore */
    }
  }

  async function onRedo() {
    if (!(await changesAreKept())) return;
    if (undoIsOffline()) {
      offlineRedoAction();
      return;
    }
    if (withoutServer()) return;
    try {
      var resp = await serverOnly("/redo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      if (resp && resp.ok) {
        showToast("Redone: " + resp.redone);
        refreshCurrentList();
        serverUndoState.can_undo = resp.can_undo;
        serverUndoState.can_redo = resp.can_redo;
        updateUndoButtons();
      }
    } catch (e) {
      /* ignore */
    }
  }

  if (undoBtn) undoBtn.addEventListener("click", onUndo);
  if (redoBtn) redoBtn.addEventListener("click", onRedo);

  // ====================================================================
  // Toast notifications
  // ====================================================================

  // Shows a notice for a few seconds, with an Undo button where there is
  // something for it to do, and returns it.
  function showToast(message, undoCallback) {
    if (!toastContainer) return null;
    var toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = message;

    if (undoCallback) {
      var undoBtn = document.createElement("button");
      undoBtn.className = "toast-undo";
      undoBtn.textContent = "Undo";
      undoBtn.addEventListener("click", function () {
        undoCallback();
        toast.remove();
      });
      toast.appendChild(undoBtn);
    }

    toastContainer.appendChild(toast);
    setTimeout(
      function () {
        toast.remove();
      },
      undoCallback ? 5500 : 3000,
    );
    return toast;
  }

  // ====================================================================
  // List picker sheet
  // ====================================================================

  function renderLists(lists) {
    // Skip re-render if data hasn't changed
    var fp = fingerprint(lists);
    if (fp === lastListsFingerprint) {
      cachedLists = lists;
      return;
    }
    lastListsFingerprint = fp;
    cachedLists = lists;

    // Update header button text
    if (currentListId && lists.length > 0) {
      var current = lists.find(function (l) {
        return l.id === currentListId;
      });
      if (current) nameChosenList(current.name);
    } else if (lists.length > 0) {
      // None is chosen yet: the list that is kept (the one this tab
      // showed before it was loaded again, else the one last chosen on
      // this device), where it is among these; else the first.
      var kept = placeKept(CHOSEN_LIST_KEY);
      var back = lists.find(function (l) {
        return l.id === kept;
      });
      var shown = back || lists[0];
      currentListId = shown.id;
      // This tab's from here on, as the first list is where none was
      // kept. A kept one that is only missing here stays kept: these
      // can be a stored copy of the lists, older than the choice.
      if (back || kept === null) keepPlace(CHOSEN_LIST_KEY, shown.id, true);
      nameChosenList(shown.name);
    }

    // Draw the lists where they are on screen: always at the side of a
    // wide window, in a narrow one while their sheet is open.
    if (
      wideWindow.matches ||
      (listSheet && !listSheet.classList.contains("hidden"))
    ) {
      renderListSheetBody(lists);
    }
  }

  // Shows another list. Resolves once it has been read, or its stored
  // copy is shown in place of an answer. The list is kept as this
  // tab's, and as the device's too unless tabOnly: one that only came
  // with the address of a task was not chosen by the person.
  function chooseList(listId, tabOnly) {
    currentListId = listId;
    keepPlace(CHOSEN_LIST_KEY, listId, tabOnly);
    var chosen = cachedLists.find(function (lst) {
      return lst.id === listId;
    });
    if (chosen && listPickerName) listPickerName.textContent = chosen.name;
    showHeaderTitle();
    markChosenList();
    return refreshCurrentList();
  }

  // The lists changed while one of them was being renamed: they are
  // drawn once the name field is gone.
  var listsDrawWaits = false;

  // Which control among the lists has the keyboard's focus: the list
  // and the control's class, or null.
  function focusedListControl() {
    var el = document.activeElement;
    var row = el && el.closest ? el.closest(".list-row") : null;
    if (!row) return null;
    return { listId: row.dataset.listId, control: el.className };
  }

  function renderListSheetBody(lists) {
    if (!listSheetBody) return;
    // A name being typed is not drawn over. At the side the lists are
    // always on screen, and any change to one of them draws them.
    if (listSheetBody.querySelector(".list-rename-input")) {
      listsDrawWaits = true;
      return;
    }
    listsDrawWaits = false;
    var focused = focusedListControl();
    listSheetBody.innerHTML = "";
    // Another list can be chosen without the server; the lists
    // themselves cannot be changed.
    listSheetBody.appendChild(
      createNeedsServerNote(
        "Lists can't be created, renamed or deleted while the server can't be reached.",
      ),
    );
    lists.forEach(function (lst) {
      var row = document.createElement("div");
      row.className = "list-row";
      row.dataset.listId = lst.id;

      var info = document.createElement("div");
      info.className = "list-row-info";
      info.addEventListener("click", function (e) {
        // A click in the name field places the caret there.
        if (e.target.closest(".list-rename-input")) return;
        if (wideWindow.matches) {
          // Beside Search or Settings a list leads back to the tasks,
          // and a task of the list that is left does not stay open.
          if (lst.id !== currentListId || shownView() !== "home") {
            navigateTo("home");
          }
        } else {
          closeListSheet();
        }
        chooseList(lst.id);
      });

      // The name is the button that shows the list, for the keyboard
      // and a screen reader. A click anywhere on the row does the same.
      var name = document.createElement("button");
      name.type = "button";
      name.className = "list-row-name";
      name.textContent = lst.name;
      info.appendChild(name);

      var stats = document.createElement("div");
      stats.className = "list-row-stats";
      var pct =
        lst.item_count > 0
          ? Math.round((lst.completed_count / lst.item_count) * 100)
          : 0;
      stats.textContent =
        lst.completed_count + "/" + lst.item_count + " done (" + pct + "%)";
      if (lst.overdue_count > 0) {
        stats.textContent += " \u00B7 " + lst.overdue_count + " overdue";
      }
      info.appendChild(stats);
      row.appendChild(info);

      // Action buttons
      var actions = document.createElement("div");
      actions.className = "list-row-actions";

      var renameBtn = document.createElement("button");
      renameBtn.className = "list-action-btn";
      renameBtn.title = "Rename";
      renameBtn.setAttribute("aria-label", "Rename " + lst.name);
      renameBtn.innerHTML = "&#9998;";
      needsServer(renameBtn);
      renameBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        startRenameList(lst.id, lst.name, name);
      });
      actions.appendChild(renameBtn);

      var deleteBtn = document.createElement("button");
      deleteBtn.className = "list-action-btn danger";
      deleteBtn.title = "Delete";
      deleteBtn.setAttribute("aria-label", "Delete " + lst.name);
      deleteBtn.innerHTML = "&times;";
      needsServer(deleteBtn);
      deleteBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        confirmDeleteList(lst.id, lst.name, lst.item_count);
      });
      actions.appendChild(deleteBtn);

      row.appendChild(actions);
      listSheetBody.appendChild(row);
    });
    markChosenList();
    // The keyboard's focus is on the same control of the same list as
    // before. A row's buttons can take it once the row has it: at the
    // side they are shown only then.
    if (focused) {
      var again = Array.prototype.find.call(
        listSheetBody.querySelectorAll(".list-row"),
        function (row) {
          return row.dataset.listId === focused.listId;
        },
      );
      if (again) {
        again.querySelector(".list-row-name").focus();
        var control = again.getElementsByClassName(focused.control)[0];
        if (control) control.focus();
      }
    }
  }

  function openListSheet() {
    if (!listSheet) return;
    renderListSheetBody(cachedLists);
    listSheet.classList.remove("hidden");
    trapFocus(listSheet);
  }

  function closeListSheet() {
    animateSheetClose(listSheet);
  }

  function startRenameList(listId, currentName, nameEl) {
    var input = document.createElement("input");
    input.type = "text";
    input.className = "list-rename-input";
    input.value = currentName;
    input.setAttribute("aria-label", "New name for " + currentName);
    // The field stands in the name's place, not inside it: the name is
    // a button.
    nameEl.hidden = true;
    nameEl.parentElement.insertBefore(input, nameEl);
    input.focus();
    input.select();

    // The field has been left, by a key or by the focus going
    // elsewhere. Taking it out of the page can itself send the focus
    // elsewhere: that is no second leaving.
    var left = false;

    // The name is back in the field's place. Left with a key, the name
    // has the keyboard's focus again; a click elsewhere keeps what it
    // clicked. Lists that changed meanwhile are drawn now.
    function leaveField(byKey) {
      left = true;
      input.remove();
      nameEl.hidden = false;
      if (byKey) nameEl.focus();
      if (listsDrawWaits) renderListSheetBody(cachedLists);
    }

    async function commitRename(byKey) {
      if (left) return;
      var newName = input.value.trim();
      leaveField(byKey);
      if (!newName || newName === currentName) return;
      if (withoutServer()) return;
      var renameFields = { name: newName };
      var renameUa = getListUpdatedAt(listId);
      if (renameUa !== undefined) renameFields.updated_at = renameUa;
      // The new name is on screen while the server is asked.
      nameEl.textContent = newName;
      try {
        await serverOnly("/lists/" + listId, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(renameFields),
        });
        showToast("List renamed");
        await refreshLists();
        renderListSheetBody(cachedLists);
      } catch (e) {
        nameEl.textContent = currentName;
        if (e.status === 409) {
          showToast("List was modified \u2014 refreshing");
          await refreshLists();
          renderListSheetBody(cachedLists);
        } else if (!e.noAnswer) {
          showToast("Failed to rename list");
        }
      }
    }

    input.addEventListener("blur", function () {
      commitRename(false);
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        commitRename(true);
      }
      // The name stays as it was. The key is the field's alone: the
      // next one closes the sheet the lists are in, or an open task.
      if (e.key === "Escape" && !left) {
        e.stopPropagation();
        leaveField(true);
      }
    });
  }

  function confirmDeleteList(listId, name, itemCount) {
    var msg = 'Delete "' + name + '"';
    if (itemCount > 0)
      msg +=
        " and its " + itemCount + " item" + (itemCount > 1 ? "s" : "") + "?";
    else msg += "?";

    if (!confirm(msg)) return;
    if (withoutServer()) return;

    (async function () {
      var delListFields = {};
      var delListUa = getListUpdatedAt(listId);
      if (delListUa !== undefined) delListFields.updated_at = delListUa;
      try {
        await serverOnly("/lists/" + listId, {
          method: "DELETE",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(delListFields),
        });
        showToast("List deleted");
        // The server has deleted it: it is no place to come back to,
        // whatever lists are read next.
        forgetChosenList(function (kept) {
          return kept !== listId;
        });
        if (currentListId === listId) {
          currentListId = null;
        }
        await refreshLists();
        renderListSheetBody(cachedLists);
        if (!currentListId && cachedLists.length > 0) {
          currentListId = cachedLists[0].id;
          nameChosenList(cachedLists[0].name);
        }
        refreshCurrentList();
      } catch (e) {
        if (e.status === 409) {
          showToast("List was modified \u2014 refreshing");
          await refreshLists();
          renderListSheetBody(cachedLists);
        } else if (!e.noAnswer) {
          showToast("Failed to delete list");
        }
      }
    })();
  }

  // Wiring
  if (listPickerBtn) listPickerBtn.addEventListener("click", openListSheet);
  if (listSheetClose) listSheetClose.addEventListener("click", closeListSheet);
  if (listSheet) {
    listSheet
      .querySelector(".sheet-backdrop")
      .addEventListener("click", closeListSheet);
  }

  if (listCreateBtn) {
    needsServer(listCreateBtn);
    listCreateBtn.addEventListener("click", async function () {
      var name = listCreateInput.value.trim();
      if (!name) return;
      try {
        var result = await serverOnly("/lists", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: name }),
        });
        listCreateInput.value = "";
        showToast("List created");
        currentListId = result.id;
        keepPlace(CHOSEN_LIST_KEY, result.id);
        await refreshLists();
        nameChosenList(name);
        renderListSheetBody(cachedLists);
        // Made in a wide window beside Search, Settings or an open
        // task, the new list is shown as any list chosen there is.
        if (wideWindow.matches) navigateTo("home");
        refreshCurrentList();
      } catch (e) {
        if (!e.noAnswer) showToast(e.message || "Failed to create list");
      }
    });
  }
  if (listCreateInput) {
    listCreateInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        listCreateBtn.click();
      }
    });
  }

  // ====================================================================
  // Data loading
  // ====================================================================

  async function refreshLists() {
    // A list chosen while this is on its way may be newer than the
    // answer, as one just made here is: it is not left for not being
    // in it.
    var chosenBefore = currentListId;
    try {
      var answer = await apiAnswer("/lists");
      // The server refused the device while this was on its way: what
      // came back is not shown behind the PIN screen, and not saved
      // after the stores were emptied for the refusal.
      if (pinScreenUp) return;
      var lists = answer.data.lists;
      var leaves =
        answer.savedAt === null &&
        chosenBefore !== null &&
        chosenBefore === currentListId &&
        !lists.some(function (lst) {
          return lst.id === chosenBefore;
        });
      if (leaves) leaveList();
      // A list the server no longer has for this page, deleted or made
      // private, is not kept as the place to come back to. Only by the
      // server's own answer: a stored copy can be older than the list.
      // The list on screen stays kept: it may be newer than the answer
      // and is left above where it is not.
      if (answer.savedAt === null) {
        forgetChosenList(function (listId) {
          return (
            listId === currentListId ||
            lists.some(function (lst) {
              return lst.id === listId;
            })
          );
        });
      }
      renderLists(lists);
      cacheListsData(lists);
      if (answer.savedAt === null) forgetListsNotIn(lists);
      if (leaves) refreshCurrentList();
      // The server's own lists, and its own tasks under them, or no
      // list to have tasks: what is stored and still read is renewed.
      if (answer.savedAt === null && (!currentListId || listIsServers)) {
        sweepStoredData(lists);
      }
      if (answer.savedAt === null) storeLists(lists);
    } catch (e) {
      console.error("Failed to load lists:", e);
      // Fall back to IndexedDB cache
      var cached = await getCachedLists();
      if (cached && cached.length > 0) {
        renderLists(cached);
      }
    }
  }

  // The server no longer has the chosen list for this page: it was made
  // private, or deleted. Nothing of it stays on screen, an open task or
  // menu included; the lists, drawn next, choose another. One chosen
  // only to open a task in is left for the list chosen before it.
  function leaveList() {
    var forTask = openingIn !== null && openingIn.list === currentListId;
    currentListId = forTask ? openingIn.from : null;
    // The list gone back to is this tab's again. The one left is
    // forgotten where it was kept (refreshLists).
    if (currentListId) keepPlace(CHOSEN_LIST_KEY, currentListId, true);
    nameChosenList("No lists");
    closeContextMenu();
    if (detailSheet && !detailSheet.classList.contains("hidden")) {
      closeDetailSheet();
    }
    showToast(
      forTask
        ? "That task could not be found"
        : "The list you had open is no longer available",
    );
  }

  // Deletes what is stored here of every list that is not in lists, the
  // server's own answer. A list made private is not to stay on a device
  // that read it while it was shared.
  async function forgetListsNotIn(lists) {
    var listIds = {};
    lists.forEach(function (lst) {
      listIds[lst.id] = true;
    });
    if (storedCopies !== null) {
      Object.keys(storedCopies).forEach(function (listId) {
        if (!listIds[listId]) delete storedCopies[listId];
      });
    }
    var forgotten = await Promise.all([
      forgetCopiesNotIn(listIds),
      forgetAnswersNotIn(listIds),
    ]);
    if (!forgotten[0] && !forgotten[1]) return;
    // What is on screen of all lists together is read again.
    var view = shownView();
    if (view === "search") refreshSearch();
    if (view === "settings") refreshTrash();
  }

  // The copies in IndexedDB. Resolves to whether there were any.
  async function forgetCopiesNotIn(listIds) {
    var db = await openIDB();
    if (!db) return false;
    return new Promise(function (resolve) {
      var any = false;
      try {
        var tx = db.transaction("listItems", "readwrite");
        var walk = tx.objectStore("listItems").openCursor();
        walk.onsuccess = function () {
          var cursor = walk.result;
          if (!cursor) return;
          if (!listIds[cursor.value.listId]) {
            any = true;
            cursor.delete();
          }
          cursor.continue();
        };
        tx.oncomplete =
          tx.onerror =
          tx.onabort =
            function () {
              resolve(any);
            };
      } catch (e) {
        resolve(false);
      }
    });
  }

  // The list an address of the server is about, by its id; null for one
  // about all lists, or none.
  function listOfAddress(address) {
    var url = new URL(address);
    var inPath = /^\/api\/lists\/([^/]+)/.exec(url.pathname);
    return inPath ? inPath[1] : url.searchParams.get("list_id");
  }

  // The answers stored by the service worker. Once one about such a
  // list is found, those about all lists go as well: the tags, the
  // tasks last deleted. Resolves to whether there was one.
  async function forgetAnswersNotIn(listIds) {
    if (typeof caches === "undefined") return false;
    try {
      var cache = await caches.open(DATA_CACHE);
      var requests = await cache.keys();
      var any = requests.some(function (request) {
        var listId = listOfAddress(request.url);
        return listId !== null && !listIds[listId];
      });
      if (!any) return false;
      await Promise.all(
        requests.map(function (request) {
          var listId = listOfAddress(request.url);
          return listId !== null && listIds[listId]
            ? null
            : cache.delete(request);
        }),
      );
      return true;
    } catch (e) {
      return false; // a store that cannot be reached
    }
  }

  // Shows what is stored here of the list on screen: its tasks and
  // its board, or that nothing of it is stored. record is the list's
  // stored copy, or null. While the list's read is on its way
  // (waiting) nothing is said of a list that is not stored: the read
  // may bring it.
  function showStoredCopy(listId, record, waiting) {
    listIsServers = false;
    serverItems = (record && record.items) || [];
    // A copy stored before columns were kept with the tasks has no
    // board to show.
    serverBoardData =
      record && record.board_columns
        ? QueueRules.boardOfList({
            id: listId,
            name: record.name,
            updated_at: record.updated_at,
            board_columns: record.board_columns,
            wip_limits: record.wip_limits,
            items: serverItems,
          })
        : null;
    // Said as that, and not shown as a list without tasks, or as the
    // list shown before.
    listNotStored = !waiting && !record;
    boardNotStored = !waiting && serverBoardData === null;
    listPending = waiting && !record;
    setDataSavedAt((record && record.savedAt) || 0);
    showQueuedChanges();
  }

  async function refreshCurrentList() {
    if (!currentListId) {
      serverItems = [];
      serverBoardData = null;
      listNotStored = false;
      boardNotStored = false;
      listPending = false;
      shownListId = null;
      showQueuedChanges();
      // There may be one by now.
      await refreshLists();
      if (currentListId) await refreshCurrentList();
      return;
    }
    // Another list may be chosen while this one is read: its answer is
    // then no longer the list on screen, and the read begun for the
    // other list shows that one.
    var listId = currentListId;
    listReadsBegun += 1;
    // Another list than the one on screen: what is stored of it is
    // shown at once, so that the tasks of the list shown before do not
    // stand under its name while it is read. Without the server that
    // can be as long as a read is waited for.
    if (shownListId !== null && shownListId !== listId) {
      var kept = await getCachedListRecord(listId);
      if (listId !== currentListId) return;
      shownListId = listId;
      showStoredCopy(listId, kept, serverConnected);
    }
    try {
      var answer = await apiAnswer("/lists/" + listId);
      // The server refused the device while this was on its way (see
      // refreshLists).
      if (pinScreenUp || listId !== currentListId) return;
      var data = answer.data;
      var fromServer = answer.savedAt === null;
      listIsServers = fromServer;
      serverItems = data.items || [];
      // The board is built from the same answer: one read for both
      // views, and the board follows wherever the list does.
      serverBoardData = QueueRules.boardOfList(data);
      listNotStored = false;
      boardNotStored = false;
      listPending = false;
      shownListId = listId;

      // Kept for use without the server, with the time of this answer.
      if (fromServer) storeListAnswer(listId, data);
      setDataSavedAt(answer.savedAt);

      showQueuedChanges();

      // Refresh list selector counts
      await refreshLists();
      if (fromServer) markSynced();
      else readListAgainSoon();
    } catch (e) {
      console.error("Failed to load list:", e);
      // The server's own word that it has no such list for this page:
      // made private, or deleted. The stored copy does not stand in for
      // that. The lists, read next, have the page leave the list.
      if (e.status === 404 && !e.notTheServers) {
        if (listId !== currentListId) return;
        shownListId = listId;
        showStoredCopy(listId, null, true);
        await refreshLists();
        return;
      }
      // Fall back to IndexedDB cache
      var record = await getCachedListRecord(listId);
      if (listId !== currentListId) return;
      shownListId = listId;
      showStoredCopy(listId, record, false);
      // Not after a refusal of the server's own, a token it rejects or
      // a list it no longer has: asking again changes nothing there.
      if (e.status === undefined || e.notTheServers) readListAgainSoon();
    }
  }

  // The tasks on screen are stored ones. That is as it should be while
  // the server is taken for silent, and the notice says so. But a
  // stored answer can reach a page that goes on counting the server as
  // there: the service worker gives one for a read the server is slow
  // to answer, and by then the server has said something else, the
  // greeting on a WebSocket that has just opened for one. Nothing would
  // read the list again, and stored tasks would stand as current under
  // a green dot. The list is therefore read again shortly, for as long
  // as that is so; not so shortly that reads the server is slow to
  // answer add up.
  var LIST_READ_AGAIN_AFTER = 3000;
  var listReadAgainTimer = null;
  function readListAgainSoon() {
    if (!serverConnected || listReadAgainTimer !== null) return;
    listReadAgainTimer = setTimeout(function () {
      listReadAgainTimer = null;
      if (serverConnected) refreshCurrentList();
    }, LIST_READ_AGAIN_AFTER);
  }

  // ====================================================================
  // Polling (fallback when WebSocket unavailable)
  // ====================================================================

  function startPolling() {
    stopPolling();
    if (pinScreenUp) return;
    pollTimer = setInterval(function () {
      refreshCurrentList();
    }, 3000);
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  // ====================================================================
  // WebSocket (real-time push, replaces polling when connected)
  // ====================================================================

  var ws = null;
  var wsReconnectTimer = null;
  var wsReconnectDelay = 1000;
  var WS_MAX_DELAY = 30000;
  // The longest wait between tries while the page is in view: a server
  // that is back is found within this, whenever it comes back.
  var WS_MAX_DELAY_IN_VIEW = 5000;
  // How long a WebSocket may take to open, in milliseconds.
  var WS_CONNECT_DEADLINE = 10000;
  // An open WebSocket says nothing of a server that went away without
  // closing it: a computer put to sleep, a network that dropped. While
  // the page is in view the server is asked over the WebSocket every
  // WS_PING_INTERVAL milliseconds, and has WS_PONG_DEADLINE to say
  // anything at all. No answer shows that the server is gone; an
  // answer shows only that the WebSocket is alive.
  var WS_PING_INTERVAL = 5000;
  var WS_PONG_DEADLINE = 3000;
  var wsConnectTimer = null;
  var wsPingTimer = null;
  var wsPongTimer = null;

  function connectWebSocket() {
    if (pinScreenUp) return;
    if (
      ws &&
      (ws.readyState === WebSocket.OPEN ||
        ws.readyState === WebSocket.CONNECTING)
    )
      return;
    var protocol = location.protocol === "https:" ? "wss:" : "ws:";
    var wsToken = getAuthToken();
    var url =
      protocol +
      "//" +
      location.host +
      "/ws" +
      (wsToken ? "?token=" + encodeURIComponent(wsToken) : "");
    var socket;
    try {
      socket = new WebSocket(url);
    } catch (e) {
      if (serverConnected) startPolling();
      else scheduleReconnect();
      return;
    }
    ws = socket;
    clearTimeout(wsConnectTimer);
    wsConnectTimer = setTimeout(function () {
      // Closing it here ends in onclose, as a refusal does.
      if (socket.readyState === WebSocket.CONNECTING) socket.close();
    }, WS_CONNECT_DEADLINE);
    socket.onopen = function () {
      clearTimeout(wsConnectTimer);
      wsReconnectDelay = 1000;
      stopPolling();
      // A WebSocket that opens does not show that the server is
      // reached (serverAnswered): where the page takes it for silent,
      // it is asked over HTTP now.
      if (!serverConnected) probeServer();
      replayOfflineQueue();
      waitToPing();
    };
    socket.onmessage = function (e) {
      // The WebSocket is alive; what that says of the server is no
      // more than that (serverAnswered).
      if (ws === socket) waitToPing();
      try {
        var msg = JSON.parse(e.data);
        if (msg.event === "refresh") {
          refreshCurrentList();
          fetchUndoState();
        } else if (msg.event === "hello") {
          onServerPageVersion(msg.page_version);
        }
      } catch (err) {
        /* ignore malformed messages */
      }
    };
    socket.onclose = function () {
      if (ws === socket) {
        ws = null;
        stopPinging();
        clearTimeout(wsConnectTimer);
      }
      // Whether the server still answers is asked now, and shows after
      // that in what is asked of it at intervals.
      if (serverConnected) {
        // Reads at intervals that are under way keep their beat.
        if (!pollTimer) startPolling();
        probeServer();
      }
      scheduleReconnect();
    };
    socket.onerror = function () {
      /* onclose fires after onerror */
    };
  }

  function webSocketOpen() {
    return Boolean(ws) && ws.readyState === WebSocket.OPEN;
  }

  function stopPinging() {
    clearTimeout(wsPingTimer);
    clearTimeout(wsPongTimer);
    wsPingTimer = null;
    wsPongTimer = null;
  }

  // The server has just said something, or the WebSocket has opened:
  // it is asked again after WS_PING_INTERVAL. Not while the page is out
  // of view, where the browser holds timers back and a late one would
  // pass for a server that does not answer.
  function waitToPing() {
    stopPinging();
    if (document.hidden) return;
    wsPingTimer = setTimeout(pingServer, WS_PING_INTERVAL);
  }

  // Asks the server over the WebSocket whether it is there. Its answer,
  // like anything else it sends, arrives in onmessage.
  function pingServer() {
    stopPinging();
    if (!webSocketOpen()) return;
    var socket = ws;
    try {
      socket.send("ping");
    } catch (e) {
      dropWebSocket(socket);
      return;
    }
    wsPongTimer = setTimeout(function () {
      dropWebSocket(socket);
    }, WS_PONG_DEADLINE);
  }

  // The server did not answer over this WebSocket. It is given up
  // without waiting for it to close, which a connection to nothing
  // takes minutes to do, and the server is tried again.
  function dropWebSocket(socket) {
    if (ws !== socket) return;
    stopPinging();
    socket.onopen = null;
    socket.onmessage = null;
    socket.onclose = null;
    socket.onerror = null;
    try {
      socket.close();
    } catch (e) {
      /* it is given up either way */
    }
    ws = null;
    serverSilent();
    scheduleReconnect();
  }

  // Tries the WebSocket again after the current wait, which doubles up
  // to WS_MAX_DELAY_IN_VIEW while the server is silent and the page in
  // view, and to WS_MAX_DELAY otherwise: out of view the browser holds
  // timers back anyway. Not without a network: the "online" event starts
  // it again.
  function scheduleReconnect() {
    if (wsReconnectTimer || !navigator.onLine || pinScreenUp) return;
    // The short limit is for a silent server. One that answers while
    // no WebSocket can be opened is read at intervals meanwhile, and a
    // WebSocket is tried for at the long waits.
    var longest =
      document.hidden || serverConnected ? WS_MAX_DELAY : WS_MAX_DELAY_IN_VIEW;
    wsReconnectTimer = setTimeout(
      function () {
        wsReconnectTimer = null;
        connectWebSocket();
        // Where a WebSocket is not let through, an answer over HTTP
        // shows that the server is back. The server is tried again after
        // this for as long as it does not answer, whatever becomes of
        // the WebSocket.
        if (!serverConnected) {
          probeServer();
          scheduleReconnect();
        }
      },
      Math.min(wsReconnectDelay, longest),
    );
    wsReconnectDelay = Math.min(wsReconnectDelay * 2, WS_MAX_DELAY);
  }

  function disconnectWebSocket() {
    if (wsReconnectTimer) {
      clearTimeout(wsReconnectTimer);
      wsReconnectTimer = null;
    }
    stopPinging();
    clearTimeout(wsConnectTimer);
    if (ws) {
      // Closed on purpose: nothing is to follow from it.
      ws.onclose = null;
      ws.close();
      ws = null;
    }
  }

  // The page went out of view, or came back into it.
  function pageViewChanged() {
    if (document.hidden) {
      // An edit of the task sheet that waits out its half second goes
      // into the queue now: the page may not come back.
      flushPendingItemFields();
      stopPolling();
      stopPinging();
    } else {
      if (pinScreenUp) return;
      refreshCurrentList();
      if (webSocketOpen()) {
        // The server may have gone while the page was out of view.
        pingServer();
      } else {
        connectWebSocket();
        if (serverConnected) startPolling();
      }
      if (!serverConnected) {
        // The waits grew long while the page was out of view.
        clearTimeout(wsReconnectTimer);
        wsReconnectTimer = null;
        wsReconnectDelay = 1000;
        scheduleReconnect();
      }
      // A calendar left on screen overnight moves to the new day.
      if (viewMode === "calendar" && calDateIsStale()) renderCalendar();
    }
  }
  document.addEventListener("visibilitychange", pageViewChanged);

  // ====================================================================
  // Bottom navigation
  // ====================================================================

  if (bottomNav) {
    bottomNav.querySelectorAll(".nav-btn[data-view]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        navigateTo(btn.dataset.view);
      });
    });

    var navAddBtn = document.getElementById("nav-add");
    if (navAddBtn) {
      navAddBtn.addEventListener("click", function () {
        openAddSheet();
      });
    }
  }

  // ====================================================================
  // Install banner
  // ====================================================================

  var installBanner = document.getElementById("install-banner");
  var installDismiss = document.getElementById("install-dismiss");

  function showInstallBanner() {
    if (!installBanner) return;
    if (window.matchMedia("(display-mode: standalone)").matches) return;
    if (localStorage.getItem(INSTALL_DISMISSED_KEY)) return;
    // "Add to Home Screen" is what a phone or a tablet has: a screen
    // that is touched, with no pointer to hover with.
    if (!window.matchMedia("(hover: none) and (pointer: coarse)").matches)
      return;
    installBanner.classList.remove("hidden");
  }

  if (installDismiss) {
    installDismiss.addEventListener("click", function () {
      if (installBanner) installBanner.classList.add("hidden");
      localStorage.setItem(INSTALL_DISMISSED_KEY, "1");
    });
  }

  var installText = document.getElementById("install-text");
  if (installText) {
    var ua = navigator.userAgent || "";
    if (/iPhone|iPad|iPod/.test(ua)) {
      installText.innerHTML =
        "Tap <b>Share</b> \u2192 <b>Add to Home Screen</b> for quick access";
    } else {
      installText.innerHTML =
        "Tap <b>\u22ee</b> menu \u2192 <b>Add to Home Screen</b> for quick access";
    }
  }

  setTimeout(showInstallBanner, 500);

  // ====================================================================
  // Init
  // ====================================================================

  async function init() {
    showConnection();
    await openIDB();
    forgetSearchAnswers();
    updatePendingBadge();
    hideLoginScreen();
    await refreshLists();
    await refreshCurrentList();
    onRouteChange();
    // Setting the view draws the list a second time, in the same
    // moment as the first: its rows are still new to the person.
    drawnRows = { list: null, rows: {} };
    setViewMode(viewMode);
    // Keep "last synced" and due dates fresh. Once: the page starts again after
    // each sign-in.
    if (lastSyncedTimer === null) {
      lastSyncedTimer = setInterval(function () {
        updateLastSyncedText();
        refreshDueDates();
      }, 15000);
    }
    appReady = true;
    tellOfflineUseOnce();
    // The reads above have shown whether the server answers.
    if (serverConnected) {
      connectWebSocket();
      startPolling(); // Fallback until WS connects
      replayOfflineQueue();
      fetchUndoState();
    } else {
      waitForServer();
    }
    storeDataForOffline();
  }

  // Block insecure HTTP connections — require HTTPS
  if (
    location.protocol === "http:" &&
    location.hostname !== "localhost" &&
    location.hostname !== "127.0.0.1"
  ) {
    var upgradeUrl = "https://" + location.host + location.pathname;
    document.body.innerHTML =
      '<div style="display:flex;align-items:center;justify-content:center;' +
      'min-height:100vh;background:var(--bg,#fff);padding:24px;text-align:center;">' +
      '<div style="max-width:360px;">' +
      '<h2 style="color:var(--danger,#c0392b);">Insecure Connection</h2>' +
      "<p>This app requires an encrypted (HTTPS) connection.</p>" +
      "<p>Please reinstall from:</p>" +
      '<a href="' +
      upgradeUrl +
      '" style="color:var(--accent,#2196F3);word-break:break-all;">' +
      upgradeUrl +
      "</a>" +
      '<p style="margin-top:16px;font-size:12px;opacity:0.7;">' +
      "If you previously added this app to your home screen over HTTP, " +
      "remove it and add again from the HTTPS URL above.</p>" +
      "</div></div>";
    return;
  }

  // Listen for SW upgrade message (old HTTP SW unregistering)
  if (navigator.serviceWorker) {
    navigator.serviceWorker.addEventListener("message", function (e) {
      if (e.data && e.data.type === "http-upgrade-needed") {
        location.reload();
      }
    });
  }

  var appReady = false;
  var lastSyncedTimer = null;
  var loadedUnderWorker = false;

  // --- Offline use ---
  //
  // The page can be opened without the server only where a service
  // worker holds its files. A browser installs one only where it trusts
  // the server's certificate: Chrome refuses it on a device where the
  // certificate warning was dismissed instead of the application's
  // certificate being installed. The refusal was written to the console
  // and nowhere else, so that on a phone nothing showed it. What became
  // of the worker is kept here, shown in the page's Settings, and said
  // once per device where the browser refused.

  // What became of the worker; null until it is known. state is "on"
  // (installed), "refused" (the browser would not install it; words
  // are its own), "plain" (the page is not opened over HTTPS) or "none"
  // (the browser offers no service workers here).
  var workerFound = null;

  // What the page's Settings say of offline use: the value of the row,
  // why it is not available, and what makes it available.
  function offlineUseText(found) {
    if (found === null) return { value: "Checking\u2026", why: "", how: "" };
    if (found.state === "on") return { value: "Available", why: "", how: "" };
    var meaning =
      " This page can't be opened without the server on this device." +
      " Tasks on screen and changes you make while it is open are kept.";
    if (found.state === "plain") {
      return {
        value: "Not available",
        why: "This page is not opened over HTTPS." + meaning,
        how: "",
      };
    }
    if (found.state === "none") {
      return {
        value: "Not available",
        why:
          "This browser does not offer it here (in a private window, for one)." +
          meaning,
        how: "",
      };
    }
    // Refused. The browser's words name the certificate where that is
    // the ground; anything else is given as the browser said it.
    if (/certificate/i.test(found.words)) {
      return {
        value: "Not available",
        why: "This device does not trust the server's certificate." + meaning,
        how:
          "To make it available, install the app's certificate: on the" +
          " computer, in PyTodo-Qt choose Tools \u2192 Mobile Setup and" +
          " follow Trusted Connect.",
      };
    }
    return {
      value: "Not available",
      why: "The browser refused it: " + found.words + "." + meaning,
      how: "",
    };
  }

  // The browser's reason for a refusal, as one line: without the
  // addresses it repeats, and without a full stop.
  function refusalWords(err) {
    return String((err && err.message) || err || "no reason given")
      .replace(/\s*\(?'?https?:\/\/[^\s')]*'?\)?/g, "")
      .replace(/\s+/g, " ")
      .replace(/^ /, "")
      .replace(/[.\s]+$/, "");
  }

  // The row in the page's Settings.
  function showOfflineUse() {
    var said = offlineUseText(workerFound);
    var value = document.getElementById("settings-offline-use");
    var why = document.getElementById("settings-offline-why");
    var how = document.getElementById("settings-offline-how");
    if (value) value.textContent = said.value;
    if (why) {
      why.textContent = said.why;
      why.classList.toggle("hidden", said.why === "");
    }
    if (how) {
      how.textContent = said.how;
      how.classList.toggle("hidden", said.how === "");
    }
  }

  // The worker's fate is known. A refusal is said once per device, and
  // again after offline use had become available in between; not
  // before the page has started or behind the PIN screen, where it is
  // said when the page has started (init).
  function workerIs(found) {
    workerFound = found;
    showOfflineUse();
    tellOfflineUseOnce();
  }

  function tellOfflineUseOnce() {
    if (workerFound === null || pinScreenUp || !appReady) return;
    if (workerFound.state === "on") {
      localStorage.removeItem(OFFLINE_TOLD_KEY);
      return;
    }
    if (workerFound.state !== "refused") return;
    if (localStorage.getItem(OFFLINE_TOLD_KEY)) return;
    localStorage.setItem(OFFLINE_TOLD_KEY, "1");
    showToast("Offline use isn't available on this device. See More for why.");
  }

  // Register the service worker. The page's security policy allows
  // scripts from this origin only, so this cannot be an inline script.
  // A worker is for HTTPS: over plain HTTP sw.js removes itself.
  if (location.protocol !== "https:") {
    workerIs({ state: "plain", words: "" });
  } else if (!navigator.serviceWorker) {
    workerIs({ state: "none", words: "" });
  }
  if (navigator.serviceWorker && location.protocol === "https:") {
    // A worker that controlled the page as it loaded means a later
    // change of controller is a new version of the page. Otherwise it
    // is the first install.
    loadedUnderWorker = Boolean(navigator.serviceWorker.controller);
    navigator.serviceWorker.addEventListener("controllerchange", function () {
      if (loadedUnderWorker) reloadForUpdateWhenIdle();
      else storeDataForOffline();
    });
    navigator.serviceWorker
      .register("/sw.js")
      .then(function (registration) {
        workerIs({ state: "on", words: "" });
        // The browser looks for a new worker when the page is loaded. A
        // page that stays open, as an installed app does, is not loaded
        // again for days, so look whenever it comes back into view.
        // Not while the server is silent: the browser's request for the
        // worker's script is not the page's to give up, and one that
        // waits holds a connection for a minute and more. The server
        // names its version when the page connects to it again
        // (onServerPageVersion).
        document.addEventListener("visibilitychange", function () {
          if (document.visibilityState === "visible" && serverConnected) {
            registration.update().catch(function () {
              /* offline, or the server is unreachable */
            });
          }
        });
      })
      .catch(function (err) {
        console.warn("SW registration failed:", err);
        workerIs({ state: "refused", words: refusalWords(err) });
      });
  }

  // What the page read before its first worker was in place went
  // straight to the network, so the worker has stored none of it and a
  // start without the server would have nothing to show. Read it again
  // through the worker. Called when the worker takes control and when
  // the page has finished starting, whichever comes last.
  function storeDataForOffline() {
    if (!appReady || loadedUnderWorker) return;
    if (!navigator.serviceWorker || !navigator.serviceWorker.controller) {
      return;
    }
    serverFetch(API + "/status", { headers: authHeaders() }).catch(
      function () {},
    );
    refreshLists()
      .then(refreshCurrentList)
      .catch(function () {});
  }

  // The version of the page's files this page is, written into the
  // page by the server. Empty for a page that carries none.
  var PAGE_VERSION = (function () {
    var meta = document.querySelector('meta[name="page-version"]');
    var version = meta ? meta.getAttribute("content") || "" : "";
    return version.indexOf("__") === 0 ? "" : version;
  })();
  var PAGE_RELOAD_KEY = "pytodo_reloaded_for";

  // The server says, each time the page connects to it, which version
  // of the page it serves. A page looks for a new version of itself
  // when it is loaded and when it comes back into view; one that was
  // loaded from the service worker's store while the server was down,
  // and then stays in view, does neither, and went on running the old
  // page against the new server.
  //
  // Hearing of another version, the page takes it up: the service
  // worker fetches it, where there is one, and the page loads itself
  // again once nothing is open that a reload would discard. It does so
  // once for each version of the server, so that a version it cannot
  // take up, a worker that fails to install, does not make it reload
  // without end.
  function onServerPageVersion(version) {
    if (!version || !PAGE_VERSION || version === PAGE_VERSION) return;
    try {
      if (sessionStorage.getItem(PAGE_RELOAD_KEY) === version) return;
      sessionStorage.setItem(PAGE_RELOAD_KEY, version);
    } catch (e) {
      /* without the store, the reload below happens each time */
    }
    var registered =
      navigator.serviceWorker && location.protocol === "https:"
        ? navigator.serviceWorker.getRegistration()
        : Promise.resolve(null);
    registered
      .then(function (registration) {
        if (!registration) return null;
        return registration.update().then(function () {
          return workerSettled(registration);
        });
      })
      .catch(function () {
        /* the worker could not be fetched; the reload is still tried */
      })
      .then(reloadForUpdateWhenIdle);
  }

  // Resolves when a worker that is being installed has taken over, or
  // has failed to; at once when none is.
  function workerSettled(registration) {
    var worker = registration.installing || registration.waiting;
    if (!worker) return Promise.resolve();
    return new Promise(function (resolve) {
      worker.addEventListener("statechange", function () {
        if (worker.state === "activated" || worker.state === "redundant") {
          resolve();
        }
      });
    });
  }

  // A new version of the page is running in the service worker. Load it,
  // once nothing is open that a reload would discard.
  var updateReloadTimer = null;
  function reloadForUpdateWhenIdle() {
    if (updateReloadTimer !== null) return;
    updateReloadTimer = setInterval(function () {
      if (!pageIsIdle()) return;
      clearInterval(updateReloadTimer);
      location.reload();
    }, 1000);
  }

  function pageIsIdle() {
    if (document.querySelector(".sheet:not(.hidden), .context-menu")) {
      return false;
    }
    if (Object.keys(pendingItemFields).length > 0) return false;
    // Text being typed, in the search field for one.
    var focused = document.activeElement;
    return !(
      focused &&
      focused.matches(
        "textarea, input:not([type=checkbox]):not([type=radio]):not([type=button])",
      )
    );
  }

  // Starts the page. The PIN screen is for one case only: the server
  // itself answers that it wants a token, or refuses the one the device
  // holds. A server that cannot be reached says nothing of the token,
  // and a PIN typed then could not be checked: the page starts with
  // what the device has stored, says that it cannot reach the server,
  // and goes on trying it. Should the server then refuse the token, the
  // PIN screen comes up at that moment (apiAnswer).
  async function startPage() {
    await restoreQueue();
    // What an earlier page left in the queue could not be sent then.
    queueWaitsFromHere(true);
    var token = getAuthToken();
    var resp;
    try {
      resp = await serverFetch(
        API + "/status",
        token ? { headers: { Authorization: "Bearer " + token } } : undefined,
      );
    } catch (e) {
      // No answer, or none in time. The token, the service worker and
      // what it has stored are as good as they were.
      init();
      return;
    }
    if (resp.status === 401 && storedTimeOf(resp) === null) {
      // A token the server refuses is forgotten, with what the device
      // has stored; the device is paired again.
      tokenRefused(token ? "Bearer " + token : undefined);
      return;
    }
    // The server's answer, a stored one, or the answer the service
    // worker makes up when it has none: the page, in each case.
    init();
  }
  arrangePage();
  startPage();
})();
