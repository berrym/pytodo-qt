// The keys of Undo and Redo, and what a text field of the task sheet
// reports as a change (isTypedIn, undoKey and makeField in
// src/pytodo_qt/web/static/app.js, #138).
// Run by tests/test_web_pwa.py with `node --test`.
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
  return source.slice(start, end + 5);
}

const notTypedIn = /  var NOT_TYPED_IN =\s+[^;]+;/.exec(source);
assert.ok(notTypedIn, "NOT_TYPED_IN is in app.js");

const keys = new Function(
  [
    notTypedIn[0],
    functionText("isTypedIn"),
    functionText("undoKey"),
    "return { typedIn: isTypedIn, undoKey: undoKey };",
  ].join("\n"),
)();

const input = (type) => ({ tagName: "INPUT", type: type });
const BODY = { tagName: "BODY" };

const TYPED_IN = [
  { tagName: "TEXTAREA", type: "textarea" },
  { tagName: "DIV", isContentEditable: true },
  ...["text", "search", "number", "date", "time", "password"].map(input),
];
const NOT_TYPED_IN = [
  BODY,
  { tagName: "BUTTON", type: "button" },
  { tagName: "SELECT", type: "select-one" },
  ...["checkbox", "radio", "button", "submit", "range"].map(input),
  // A document or a window has no tag name.
  {},
  null,
];

const press = (key, how, target) =>
  keys.undoKey(Object.assign({ key: key, target: target || BODY }, how));

const CTRL = { ctrlKey: true };
const CMD = { metaKey: true };
const shift = (how) => Object.assign({ shiftKey: true }, how);

for (const [name, how] of [
  ["Ctrl", CTRL],
  ["Cmd", CMD],
]) {
  test(name + ": Z is Undo, with Shift and for Y it is Redo", () => {
    assert.equal(press("z", how), "undo");
    assert.equal(press("z", shift(how)), "redo");
    assert.equal(press("y", how), "redo");
  });

  test(name + ": a capital letter is the same key", () => {
    // With Shift, as browsers report it on Linux and Windows; without,
    // with Caps Lock on.
    assert.equal(press("Z", shift(how)), "redo");
    assert.equal(press("Z", how), "undo");
    assert.equal(press("Y", how), "redo");
  });

  test(
    name + ": in a field that is typed in the keys are the browser's",
    () => {
      for (const field of TYPED_IN) {
        for (const key of ["z", "Z", "y"]) {
          assert.equal(press(key, how, field), null, field.type);
          assert.equal(press(key, shift(how), field), null, field.type);
        }
      }
    },
  );

  test(name + ": on any other element they are the page's", () => {
    for (const el of NOT_TYPED_IN) {
      assert.equal(
        keys.undoKey(Object.assign({ key: "z", target: el }, how)),
        "undo",
      );
    }
  });
}

test("no other key asks for anything", () => {
  assert.equal(press("z", {}), null);
  assert.equal(press("y", {}), null);
  assert.equal(press("a", CTRL), null);
  // Sent by some browsers as they fill in a form.
  assert.equal(press(undefined, CTRL), null);
});

// --- A text field of the task sheet ---

function field(type, value) {
  const reports = [];
  const document = {
    createElement: (tag) => ({
      tagName: tag.toUpperCase(),
      listeners: {},
      appendChild() {},
      addEventListener(name, run) {
        this.listeners[name] = run;
      },
    }),
  };
  let made = null;
  const watching = {
    createElement(tag) {
      const el = document.createElement(tag);
      if (tag === "input" || tag === "textarea") made = el;
      return el;
    },
  };
  new Function("document", functionText("makeField") + "\nreturn makeField;")(
    watching,
  )("Task", type, value, (text) => reports.push(text));
  return {
    reports: reports,
    leaveUnannounced(text) {
      made.value = text;
      made.listeners.blur();
    },
    // As the browser does it: "change" where the text is another one.
    leave(text) {
      const other = text !== made.value;
      made.value = text;
      if (other && made.listeners.change) made.listeners.change();
      if (made.listeners.blur) made.listeners.blur();
    },
  };
}

for (const type of ["textarea", "text"]) {
  test(type + ": passing through it is no change", () => {
    const made = field(type, "Call the bank");
    made.leave("Call the bank");
    assert.deepEqual(made.reports, []);
  });

  test(type + ": a change is reported once", () => {
    const made = field(type, "Call the bank");
    made.leave("Call the bank now");
    made.leave("Call the bank now");
    assert.deepEqual(made.reports, ["Call the bank now"]);
  });

  test(type + ": a change back is a change", () => {
    const made = field(type, "Call the bank");
    made.leave("Call");
    made.leave("Call the bank");
    assert.deepEqual(made.reports, ["Call", "Call the bank"]);
  });
}

test("a text left without the browser's word of a change is reported", () => {
  const made = field("textarea", "Call the bank");
  made.leaveUnannounced("Call the bank now");
  assert.deepEqual(made.reports, ["Call the bank now"]);
});

test("a date is reported as it is chosen and cleared", () => {
  const made = field("date", "");
  made.leave("2026-12-24");
  made.leave("");
  assert.deepEqual(made.reports, ["2026-12-24", ""]);
});
