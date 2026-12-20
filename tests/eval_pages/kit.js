// Eval kit: makes a page look like a macOS desktop to the agent (spacedive/evals/webdesk.py).
// 1) __axdump(): the page as an AX tree (roles, titles, values, frames) the way macOS would expose a native app.
// 2) Kit: app chrome every fixture shares: menu bar with key equivalents, context menus, popup buttons, sheets,
//    several apps in one page (open_app), a clipboard, undo. Page state lives in window.S; checks read it.
(function () {
  "use strict";
  const S = (window.S = window.S || {});
  S.log = S.log || [];
  let nextId = 1;
  const idOf = (el) => el.dataset.axid || (el.dataset.axid = "n" + nextId++);

  // ------------------------------------------------------------------ AX dump
  const ROLE = {
    button: "AXButton", link: "AXLink", checkbox: "AXCheckBox", radio: "AXRadioButton", switch: "AXCheckBox",
    tab: "AXRadioButton", tablist: "AXTabGroup", menu: "AXMenu", menuitem: "AXMenuItem", menuitemcheckbox: "AXMenuItem",
    menubar: "AXMenuBar", row: "AXRow", option: "AXRow", treeitem: "AXRow", gridcell: "AXCell", cell: "AXCell",
    grid: "AXTable", table: "AXTable", treegrid: "AXOutline", tree: "AXOutline", listbox: "AXList", list: "AXList",
    listitem: "AXGroup", dialog: "AXSheet", alertdialog: "AXSheet", slider: "AXSlider", spinbutton: "AXIncrementor",
    textbox: "AXTextField", searchbox: "AXTextField", combobox: "AXComboBox", heading: "AXHeading", img: "AXImage",
    toolbar: "AXToolbar", group: "AXGroup", columnheader: "AXButton", progressbar: "AXProgressIndicator",
    presentation: "AXGroup", none: "AXGroup", region: "AXGroup", navigation: "AXGroup", main: "AXGroup",
  };
  const LEAF = new Set(["AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXMenuBarItem", "AXTextField",
    "AXTextArea", "AXSlider", "AXIncrementor", "AXPopUpButton", "AXImage", "AXHeading", "AXComboBox", "AXMenuButton",
    "AXDisclosureTriangle"]);

  function visible(el) {
    if (el.hidden || el.getAttribute("aria-hidden") === "true") return false;
    const cs = getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
  }
  function frame(el) {
    const r = el.getBoundingClientRect();
    return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];
  }
  function labelText(el) {
    if (el.getAttribute("aria-label")) return el.getAttribute("aria-label");
    if (el.getAttribute("aria-labelledby")) {
      const l = document.getElementById(el.getAttribute("aria-labelledby"));
      if (l) return l.innerText.trim();
    }
    if (el.id) {
      const l = document.querySelector(`label[for="${el.id}"]`);
      if (l) return l.innerText.trim();
    }
    const wrap = el.closest("label");
    return wrap ? wrap.innerText.trim() : "";
  }
  function roleOf(el) {
    if (el.dataset.ax) return el.dataset.ax;
    const r = el.getAttribute("role");
    if (r && el.closest('[role="menubar"]') && r === "menuitem" && el.parentElement.closest('[role="menubar"]') === el.parentElement)
      return "AXMenuBarItem";
    if (r && ROLE[r]) return ROLE[r];
    const t = el.tagName.toLowerCase();
    if (t === "button") return el.getAttribute("aria-haspopup") ? "AXPopUpButton" : "AXButton";
    if (t === "a" && el.hasAttribute("href")) return "AXLink";
    if (t === "input") {
      const ty = (el.type || "text").toLowerCase();
      if (ty === "checkbox") return "AXCheckBox";
      if (ty === "radio") return "AXRadioButton";
      if (ty === "range") return "AXSlider";
      if (ty === "button" || ty === "submit") return "AXButton";
      if (ty === "hidden") return null;
      return "AXTextField";
    }
    if (t === "textarea" || el.isContentEditable && !el.parentElement.isContentEditable) return "AXTextArea";
    if (/^h[1-6]$/.test(t)) return "AXHeading";
    if (t === "img" || t === "svg") return "AXImage";
    if (t === "summary") return "AXDisclosureTriangle";
    if (t === "canvas") return "AXGroup";
    return "AXGroup";
  }
  function node(el) {
    const role = roleOf(el);
    if (!role) return null;
    const n = { id: idOf(el), role, frame: frame(el) };
    const aria = (k) => el.getAttribute(k);
    const lab = labelText(el);
    const own = (el.innerText || "").trim().replace(/\s+/g, " ").slice(0, 200);
    if (el.title) n.help = el.title;
    if (aria("aria-roledescription")) n.role_desc = aria("aria-roledescription");
    if (el.disabled || aria("aria-disabled") === "true") n.enabled = false;
    if (document.activeElement === el) n.focused = true;
    const r = aria("role");
    if (r === "switch") n.subrole = "AXSwitch";
    if (r === "tab") { n.subrole = "AXTabButton"; n.role_desc = "tab"; }
    if (el.dataset.subrole) n.subrole = el.dataset.subrole;
    switch (role) {
      case "AXTextField": case "AXComboBox":
        n.desc = lab; n.placeholder = el.placeholder || aria("aria-placeholder") || "";
        n.value = el.value !== undefined ? el.value : own;
        if (el.type === "password") { n.subrole = "AXSecureTextField"; n.value = "•".repeat(el.value.length); }
        if (el.type === "search" || r === "searchbox") n.subrole = "AXSearchField";
        if (role === "AXComboBox") n.editable = el.tagName === "INPUT";
        break;
      case "AXTextArea":
        n.desc = lab; n.placeholder = el.placeholder || el.dataset.placeholder || "";
        n.value = el.tagName === "TEXTAREA" ? el.value : el.innerText.replace(/\n$/, "");
        break;
      case "AXCheckBox": case "AXRadioButton": {
        n.title = lab || (el.tagName === "INPUT" ? "" : own);
        const on = el.tagName === "INPUT" ? el.checked : (aria("aria-checked") === "true" || aria("aria-selected") === "true");
        n.value = on ? "1" : "0";
        if (r === "tab") n.selected = aria("aria-selected") === "true";
        break;
      }
      case "AXSlider": case "AXIncrementor":
        n.desc = lab; n.value = String(el.value !== undefined && el.value !== "" ? el.value : aria("aria-valuenow") || "");
        break;
      case "AXPopUpButton":
        n.desc = lab; n.value = el.dataset.value || own; n.title = aria("aria-label") ? "" : "";
        break;
      case "AXRow": case "AXCell": case "AXMenuItem": case "AXMenuBarItem":
        n.selected = aria("aria-selected") === "true" || aria("aria-expanded") === "true";
        if (role === "AXMenuItem" || role === "AXMenuBarItem") n.title = aria("aria-label") || (el.dataset.title || own);
        if (el.dataset.shortcut) n.shortcut = el.dataset.shortcut;
        if (aria("aria-label")) n.desc = aria("aria-label");
        break;
      case "AXHeading":
        n.title = own;
        break;
      case "AXImage":
        n.desc = aria("aria-label") || el.alt || "";
        break;
      case "AXDisclosureTriangle":
        n.title = own; n.value = el.parentElement.open ? "1" : "0";
        break;
      default:
        if (LEAF.has(role) || role === "AXButton" || role === "AXLink") n.title = aria("aria-label") || own;
        else if (aria("aria-label")) n.desc = aria("aria-label");
    }
    if (role === "AXButton" && !aria("aria-label") && el.dataset.icon !== undefined) n.title = ""; // icon-only button
    const descend = !LEAF.has(role) || role === "AXMenuBarItem";
    if (descend) n.children = kids(el);
    return n;
  }
  function textNode(t, parent, i) {
    const s = t.textContent.replace(/\s+/g, " ").trim();
    if (!s) return null;
    const range = document.createRange();
    range.selectNodeContents(t);
    const r = range.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    return { id: idOf(parent) + ":t" + i, role: "AXStaticText", value: s.slice(0, 400),
             frame: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] };
  }
  function scrollWrap(el, n) {
    const cs = getComputedStyle(el);
    if (!/(auto|scroll)/.test(cs.overflowY) || el.scrollHeight <= el.clientHeight + 2) return n;
    const max = el.scrollHeight - el.clientHeight;
    return { id: idOf(el) + ":scroll", role: "AXScrollArea", frame: frame(el), scroll: max > 0 ? el.scrollTop / max : 0, children: [n] };
  }
  function kids(el) {
    const out = [];
    let i = 0;
    for (const c of el.childNodes) {
      if (c.nodeType === 3) {
        const t = textNode(c, el, i++);
        if (t) out.push(t);
      } else if (c.nodeType === 1) {
        if (c.tagName === "SCRIPT" || c.tagName === "STYLE" || c.tagName === "LABEL" && c.querySelector("input")) {
          if (c.tagName === "LABEL") for (const k of kids(c)) out.push(k);
          continue;
        }
        if (c.tagName === "LABEL" && c.htmlFor) continue; // the field carries its label
        if (!visible(c) || c.classList.contains("kit-overlay")) continue;
        if (c.matches('[role="menubar"]')) continue;
        if (c.matches('[role="menu"].kit-floating')) continue;
        const n = node(c);
        if (n) out.push(scrollWrap(c, n));
      }
    }
    return out;
  }
  window.__axdump = function () {
    const app = Kit.front();
    const win = app.el;
    const tree = { id: "win:" + app.name, role: "AXWindow", title: app.title(), frame: frame(win), children: kids(win) };
    const extra = [...document.querySelectorAll('[role="menu"].kit-floating')].filter(visible).map((m) => node(m));
    const bar = document.querySelector(`[role="menubar"][data-app="${app.name}"]`);
    const menubar = bar && visible(bar) ? { id: "bar:" + app.name, role: "AXMenuBar", frame: frame(bar),
      children: [...bar.children].filter(visible).map(node) } : null;
    const menus = menuItems.filter((m) => m.app === app.name).map((m) => ({ id: m.id, path: m.path, title: m.it.t, shortcut: m.it.k || "", enabled: !m.it.disabled }));
    return { app: app.name, pid: app.pid, title: app.title(), window: tree, extra, menubar, menus,
             view: { x: 0, y: 0, w: innerWidth, h: innerHeight } };
  };

  // ------------------------------------------------------------------ AX-like actions (used by webdesk.py)
  const byId = (id) => document.querySelector(`[data-axid="${id}"]`);
  window.__setValue = function (id, text) {
    const el = byId(id);
    if (!el) return false;
    el.focus();
    if (el.isContentEditable) {
      el.innerText = text;
    } else if (el.type === "range") {
      el.value = text;
    } else {
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, text);
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  };
  window.__fieldInfo = function (id) {
    const el = byId(id);
    if (!el) return null;
    if (el.isContentEditable) {
      const s = getSelection();
      const sel = s.rangeCount && el.contains(s.anchorNode) ? String(s).length : 0;
      return { role: "AXTextArea", value: el.innerText.replace(/\n$/, ""), sel };
    }
    const sel = typeof el.selectionEnd === "number" && document.activeElement === el ? el.selectionEnd - el.selectionStart : 0;
    return { role: el.tagName === "TEXTAREA" ? "AXTextArea" : "AXTextField", value: el.value, sel };
  };
  // kAXSelectedText: replaces the selection / inserts at the caret (at the end when asked), like typing.
  window.__insert = function (id, text, atEnd, start, len) {
    const el = byId(id);
    if (!el) return false;
    el.focus();
    if (typeof start === "number") {
      // A span: written over in place, like selecting that one line and typing over it.
      if (!el.isContentEditable) {
        el.setRangeText(text, start, start + len, "end");
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        return true;
      }
      const old = el.innerText.slice(start, start + len).trim();
      const hits = [...el.querySelectorAll("*")].filter((n) => n.innerText.trim() === old);
      const at = hits[hits.length - 1];
      if (!old || !at) return false;
      const r = document.createRange(); r.selectNodeContents(at);
      const s = getSelection(); s.removeAllRanges(); s.addRange(r);
      document.execCommand("insertText", false, text);
      return true;
    }
    if (el.isContentEditable) {
      const s = getSelection();
      if (atEnd || !s.rangeCount || !el.contains(s.anchorNode)) { const r = document.createRange(); r.selectNodeContents(el); r.collapse(false); s.removeAllRanges(); s.addRange(r); }
      document.execCommand("insertText", false, text);
    } else {
      if (atEnd) el.setSelectionRange(el.value.length, el.value.length);
      el.setRangeText(text, el.selectionStart, el.selectionEnd, "end");
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }
    return true;
  };
  window.__showMenu = function (id) {
    const el = byId(id);
    if (!el) return false;
    const r = el.getBoundingClientRect();
    el.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, button: 2 }));
    return true;
  };
  window.__focus = function (id) { const el = byId(id); if (el) el.focus(); return !!el; };
  window.__rect = function (id) { const el = byId(id); return el ? frame(el) : null; };

  // ------------------------------------------------------------------ Kit: shared app chrome
  const Kit = (window.Kit = {});
  const apps = [];
  let front = null;
  Kit.app = function (name, el, opts = {}) {
    const a = { name, el, pid: 5000 + apps.length, title: opts.title || (() => name) };
    apps.push(a);
    if (!front || opts.front) front = a;
    return a;
  };
  Kit.front = () => front;
  Kit.show = function () {
    for (const a of apps) {
      a.el.style.display = a === front ? "" : "none";
      const bar = document.querySelector(`[role="menubar"][data-app="${a.name}"]`);
      if (bar) bar.style.display = a === front ? "" : "none";
    }
    closeMenus();
  };
  window.__openApp = function (name) {
    const a = apps.find((x) => x.name.toLowerCase() === String(name).toLowerCase());
    S.opened = (S.opened || []).concat([name]);
    if (!a) { S.wrongApp = name; return false; }
    front = a;
    Kit.show();
    if (a.onFront) a.onFront();
    return true;
  };
  Kit.el = function (html) {
    const t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  };
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  Kit.esc = esc;

  // Menus: one floating menu at a time (context menu, popup button menu, menu bar menu).
  function closeMenus() {
    document.querySelectorAll('[role="menu"].kit-floating').forEach((m) => m.remove());
    document.querySelectorAll('[role="menubar"] > [aria-expanded="true"]').forEach((m) => m.setAttribute("aria-expanded", "false"));
  }
  Kit.closeMenus = closeMenus;
  Kit.menu = function (items, x, y) {
    closeMenus();
    const m = Kit.el('<div role="menu" class="kit-floating kit-menu"></div>');
    for (const it of items) {
      if (it === "-") { m.appendChild(Kit.el('<div class="kit-sep"></div>')); continue; }
      const b = Kit.el(`<div role="menuitem" tabindex="-1" class="kit-mi${it.disabled ? " off" : ""}"${it.disabled ? ' aria-disabled="true"' : ""}${it.k ? ` data-shortcut="${esc(it.k)}"` : ""}><span>${esc(it.t)}</span>${it.k ? `<kbd>${esc(it.k)}</kbd>` : ""}</div>`);
      b.dataset.title = it.t;
      if (it.submenu) {
        b.addEventListener("click", (e) => { e.stopPropagation(); const r = b.getBoundingClientRect(); Kit.menu(it.submenu, r.right, r.top); });
      } else {
        b.addEventListener("click", (e) => { e.stopPropagation(); if (it.disabled) return; closeMenus(); S.log.push("menu:" + it.t); it.run && it.run(); });
      }
      m.appendChild(b);
    }
    m.style.left = Math.min(x, innerWidth - 230) + "px";
    m.style.top = Math.min(y, innerHeight - 30 * items.length - 10) + "px";
    document.body.appendChild(m);
    return m;
  };
  Kit.contextMenu = function (el, items) {
    el.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const list = typeof items === "function" ? items(e) : items;
      if (list && list.length) Kit.menu(list, e.clientX, e.clientY);
    });
  };
  Kit.popup = function (button, options, onPick) {
    button.setAttribute("aria-haspopup", "menu");
    button.dataset.value = button.dataset.value || options[0];
    button.addEventListener("click", (e) => {
      e.stopPropagation();
      const r = button.getBoundingClientRect();
      Kit.menu(options.map((o) => ({ t: o, run: () => { button.dataset.value = o; button.querySelector("span").textContent = o; onPick && onPick(o); } })), r.left, r.bottom);
    });
  };
  document.addEventListener("click", (e) => { if (!e.target.closest(".kit-floating")) closeMenus(); });

  // Menu bar with key equivalents (⌘ ⇧ ⌥ ⌃ + key), like a native app's.
  const shortcuts = [];
  const menuItems = []; // every command, readable and pressable while the menu is closed (like AX on a native menu)
  function register(appName, path, items) {
    for (const it of items) {
      if (it === "-") continue;
      if (it.submenu) { register(appName, path + " › " + it.t, it.submenu); continue; }
      menuItems.push({ id: "menu:" + (menuItems.length + 1), app: appName, path: path + " › " + it.t, it });
    }
  }
  window.__menuPress = function (id) {
    const m = menuItems.find((x) => x.id === id && x.app === front.name);
    if (!m || m.it.disabled) return false;
    closeMenus();
    S.log.push("menu:" + m.it.t);
    if (m.it.run) m.it.run();
    return true;
  };
  Kit.menubar = function (appName, menus) {
    const bar = Kit.el(`<div role="menubar" class="kit-menubar" data-app="${esc(appName)}"><span class="kit-apple"></span></div>`);
    bar.querySelector(".kit-apple").textContent = "";
    for (const [title, items] of Object.entries(menus)) {
      const b = Kit.el(`<div role="menuitem" aria-expanded="false" class="kit-mb">${esc(title)}</div>`);
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        const open = b.getAttribute("aria-expanded") === "true";
        closeMenus();
        if (open) return;
        b.setAttribute("aria-expanded", "true");
        const r = b.getBoundingClientRect();
        const m = Kit.menu(items, r.left, r.bottom);
        m.dataset.from = title;
      });
      bar.appendChild(b);
      for (const it of items) if (it !== "-" && it.k) shortcuts.push({ app: appName, k: it.k, it });
      register(appName, title, items);
    }
    document.body.prepend(bar);
    return bar;
  };
  function combo(e) {
    let s = "";
    if (e.ctrlKey) s += "⌃";
    if (e.altKey) s += "⌥";
    if (e.shiftKey) s += "⇧";
    if (e.metaKey) s += "⌘";
    const k = e.key.length === 1 ? e.key.toUpperCase() : ({ Backspace: "⌫", Enter: "↩", ArrowUp: "↑", ArrowDown: "↓", ArrowLeft: "←", ArrowRight: "→", Delete: "⌦", Escape: "⎋" }[e.key] || e.key);
    return s + k;
  }
  Kit.keys = {}; // extra per-page key handlers: Kit.keys["⌘F"] = fn
  document.addEventListener("keydown", (e) => {
    const c = combo(e);
    S.keys = (S.keys || []).concat([c]);
    if (e.key === "Escape") {
      if (document.querySelector(".kit-floating")) { closeMenus(); e.preventDefault(); return; }
      const sheet = front && front.el.querySelector('[role="dialog"]:not([hidden]), [role="alertdialog"]:not([hidden])');
      if (sheet && sheet.dataset.cancel) { e.preventDefault(); window[sheet.dataset.cancel] && window[sheet.dataset.cancel](); return; }
    }
    const sc = shortcuts.find((s) => s.app === front.name && s.k === c && !s.it.disabled);
    if (sc && (e.metaKey || e.ctrlKey || e.altKey || !/^[A-Z]$/.test(c))) {
      e.preventDefault();
      S.log.push("key:" + sc.it.t);
      sc.it.run && sc.it.run();
      return;
    }
    if (Kit.keys[c]) { e.preventDefault(); Kit.keys[c](e); return; }
    // Clipboard, select all, undo: what every native text view does.
    const a = document.activeElement;
    const field = a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA");
    if (c === "⌘A" && field) { e.preventDefault(); a.select(); return; }
    if (c === "⌘A" && a && a.isContentEditable) { e.preventDefault(); const r = document.createRange(); r.selectNodeContents(a); getSelection().removeAllRanges(); getSelection().addRange(r); return; }
    if (c === "⌘C" || c === "⌘X") {
      let t = "";
      if (field) t = a.value.slice(a.selectionStart, a.selectionEnd);
      if (!t) t = String(getSelection());
      if (!t && Kit.copySource) t = Kit.copySource() || "";
      if (t) { S.clipboard = t; S.log.push("copy"); }
      if (c === "⌘X" && field && a.selectionEnd > a.selectionStart) { a.setRangeText(""); a.dispatchEvent(new Event("input", { bubbles: true })); }
      if (!t && Kit.cut && c === "⌘X") Kit.cut();
      e.preventDefault();
      return;
    }
    if (c === "⌘V") {
      e.preventDefault();
      if (S.clipboard == null) return;
      if (field) { a.setRangeText(S.clipboard, a.selectionStart, a.selectionEnd, "end"); a.dispatchEvent(new Event("input", { bubbles: true })); }
      else if (a && a.isContentEditable) { document.execCommand("insertText", false, S.clipboard); }
      else if (Kit.paste) Kit.paste(S.clipboard);
      S.log.push("paste");
      return;
    }
    if (c === "⌘Z" && Kit.undo) { e.preventDefault(); Kit.undo(); }
  }, true);

  // Sheets: a modal dialog over the front window; everything behind it is covered.
  Kit.sheet = function (html, buttons, opts = {}) {
    const ov = Kit.el('<div class="kit-overlay"></div>');
    const d = Kit.el(`<div role="${opts.alert ? "alertdialog" : "dialog"}" class="kit-sheet" aria-label="${esc(opts.label || "")}">${html}<div class="kit-btns"></div></div>`);
    const box = d.querySelector(".kit-btns");
    const close = () => { ov.remove(); d.remove(); };
    for (const b of buttons) {
      const el = Kit.el(`<button class="${b.primary ? "primary" : ""}">${esc(b.t)}</button>`);
      el.addEventListener("click", () => { if (b.run && b.run(d) === false) return; close(); });
      box.appendChild(el);
    }
    const host = front.el;
    host.appendChild(ov);
    host.appendChild(d);
    const cancel = buttons.find((b) => b.cancel);
    if (cancel) { const fn = "__sheetCancel" + Math.random().toString(36).slice(2, 7); window[fn] = () => { cancel.run && cancel.run(d); close(); }; d.dataset.cancel = fn; }
    const def = buttons.find((b) => b.primary);
    d.addEventListener("keydown", (e) => { if (e.key === "Enter" && def && e.target.tagName !== "TEXTAREA") { e.preventDefault(); if (def.run && def.run(d) === false) return; close(); } });
    const first = d.querySelector("input, textarea");
    if (first) setTimeout(() => first.focus(), 0);
    return d;
  };

  // Styles shared by all fixtures (macOS-ish, so screenshots for the vision fallback look like apps).
  const css = document.createElement("style");
  css.textContent = `
  * { box-sizing: border-box; }
  body { margin: 0; font: 13px -apple-system, "Helvetica Neue", Arial, sans-serif; background: #d8d8dc; color: #1d1d1f; overflow: hidden; }
  .kit-menubar { position: fixed; top: 0; left: 0; right: 0; height: 24px; background: #ececec; display: flex; gap: 2px; align-items: center; padding: 0 10px; z-index: 50; border-bottom: 1px solid #c8c8c8; }
  .kit-mb { padding: 2px 8px; border-radius: 4px; cursor: default; }
  .kit-mb:first-of-type { font-weight: 700; }
  .kit-mb[aria-expanded="true"] { background: #2f6fd6; color: #fff; }
  .win { position: absolute; top: 34px; left: 20px; right: 20px; bottom: 16px; background: #fff; border-radius: 10px; box-shadow: 0 8px 30px rgba(0,0,0,.25); overflow: hidden; display: flex; flex-direction: column; }
  .titlebar { height: 38px; flex: none; display: flex; align-items: center; gap: 8px; padding: 0 12px; background: #f3f3f5; border-bottom: 1px solid #ddd; }
  .kit-menu { position: fixed; z-index: 100; min-width: 220px; background: #f7f7f7; border: 1px solid #bbb; border-radius: 7px; padding: 4px; box-shadow: 0 6px 20px rgba(0,0,0,.25); }
  .kit-mi { display: flex; justify-content: space-between; padding: 3px 10px; border-radius: 4px; cursor: default; }
  .kit-mi:hover { background: #2f6fd6; color: #fff; }
  .kit-mi.off { color: #aaa; }
  .kit-mi kbd { font: inherit; color: #777; margin-left: 20px; }
  .kit-sep { height: 1px; background: #ddd; margin: 4px 0; }
  .kit-overlay { position: absolute; inset: 0; background: rgba(0,0,0,.15); z-index: 40; }
  .kit-sheet { position: absolute; z-index: 41; top: 40px; left: 50%; transform: translateX(-50%); width: 420px; background: #f5f5f7; border-radius: 10px; padding: 18px; box-shadow: 0 10px 40px rgba(0,0,0,.35); display: flex; flex-direction: column; gap: 10px; }
  .kit-btns { display: flex; justify-content: flex-end; gap: 8px; }
  button { font: inherit; padding: 3px 12px; border: 1px solid #bbb; border-radius: 6px; background: #fff; cursor: default; }
  button.primary { background: #2f6fd6; color: #fff; border-color: #2f6fd6; }
  input, textarea, [contenteditable] { font: inherit; border: 1px solid #c8c8c8; border-radius: 5px; padding: 4px 6px; outline: none; }
  [role="row"], [role="option"], [role="treeitem"] { padding: 4px 10px; cursor: default; }
  [role="row"][aria-selected="true"], [role="option"][aria-selected="true"], [role="treeitem"][aria-selected="true"] { background: #2f6fd6; color: #fff; }
  [role="switch"] { width: 34px; height: 20px; border-radius: 10px; background: #ccc; position: relative; display: inline-block; vertical-align: middle; }
  [role="switch"][aria-checked="true"] { background: #34c759; }
  [role="switch"]::after { content: ""; position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 8px; background: #fff; transition: left .1s; }
  [role="switch"][aria-checked="true"]::after { left: 16px; }
  .muted { color: #888; }
  .row { display: flex; gap: 8px; align-items: center; }
  `;
  document.head.appendChild(css);
})();
