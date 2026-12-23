// A page of elements, as far as the functions of app.js that the tests
// take out of it use one: a tree, selectors, the focus, events that rise.

const assert = require("node:assert");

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
    let stopped = false;
    const event = Object.assign(
      {
        type: type,
        target: el,
        prevented: false,
        get defaultPrevented() {
          return event.prevented;
        },
        preventDefault() {
          event.prevented = true;
        },
        stopPropagation() {
          stopped = true;
        },
      },
      fields,
    );
    for (let at = el; at && !stopped; at = at.parentElement) {
      event.currentTarget = at;
      (at.listeners[type] || []).slice().forEach((run) => run(event));
    }
    if (stopped) return event;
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
      get nextSibling() {
        return beside(1);
      },
      get nextElementSibling() {
        return beside(1);
      },
      get previousElementSibling() {
        return beside(-1);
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
        toggle: (name, on) => {
          const add = on === undefined ? !classes.includes(name) : on;
          if (add) el.classList.add(name);
          else el.classList.remove(name);
          return add;
        },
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
        if (name.startsWith("data-")) return el.dataset[name.slice(5)] ?? null;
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
        rise(el, "focusin");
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
    function beside(step) {
      const all = el.parentElement ? el.parentElement.children : [];
      return all[all.indexOf(el) + step] || null;
    }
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

// The same element. Named in a few words where it is not: an element leads
// to the whole page, and assert.equal would write all of it out.
const named = (el) =>
  el &&
  [el.tagName, el.id, el.className, el.dataset.id].filter(Boolean).join(" ");
const same = (el, expected) =>
  assert.ok(el === expected, named(el) + " is not " + named(expected));

module.exports = { makePage, named, same };
