// A small stand-in for the browser's DOM, enough for the page's scripts. Setting innerHTML
// throws: everything that comes from data must reach the page as text, never as markup.
"use strict";

class FakeElement {
  constructor(document, tag) {
    this.ownerDocument = document;
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.attributes = {};
    this.listeners = {};
    this.ownText = "";
    this.className = "";
    this.value = "";
    document.all.push(this);
  }

  appendChild(child) {
    if (child.parentNode) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  removeChild(child) {
    this.children = this.children.filter((item) => item !== child);
    child.parentNode = null;
    return child;
  }

  get firstChild() {
    return this.children[0] || null;
  }

  set textContent(value) {
    this.children.forEach((child) => {
      child.parentNode = null;
    });
    this.children = [];
    this.ownText = value === null || value === undefined ? "" : String(value);
  }

  get textContent() {
    return this.ownText + this.children.map((child) => child.textContent).join("");
  }

  set innerHTML(value) {
    throw new Error("innerHTML is not allowed: data must be set as text");
  }

  get innerHTML() {
    throw new Error("innerHTML is not allowed");
  }

  insertAdjacentHTML() {
    throw new Error("insertAdjacentHTML is not allowed: data must be set as text");
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "id") {
      this.id = String(value);
    }
  }

  getAttribute(name) {
    return name in this.attributes ? this.attributes[name] : null;
  }

  hasAttribute(name) {
    return name in this.attributes;
  }

  removeAttribute(name) {
    delete this.attributes[name];
  }

  addEventListener(type, handler) {
    (this.listeners[type] = this.listeners[type] || []).push(handler);
  }

  // What a script calls to open a file input's dialog; counted, so a test can see it.
  click() {
    this.clicked = (this.clicked || 0) + 1;
    this.dispatch("click");
  }

  dispatch(type, extra) {
    const event = Object.assign({ target: this, preventDefault() {} }, extra || {});
    (this.listeners[type] || []).forEach((handler) => handler(event));
  }

  descendants() {
    const found = [];
    const walk = (node) => {
      node.children.forEach((child) => {
        found.push(child);
        walk(child);
      });
    };
    walk(this);
    return found;
  }

  querySelectorAll(selector) {
    return this.descendants().filter((node) => matches(node, selector));
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  get classList() {
    const node = this;
    const names = () => node.className.split(/\s+/).filter(Boolean);
    return {
      contains: (name) => names().includes(name),
      add: (name) => {
        if (!names().includes(name)) node.className = names().concat(name).join(" ");
      },
      remove: (name) => {
        node.className = names().filter((item) => item !== name).join(" ");
      },
    };
  }
}

// "#id", ".class", "[attr]", '[attr="value"]' and a tag name: all a test needs to find what it
// clicks and what it reads.
function matches(node, selector) {
  if (/^[a-z]+$/.test(selector)) return node.tagName === selector.toUpperCase();
  if (selector.startsWith("#")) return node.id === selector.slice(1);
  if (selector.startsWith(".")) return node.classList.contains(selector.slice(1));
  const attribute = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(selector);
  if (attribute) {
    const [, name, value] = attribute;
    return value === undefined ? node.hasAttribute(name) : node.getAttribute(name) === value;
  }
  throw new Error("selector not supported: " + selector);
}

class FakeDocument {
  constructor(lang) {
    this.all = [];
    this.cookie = "";
    this.documentElement = new FakeElement(this, "html");
    this.documentElement.setAttribute("lang", lang);
    this.body = new FakeElement(this, "body");
    this.documentElement.appendChild(this.body);
  }

  createElement(tag) {
    return new FakeElement(this, tag);
  }

  getElementById(id) {
    return this.all.find((node) => node.id === id && isAttached(node, this.documentElement)) || null;
  }

  // Adds an element the page's template provides.
  provide(tag, id, parent) {
    const node = this.createElement(tag);
    node.setAttribute("id", id);
    (parent || this.body).appendChild(node);
    return node;
  }
}

function isAttached(node, root) {
  let current = node;
  while (current) {
    if (current === root) return true;
    current = current.parentNode;
  }
  return false;
}

// The visible text of a node, word boundaries kept.
function textOf(node) {
  return [node.ownText, ...node.children.map(textOf)].filter(Boolean).join(" ");
}

module.exports = { FakeDocument, textOf };
