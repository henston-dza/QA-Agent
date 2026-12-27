"""In-page JavaScript used to observe a rendered page.

The scripts are strictly read-only: they never modify the DOM, never dispatch events and never
read field values (only whether a field is populated), so credentials and user data cannot leak
into reports through analysis.

``PROBE_LIB`` holds the shared semantics (roles, accessible names, visibility, selector paths).
Every script that needs to describe an element uses it, so an element is described identically
when it is discovered, when it is verified before an interaction, and when an equivalent is
searched for during recovery.
"""
from __future__ import annotations

PROBE_LIB = r"""
const clean = (s) => (s || '').replace(/[\u200b-\u200d\ufeff]/g, '').replace(/\s+/g, ' ').trim();
const cut = (s, n) => { s = clean(s); return s.length > n ? s.slice(0, n) : s; };
// A form field named "id", "name", "action", "children"… shadows the same property on its form
// (DOM clobbering), so structural properties are always read through attributes or prototypes.
const protoGet = (proto, key) => { const g = Object.getOwnPropertyDescriptor(proto, key).get; return (el) => g.call(el); };
// Methods are shadowed in the same way, for example by a filter field named "contains".
const unshadowed = (key) => { const own = Element.prototype[key]; return (el, ...args) => (el.localName === 'form' ? own : el[key]).apply(el, args); };
const getAttr = unshadowed('getAttribute'), hasAttr = unshadowed('hasAttribute'), queryIn = unshadowed('querySelector'), queryAllIn = unshadowed('querySelectorAll');
const closestTo = unshadowed('closest'), matchesSel = unshadowed('matches'), containsNode = unshadowed('contains'), rectOf = unshadowed('getBoundingClientRect');
const rootOf = unshadowed('getRootNode'), checkVisible = unshadowed('checkVisibility');
const parentElementOf = protoGet(Node.prototype, 'parentElement'), childrenOf = protoGet(Element.prototype, 'children'), innerTextOf = (el) => el.localName === 'form' ? protoGet(HTMLElement.prototype, 'innerText')(el) : el.innerText;
const idOf = (el) => (el.getAttribute && getAttr(el, 'id')) || '';
const parentOf = (el) => parentElementOf(el) || (el.getRootNode && rootOf(el).host) || null;
const closestDeep = (el, test) => { let n = el; while (n) { if (test(n)) return n; n = parentOf(n); } return null; };

const isRendered = (el) => {
  if (!el || !el.isConnected) return false;
  if (el.checkVisibility && !checkVisible(el, { checkOpacity: false, checkVisibilityCSS: true })) return false;
  const st = getComputedStyle(el);
  if (st.display === 'none' || st.visibility === 'hidden' || st.visibility === 'collapse') return false;
  const r = rectOf(el);
  return r.width > 0 && r.height > 0;
};
const isAriaHidden = (el) => !!closestDeep(el, (n) => n.getAttribute && getAttr(n, 'aria-hidden') === 'true');

const INPUT_ROLES = {
  text: 'textbox', email: 'textbox', tel: 'textbox', url: 'textbox', '': 'textbox', search: 'searchbox',
  number: 'spinbutton', range: 'slider', checkbox: 'checkbox', radio: 'radio',
  submit: 'button', button: 'button', reset: 'button', image: 'button',
};
const roleOf = (el) => {
  const explicit = clean(getAttr(el, 'role')).split(' ')[0];
  if (explicit && explicit !== 'presentation' && explicit !== 'none') return explicit;
  const tag = el.localName;
  if (tag === 'a' || tag === 'area') return hasAttr(el, 'href') ? 'link' : '';
  if (tag === 'button') return 'button';
  if (tag === 'summary') return 'summary';
  if (tag === 'select') return (el.multiple || el.size > 1) ? 'listbox' : 'combobox';
  if (tag === 'textarea') return 'textbox';
  if (tag === 'input') {
    const t = (getAttr(el, 'type') || '').toLowerCase();
    const role = INPUT_ROLES[t];
    if (role === undefined) return '';
    if (hasAttr(el, 'list') && (role === 'textbox' || role === 'searchbox')) return 'combobox';
    return role;
  }
  if (/^h[1-6]$/.test(tag)) return 'heading';
  if (el.isContentEditable && getAttr(el, 'contenteditable') !== null) return 'textbox';
  return '';
};

const contentText = (el, depth) => {
  if (depth > 12) return '';
  let out = '';
  const nodes = el.shadowRoot ? el.shadowRoot.childNodes : el.childNodes;
  for (const n of nodes) {
    if (n.nodeType === 3) { out += n.nodeValue; continue; }
    if (n.nodeType !== 1) continue;
    const t = n.localName;
    if (t === 'script' || t === 'style' || t === 'template' || t === 'noscript') continue;
    if (getAttr(n, 'aria-hidden') === 'true') continue;
    const st = getComputedStyle(n);
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    let piece = '';
    const al = clean(getAttr(n, 'aria-label'));
    if (al) piece = al;
    else if (t === 'img') piece = getAttr(n, 'alt') || '';
    else if (t === 'svg') { const ti = queryIn(n, 'title'); piece = ti ? ti.textContent : ''; }
    else if (t === 'slot' && n.assignedNodes) piece = n.assignedNodes().map((a) => a.nodeType === 3 ? a.nodeValue : (a.nodeType === 1 ? contentText(a, depth + 1) : '')).join(' ');
    else piece = contentText(n, depth + 1);
    out += st.display === 'inline' ? piece : ' ' + piece + ' ';
  }
  return out;
};
// ``innerText`` of a component host does not include what its shadow tree displays.
const textOf = (el) => clean(el.innerText) || (el.shadowRoot ? clean(contentText(el, 0)) : '');
const NAME_FROM_CONTENT = new Set(['button', 'link', 'tab', 'menuitem', 'menuitemcheckbox', 'menuitemradio', 'option',
  'checkbox', 'radio', 'switch', 'treeitem', 'summary', 'heading', 'cell', 'gridcell', 'columnheader', 'row', 'tooltip', '']);
const labelText = (el) => {
  try {
    if (el.labels && el.labels.length) {
      return clean([...el.labels].map((l) => {
        let t = '';
        for (const n of l.childNodes) {
          if (n === el || (n.nodeType === 1 && containsNode(n, el) && n !== el)) {
            if (n !== el) for (const m of n.childNodes) if (m !== el && m.nodeType === 3) t += ' ' + m.nodeValue;
            continue;
          }
          if (n.nodeType === 3) t += n.nodeValue;
          else if (n.nodeType === 1 && !/^(select|input|textarea|script|style)$/.test(n.localName) && getAttr(n, 'aria-hidden') !== 'true') t += ' ' + contentText(n, 0) + ' ';
        }
        return t;
      }).join(' '));
    }
  } catch (e) {}
  return '';
};
const nameOf = (el) => {
  const root = rootOf(el);
  const ref = clean(getAttr(el, 'aria-labelledby'));
  if (ref) {
    const t = clean(ref.split(' ').map((i) => { const n = root.getElementById ? root.getElementById(i) : null; return n ? (clean(getAttr(n, 'aria-label')) || contentText(n, 0)) : ''; }).join(' '));
    if (t) return [t, 'aria-labelledby'];
  }
  const al = clean(getAttr(el, 'aria-label'));
  if (al) return [al, 'aria-label'];
  const tag = el.localName;
  if (tag === 'input' || tag === 'select' || tag === 'textarea') {
    const type = (getAttr(el, 'type') || '').toLowerCase();
    if (tag === 'input' && (type === 'submit' || type === 'button' || type === 'reset')) {
      const v = clean(getAttr(el, 'value') || el.value);
      if (v) return [v, 'value'];
      if (type === 'submit') return ['Submit', 'default'];
      if (type === 'reset') return ['Reset', 'default'];
    }
    if (type === 'image') { const a = clean(getAttr(el, 'alt')); if (a) return [a, 'alt']; }
    const l = labelText(el);
    if (l) return [l, 'label'];
    const ti = clean(getAttr(el, 'title'));
    if (ti) return [ti, 'title'];
    const ph = clean(getAttr(el, 'placeholder'));
    if (ph) return [ph, 'placeholder'];
    return ['', ''];
  }
  if (tag === 'img') { const a = clean(getAttr(el, 'alt')); if (a) return [a, 'alt']; }
  if (NAME_FROM_CONTENT.has(roleOf(el))) {
    const t = clean(contentText(el, 0));
    if (t) return [t, 'content'];
  }
  const ti = clean(getAttr(el, 'title'));
  if (ti) return [ti, 'title'];
  return ['', ''];
};

const stableId = (id) => !!id && !/\s/.test(id) && !/^(:r|radix-|headlessui-|mui-|react-select-|ember|ng-|__next)/i.test(id) && !/\d{4,}/.test(id) && !/^[0-9a-f]{8,}$/i.test(id) && !/^\d/.test(id);
const q = (s) => CSS.escape(s);
const uniqueIn = (root, sel) => { try { return root.querySelectorAll(sel).length === 1; } catch (e) { return false; } };
const cssPath = (el, stop) => {
  const root = rootOf(el);
  const parts = [];
  let n = el;
  while (n && n.nodeType === 1 && n !== stop && parts.length < 14) {
    if (!stop && stableId(idOf(n)) && uniqueIn(root, '#' + q(idOf(n)))) { parts.unshift('#' + q(idOf(n))); break; }
    let part = n.localName;
    const p = parentElementOf(n);
    if (p) {
      const same = [...childrenOf(p)].filter((c) => c.localName === n.localName);
      if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(n) + 1) + ')';
    }
    parts.unshift(part);
    if (n.localName === 'body' || n.localName === 'html') break;
    n = p;
  }
  let path = parts.join(' > ');
  if (!stop && root.host) path = cssPath(root.host) + ' ' + path;
  return path;
};

const LANDMARK_TAGS = { nav: 'navigation', main: 'main', aside: 'complementary', footer: 'contentinfo', header: 'banner', search: 'search' };
const LANDMARK_ROLES = new Set(['navigation', 'main', 'complementary', 'contentinfo', 'banner', 'search', 'dialog', 'alertdialog', 'tablist', 'menu', 'menubar', 'toolbar']);
const landmarkOf = (el) => {
  const n = closestDeep(parentOf(el), (x) => {
    const r = x.getAttribute && clean(getAttr(x, 'role'));
    if (r && LANDMARK_ROLES.has(r)) return true;
    if (x.localName === 'dialog') return true;
    if (x.localName === 'header' || x.localName === 'footer') return !closestDeep(parentOf(x), (y) => /^(article|section|main)$/.test(y.localName));
    return !!LANDMARK_TAGS[x.localName];
  });
  if (!n) return '';
  const r = clean(getAttr(n, 'role'));
  return LANDMARK_ROLES.has(r) ? r : (n.localName === 'dialog' ? 'dialog' : LANDMARK_TAGS[n.localName]);
};
const boolAttr = (el, a) => { const v = getAttr(el, a); return v === 'true' ? true : (v === 'false' ? false : null); };
const isDisabled = (el) => {
  if (el.disabled === true || getAttr(el, 'aria-disabled') === 'true') return true;
  try { return matchesSel(el, ':disabled'); } catch (e) { return false; }
};
const hitInfo = (el) => {
  const r = rectOf(el);
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return { inViewport: false, occluded: false, by: null };
  const root = rootOf(el);
  let hit = (root.elementFromPoint ? root : document).elementFromPoint(x, y);
  if (!hit || hit === el || containsNode(el, hit) || (hit.contains && containsNode(hit, el) && !root.host)) return { inViewport: true, occluded: false, by: null };
  if (root.host && (hit === root.host || root.host.contains(hit))) return { inViewport: true, occluded: false, by: null };
  if (el.labels && [...el.labels].some((l) => l.contains(hit) || containsNode(hit, l))) return { inViewport: true, occluded: false, by: null };
  return { inViewport: true, occluded: true, by: hit };
};
const describe = (el) => {
  const [name, source] = nameOf(el);
  const r = rectOf(el);
  const st = getComputedStyle(el);
  const type = (getAttr(el, 'type') || '').toLowerCase();
  return {
    tag: el.localName, input_type: el.localName === 'input' ? (type || 'text') : (el.localName === 'button' ? (type || 'submit') : ''),
    role: roleOf(el), name: cut(name, 120), name_source: source, text: cut(el.localName === 'select' ? '' : (el.innerText || ''), 120),
    label: cut(labelText(el), 120), placeholder: cut(getAttr(el, 'placeholder'), 120), title: cut(getAttr(el, 'title'), 120),
    dom_id: idOf(el), name_attr: getAttr(el, 'name') || '',
    test_id: getAttr(el, 'data-testid') || getAttr(el, 'data-test-id') || getAttr(el, 'data-test') || getAttr(el, 'data-cy') || getAttr(el, 'data-qa') || '',
    href: (el.localName === 'a' || el.localName === 'area') && el.href ? String(el.href.baseVal || el.href) : '',
    opens_new_tab: clean(getAttr(el, 'target')) === '_blank', download: hasAttr(el, 'download'),
    required: el.required === true || getAttr(el, 'aria-required') === 'true',
    disabled: isDisabled(el), readonly: el.readOnly === true || getAttr(el, 'aria-readonly') === 'true',
    checked: (type === 'checkbox' || type === 'radio') && el.localName === 'input' ? el.checked : boolAttr(el, 'aria-checked'),
    expanded: el.localName === 'summary' && el.parentElement && el.parentElement.localName === 'details' ? el.parentElement.open : boolAttr(el, 'aria-expanded'),
    selected: boolAttr(el, 'aria-selected'), pressed: boolAttr(el, 'aria-pressed'),
    current: hasAttr(el, 'aria-current') && getAttr(el, 'aria-current') !== 'false',
    haspopup: getAttr(el, 'aria-haspopup') || '', controls: getAttr(el, 'aria-controls') || '',
    autocomplete: getAttr(el, 'autocomplete') || '', pattern: getAttr(el, 'pattern') || '',
    minimum: getAttr(el, 'min') || '', maximum: getAttr(el, 'max') || '',
    min_length: el.minLength > 0 ? el.minLength : -1, max_length: el.maxLength > 0 ? el.maxLength : -1,
    visible: isRendered(el), transparent: parseFloat(st.opacity) === 0,
    bbox: [Math.round(r.left + scrollX), Math.round(r.top + scrollY), Math.round(r.width), Math.round(r.height)],
    landmark: landmarkOf(el), in_shadow: !!rootOf(el).host,
  };
};
const LOADING_SELECTOR = '[aria-busy="true"], [role="progressbar"]:not([aria-valuenow="100"]), [class*="spinner" i], [class*="skeleton" i], [class*="loading" i], [class*="loader" i]';
const isLoading = () => {
  for (const el of document.querySelectorAll(LOADING_SELECTOR)) {
    if (el === document.body || el === document.documentElement) { if (getAttr(el, 'aria-busy') === 'true') return true; continue; }
    if (el.localName === 'button' || el.localName === 'a' || el.localName === 'script') continue;
    if (getAttr(el, 'role') === 'progressbar' && hasAttr(el, 'aria-valuenow')) continue;
    if (!isRendered(el)) continue;
    const cls = String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : el.className || '');
    if (/loaded|loading-(done|complete)|lazy/i.test(cls)) continue;
    return true;
  }
  return false;
};
"""

# Collect every rendered interactive element, form, dialog, collection and page-level signal.
ANALYZE_SCRIPT = (
    "(opts) => {\n" + PROBE_LIB + r"""
const MAX_NODES = opts.maxNodes || 9000, MAX_ELEMENTS = opts.maxElements || 260;
const INTERACTIVE_ROLES = new Set(['button','link','tab','menuitem','menuitemcheckbox','menuitemradio','checkbox','radio','switch','combobox','textbox','searchbox','slider','spinbutton','option','treeitem','listbox','summary']);
const all = [];
let truncated = false;
const walk = (root) => {
  const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
  let n = w.nextNode();
  while (n) {
    if (all.length >= MAX_NODES) { truncated = true; return; }
    all.push(n);
    if (n.shadowRoot) walk(n.shadowRoot);
    n = w.nextNode();
  }
};
walk(document);

// ---- dialogs and overlays -------------------------------------------------
const dialogEls = [];
for (const el of all) {
  const role = getAttr(el, 'role');
  if ((role === 'dialog' || role === 'alertdialog' || getAttr(el, 'aria-modal') === 'true' || (el.localName === 'dialog' && el.open)) && isRendered(el) && !dialogEls.some((d) => containsNode(d, el))) dialogEls.push(el);
}
const vw = innerWidth, vh = innerHeight;
for (const [fx, fy] of [[.5,.5],[.5,.08],[.5,.95],[.1,.95],[.9,.95],[.25,.5],[.75,.5]]) {
  let n = document.elementFromPoint(vw * fx, vh * fy), top = null;
  while (n && n !== document.body && n !== document.documentElement) {
    const st = getComputedStyle(n);
    const z = parseInt(st.zIndex, 10);
    if (st.position === 'fixed' || (st.position === 'absolute' && z >= 10)) top = n;
    n = parentElementOf(n);
  }
  if (!top || dialogEls.some((d) => d === top || containsNode(d, top) || containsNode(top, d))) continue;
  if (/^(nav|header)$/.test(top.localName) || /^(navigation|banner|toolbar|tooltip|status|alert|listbox|menu)$/.test(getAttr(top, 'role') || '')) continue;
  if (queryIn(top, 'nav, [role=navigation], main') || closestTo(top, 'header, nav')) continue;
  const r = rectOf(top);
  const ratio = (Math.min(r.right, vw) - Math.max(r.left, 0)) * (Math.min(r.bottom, vh) - Math.max(r.top, 0)) / (vw * vh);
  if (ratio < 0.04 || !clean(top.innerText)) continue;
  if (!queryIn(top, 'button, a[href], input, [role=button]')) continue;
  dialogEls.push(top);
}
const dialogs = dialogEls.slice(0, 5).map((el, i) => {
  const sel = cssPath(el);
  const r = rectOf(el);
  const ratio = Math.max(0, (Math.min(r.right, vw) - Math.max(r.left, 0)) * (Math.min(r.bottom, vh) - Math.max(r.top, 0)) / (vw * vh));
  const h = queryIn(el, 'h1,h2,h3,h4,[role=heading]');
  const controls = [...el.querySelectorAll('button, a[href], input[type=button], input[type=submit], [role=button]')].filter(isRendered).slice(0, 12).map((c) => {
    const [name] = nameOf(c);
    const glyph = /^[\u00d7\u2715\u2716\u2717\u2718xX]$/.test(name);
    return {
      text: glyph ? 'x' : cut(name, 60), aria_label: glyph ? 'close' : cut(getAttr(c, 'aria-label'), 60), role: (getAttr(c, 'type') || '') === 'submit' && c.form ? 'submit' : roleOf(c),
      selector: sel + ' ' + cssPath(c, el), dismiss_attr: hasAttr(c, 'data-dismiss') || hasAttr(c, 'data-bs-dismiss') || getAttr(c, 'formmethod') === 'dialog' || (c.form && (c.form.getAttribute('method') || '').toLowerCase() === 'dialog') || false,
      href: c.localName === 'a' ? (getAttr(c, 'href') || '') : '',
    };
  });
  let backdrop = getAttr(el, 'aria-modal') === 'true' || (el.localName === 'dialog' && (() => { try { return matchesSel(el, ':modal'); } catch (e) { return false; } })());
  if (!backdrop) {
    const corner = document.elementFromPoint(4, vh - 4);
    const c = corner && closestDeep(corner, (n) => getComputedStyle(n).position === 'fixed');
    if (c && c !== el && !containsNode(el, c)) { const cr = rectOf(c); backdrop = cr.width >= vw * .95 && cr.height >= vh * .95; }
  }
  return { selector: sel, title: cut(getAttr(el, 'aria-label') || (h && h.innerText) || el.innerText, 80), modal: !!backdrop || ratio > .6, ratio: Math.round(ratio * 1000) / 1000, controls };
});
const dialogIndex = (el) => dialogEls.findIndex((d) => containsNode(d, el));

// ---- interactive elements ------------------------------------------------
const picked = [], sections = [];
let lastHeading = '';
const headings = [];
const formEls = [];
for (const el of all) {
  const tag = el.localName;
  if (/^h[1-6]$/.test(tag) || getAttr(el, 'role') === 'heading') {
    if (isRendered(el)) {
      const t = cut(el.innerText, 120);
      if (t) { lastHeading = t; if (headings.length < 40) headings.push({ level: +(getAttr(el, 'aria-level') || (/^h[1-6]$/.test(tag) ? tag[1] : 2)), text: t }); }
    }
    continue;
  }
  if (tag === 'form') { formEls.push(el); continue; }
  if (tag === 'input' && (getAttr(el, 'type') || '').toLowerCase() === 'hidden') continue;
  const role = roleOf(el);
  const native = tag === 'button' || tag === 'input' || tag === 'select' || tag === 'textarea' || tag === 'summary' || (tag === 'a' && hasAttr(el, 'href'));
  let semantic = native || INTERACTIVE_ROLES.has(role);
  let candidate = semantic;
  if (!candidate && (typeof el.onclick === 'function' || hasAttr(el, 'onclick') || (hasAttr(el, 'tabindex') && el.tabIndex >= 0))) candidate = !queryIn(el, 'a[href],button,input,select,textarea');
  if (!candidate && tag !== 'label' && tag !== 'option' && getComputedStyle(el).cursor === 'pointer') {
    const p = parentOf(el);
    candidate = (!p || getComputedStyle(p).cursor !== 'pointer') && !queryIn(el, 'a[href],button,input,select,textarea') && !closestDeep(p, (n) => /^(a|button|label|summary)$/.test(n.localName)) && !!clean(el.innerText);
  }
  if (!candidate || role === 'option') continue;
  if (picked.length >= MAX_ELEMENTS) { truncated = true; break; }
  picked.push({ el, semantic, section: lastHeading });
}

// Clickable elements without a role: siblings with short captions form a menu.
const clickable = new Set(picked.filter((p) => !p.semantic).map((p) => p.el));
const isMenuItem = (el) => {
  const p = parentElementOf(el), group = p ? [...childrenOf(p)].filter((c) => clickable.has(c) && isRendered(c)) : [];
  return group.length >= 2 && group.every((c) => { const n = textOf(c).length; return n > 0 && n <= 30; });
};

// ---- collections -----------------------------------------------------------
const collections = [], collectionEls = [];
for (const t of all) {
  if (t.localName !== 'table' && !/^(grid|table|treegrid)$/.test(getAttr(t, 'role') || '')) continue;
  if (!isRendered(t) || collections.length >= 8) continue;
  const own = (n) => closestTo(n, 'table, [role=grid], [role=table], [role=treegrid]') === t;
  const head = [...t.querySelectorAll('th, [role=columnheader]')].filter(own);
  const body = [...t.querySelectorAll('tbody tr, [role=row]')].filter((r) => own(r) && isRendered(r) && !queryIn(r, 'th:only-child, [role=columnheader]'));
  const rows = (body.length ? body : [...t.querySelectorAll('tr')].filter((r) => own(r) && isRendered(r) && queryIn(r, 'td'))).filter((r) => queryIn(r, 'td, [role=cell], [role=gridcell]') || t.localName !== 'table');
  // Tables are also used to arrange a page; those hold other structures instead of values.
  if (/^(presentation|none)$/.test(getAttr(t, 'role') || '') || (!head.length && (rows.length < 2 || queryIn(t, 'table, form, input, select, textarea, h1, h2, h3')))) continue;
  const sel = cssPath(t);
  collections.push({ kind: 'table', top: Math.round(rectOf(t).top + scrollY), selector: sel, item_selector: queryIn(t, 'tbody') ? sel + ' tbody tr' : (queryIn(t, '[role=row]') ? sel + ' [role=row]' : sel + ' tr'), count: rows.length,
    headers: head.map((h) => cut(h.innerText, 40)).filter(Boolean).slice(0, 14), sample_texts: rows.slice(0, 4).map((r) => cut(r.innerText, 140)),
    sortable: head.filter((h) => hasAttr(h, 'aria-sort') || queryIn(h, 'button, a, [role=button]') || typeof h.onclick === 'function' || hasAttr(h, 'onclick') || getComputedStyle(h).cursor === 'pointer').map((h) => cssPath(queryIn(h, 'button, a, [role=button]') || h)).slice(0, 6) });
  collectionEls.push(t);
}
for (const p of all) {
  if (collections.length >= 14) break;
  if (childrenOf(p).length < 3 || /^(table|tbody|thead|tr|select|nav|head|html|svg|g|form|dl)$/.test(p.localName) || closestTo(p, 'nav, header, footer, svg, table, [role=navigation], [role=menu], [role=tablist]')) continue;
  if (collectionEls.some((c) => containsNode(c, p) && c !== p)) continue;
  const groups = {};
  for (const c of childrenOf(p)) { const k = c.localName + '|' + [...c.classList].slice(0, 2).join('.'); (groups[k] = groups[k] || []).push(c); }
  const best = Object.values(groups).sort((a, b) => b.length - a.length)[0];
  if (!best || best.length < 3 || /^(br|script|style|option|p|h[1-6]|input|label|button|a|span|source|link|meta)$/.test(best[0].localName)) continue;
  const vis = best.filter(isRendered);
  const rich = vis.filter((c) => textOf(c).length >= 3);
  if (vis.length < 3 || rich.length < 3) continue;
  if (rich.filter((c) => queryIn(c, 'input:not([type=hidden]), select, textarea') && !queryIn(c, 'img, a[href], h1, h2, h3, h4')).length > rich.length / 2) continue;
  if (best.every((c) => c.localName === 'section')) continue;
  if (rich.every((c) => clickable.has(c) && textOf(c).length <= 30)) continue;  // a menu, not content
  const sel = cssPath(p);
  const cls = best[0].classList[0];
  collections.push({ kind: p.localName === 'ul' || p.localName === 'ol' ? 'list' : 'grid', top: Math.round(rectOf(p).top + scrollY), selector: sel, item_selector: sel + ' > ' + best[0].localName + (cls && best.every((c) => c.classList.contains(cls)) ? '.' + q(cls) : ''), count: vis.length, headers: [], sortable: [], sample_texts: vis.slice(0, 4).map((c) => cut(textOf(c), 140)) });
  collectionEls.push(p);
}

const elements = picked.map(({ el, semantic, section }) => {
  const d = describe(el);
  const hit = d.visible ? hitInfo(el) : { occluded: false, inViewport: false, by: null };
  d.semantic = semantic; d.section = cut(section, 80); d.occluded = hit.occluded;
  d.occluded_by_dialog = !!(hit.by && dialogEls.some((x) => containsNode(x, hit.by)));
  d.occluded_by = hit.by ? cut(hit.by.localName + (idOf(hit.by) ? '#' + idOf(hit.by) : '') + (hit.by.classList && hit.by.classList[0] ? '.' + hit.by.classList[0] : ''), 60) : '';
  d.form_index = el.form ? formEls.indexOf(el.form) : formEls.findIndex((f) => containsNode(f, el));
  d.dialog_index = dialogIndex(el);
  d.table_index = collectionEls.findIndex((c, i) => collections[i].kind === 'table' && containsNode(c, el));
  d.list_index = collectionEls.findIndex((c, i) => collections[i].kind !== 'table' && containsNode(c, el));
  if (!semantic && !d.role) d.role = 'button';
  if (!semantic && !d.landmark && d.list_index < 0 && d.table_index < 0 && isMenuItem(el)) d.landmark = 'navigation';
  d.css = cssPath(el);
  d.id_unique = stableId(idOf(el)) && uniqueIn(rootOf(el), '#' + q(idOf(el)));
  d.name_unique = !!d.name_attr && uniqueIn(rootOf(el), el.localName + '[name="' + q(d.name_attr) + '"]');
  d.onclick = typeof el.onclick === 'function' || hasAttr(el, 'onclick');
  d.focusable = el.tabIndex >= 0;
  if (el.localName === 'select') d.options = [...el.options].slice(0, 15).map((o) => ({ value: o.value, label: cut(o.label || o.text, 60), selected: o.selected ? '1' : '', disabled: o.disabled ? '1' : '' }));
  else d.options = [];
  if (el.localName === 'a' && getAttr(el, 'href') && getAttr(el, 'href').startsWith('#') && getAttr(el, 'href').length > 1) {
    const frag = decodeURIComponent(getAttr(el, 'href').slice(1));
    d.fragment_exists = !!(document.getElementById(frag) || document.getElementsByName(frag).length);
    d.fragment = frag;
  }
  return d;
});
const count = (key) => { const m = {}; for (const e of elements) if (e.visible) { const k = key(e); if (k) m[k] = (m[k] || 0) + 1; } return m; };
const roleNames = count((e) => e.role && e.name ? e.role + '\u0001' + e.name : '');
const landRoleNames = count((e) => e.role && e.name ? e.landmark + '\u0001' + e.role + '\u0001' + e.name : '');
const labels = count((e) => e.label), phs = count((e) => e.placeholder), tids = count((e) => e.test_id);
for (const e of elements) {
  e.role_name_count = roleNames[e.role + '\u0001' + e.name] || 0;
  e.landmark_role_name_count = landRoleNames[e.landmark + '\u0001' + e.role + '\u0001' + e.name] || 0;
  e.label_count = labels[e.label] || 0; e.placeholder_count = phs[e.placeholder] || 0; e.test_id_count = tids[e.test_id] || 0;
}

const forms = formEls.slice(0, 12).map((f, i) => {
  const idx = elements.map((e, j) => (e.form_index === i ? j : -1)).filter((j) => j >= 0);
  const legend = queryIn(f, 'legend, h1, h2, h3, h4');
  return { index: i, selector: cssPath(f), name: cut(getAttr(f, 'aria-label') || getAttr(f, 'name') || (legend && legend.innerText) || idOf(f), 80), role: getAttr(f, 'role') || '',
    method: (getAttr(f, 'method') || '').toLowerCase(), method_declared: hasAttr(f, 'method'), action: getAttr(f, 'action') ? new URL(getAttr(f, 'action'), document.baseURI).href : '', novalidate: hasAttr(f, 'novalidate'), members: idx, valid_when_empty: (() => { try { return [...f.querySelectorAll('input,select,textarea')].every((c) => !c.willValidate || c.validity.valid); } catch (e) { return true; } })(), visible: isRendered(f) };
});

// ---- page level signals ---------------------------------------------------
const alerts = [];
for (const el of all) {
  if (alerts.length >= 10) break;
  const role = getAttr(el, 'role');
  const cls = String(el.className && el.className.baseVal === undefined ? el.className : '');
  if (role === 'alert' || role === 'status' || getAttr(el, 'aria-live') || /(^|[\s_-])(alert|error|invalid-feedback|toast|notification|flash)([\s_-]|$)/i.test(cls)) {
    if (!isRendered(el)) continue;
    const t = cut(el.innerText, 200);
    if (t && !alerts.some((a) => a.text === t)) alerts.push({ role: role || '', text: t, kind: /error|danger|invalid|fail/i.test(cls + ' ' + t) || role === 'alert' ? 'error' : 'info' });
  }
}
const images = [];
let imageCount = 0, missingAlt = [];
for (const im of all) {
  if (im.localName !== 'img') continue;
  imageCount++;
  const src = im.currentSrc || im.src || '';
  if (!hasAttr(im, 'alt') && isRendered(im) && getAttr(im, 'role') !== 'presentation' && !isAriaHidden(im) && missingAlt.length < 10) missingAlt.push(cssPath(im));
  if (src && im.complete && im.naturalWidth === 0 && !/\.svg(\?|$)/i.test(src) && images.length < 20) images.push({ src, alt: cut(im.alt, 60), selector: cssPath(im), broken: true });
}
const a11y = [];
const add = (rule, detail, selectors, severity) => a11y.push({ rule, detail, selectors: selectors.slice(0, 8), count: selectors.length, severity });
const unnamed = elements.filter((e) => e.visible && e.semantic && !e.name && /^(button|link|tab|menuitem|switch|checkbox|radio|summary)$/.test(e.role));
if (unnamed.length) add('control-name', 'Interactive controls have no accessible name', unnamed.map((e) => e.css), 'medium');
const fields = elements.filter((e) => e.visible && /^(input|select|textarea)$/.test(e.tag) && !/^(submit|button|reset|image|hidden)$/.test(e.input_type));
const noLabel = fields.filter((e) => !e.name), phOnly = fields.filter((e) => e.name_source === 'placeholder');
if (noLabel.length) add('field-label', 'Form fields have no programmatic label', noLabel.map((e) => e.css), 'medium');
if (phOnly.length) add('field-placeholder-label', 'Form fields rely on placeholder text as their only label', phOnly.map((e) => e.css), 'low');
if (missingAlt.length) add('image-alt', 'Images have no alt attribute', missingAlt, 'medium');
if (!clean(document.documentElement.getAttribute('lang'))) add('document-language', 'The document does not declare its language', ['html'], 'low');
if (!clean(document.title)) add('document-title', 'The document has no title', ['head > title'], 'low');
const mouseOnly = elements.filter((e) => e.visible && !e.semantic && e.onclick && !e.focusable && e.name);
if (mouseOnly.length) add('keyboard-access', 'Clickable elements cannot be reached with the keyboard', mouseOnly.map((e) => e.css), 'medium');

const rendering = images.map((i) => ({ rule: 'broken-image', detail: 'Image failed to render: ' + i.src, selector: i.selector, url: i.src }));
const overflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
if (overflow > 16 && getComputedStyle(document.documentElement).overflowX !== 'hidden' && getComputedStyle(document.body || document.documentElement).overflowX !== 'hidden') rendering.push({ rule: 'horizontal-overflow', detail: 'Content is ' + overflow + 'px wider than the viewport', selector: 'html', url: '' });
const leaks = [];
const tw = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
let tn = tw.nextNode(), scanned = 0;
while (tn && scanned++ < 6000 && leaks.length < 6) {
  const v = clean(tn.nodeValue);
  if (v && v.length <= 160 && tn.parentElement && !tn.parentElement.closest('code, pre, script, style, textarea, kbd, samp, noscript, template')) {
    const strong = /\[object Object\]/.test(v) || /\{\{\s*[\w.$|'" ()]{1,60}\s*\}\}/.test(v);
    const weak = v.length <= 30 && /(^|[\s:$\u20ac\u00a3#(])(undefined|NaN)([\s.,%)]|$)/.test(v);
    if ((strong || weak) && isRendered(tn.parentElement)) leaks.push({ rule: 'unrendered-data', detail: 'Visible text shows unrendered data: "' + cut(v, 80) + '"', selector: cssPath(tn.parentElement), url: '', weak: strong ? '' : '1' });
  }
  tn = tw.nextNode();
}
rendering.push(...leaks);
const covered = elements.filter((e) => e.visible && e.occluded && !e.occluded_by_dialog && e.dialog_index < 0 && !dialogs.length && /^(button|link)$/.test(e.role) && !e.transparent && e.bbox[2] > 8 && e.bbox[3] > 8);
for (const e of covered.slice(0, 5)) rendering.push({ rule: 'covered-control', detail: 'Control "' + (e.name || e.css) + '" is covered by <' + e.occluded_by + '>', selector: e.css, url: '', weak: '1' });

const frameworks = [];
if (window.__NEXT_DATA__ || document.getElementById('__next') || document.querySelector('script[src*="/_next/"]')) frameworks.push('next');
if (window.__NUXT__ || document.getElementById('__nuxt')) frameworks.push('nuxt');
if (document.querySelector('[data-reactroot]') || [document.body, ...document.querySelectorAll('body > div')].some((e) => e && Object.keys(e).some((k) => k.startsWith('__react')))) frameworks.push('react');
if ([...document.querySelectorAll('body, body > *')].some((e) => e.__vue_app__ || e.__vue__)) frameworks.push('vue');
if (document.querySelector('[ng-version]')) frameworks.push('angular');
if (document.querySelector('[ng-app], [data-ng-app], .ng-scope')) frameworks.push('angularjs');
if (document.querySelector('[class*="svelte-"]')) frameworks.push('svelte');
if (all.some((e) => e.shadowRoot)) frameworks.push('web-components');

const bodyText = clean((document.querySelector('main, [role=main]') || document.body || document.documentElement).innerText || '');
const hash = (s) => { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0; return (h >>> 0).toString(16); };
const counts = { password: 0, search: 0 };
for (const e of fields) { if (e.input_type === 'password') counts.password++; if (e.role === 'searchbox') counts.search++; }
return {
  url: location.href, is_html: /html/.test(document.contentType), title: cut(document.title, 160), language: document.documentElement.getAttribute('lang') || '', headings, dialogs, collections, forms, elements,
  landmarks: [...new Set(all.map((e) => { const r = getAttr(e, 'role'); return LANDMARK_ROLES.has(r) ? r : (LANDMARK_TAGS[e.localName] || ''); }).filter(Boolean))],
  alerts, images, image_count: imageCount, accessibility: a11y, rendering, frameworks, truncated,
  loading: isLoading(), ready_state: document.readyState,
  frames: [...document.querySelectorAll('iframe, frame')].slice(0, 10).map((f) => { const r = rectOf(f); return { selector: cssPath(f), src: f.src || '', title: f.title || '', visible: isRendered(f), width: Math.round(r.width), height: Math.round(r.height) }; }),
  text_length: bodyText.length, text_sample: bodyText.slice(0, 2500), paragraph_count: document.querySelectorAll('p').length, article: !!document.querySelector('article'),
  code_blocks: document.querySelectorAll('pre').length, file_inputs: document.querySelectorAll('input[type=file]').length, canvas: document.querySelectorAll('canvas').length,
  scroll_height: document.documentElement.scrollHeight, viewport: [vw, vh],
  content_signature: hash(elements.map((e) => e.role + e.name + e.visible + e.expanded + e.checked + e.selected).join('|') + headings.map((h) => h.text).join('|') + bodyText.slice(0, 6000)),
  structure_signature: hash(elements.filter((e) => e.list_index < 0 && e.table_index < 0).map((e) => e.role + e.input_type + e.landmark).join('|') + headings.length + forms.length),
};
}"""
)

# Describe a single element (used to verify the intended target immediately before acting).
DESCRIBE_SCRIPT = "(el) => {\n" + PROBE_LIB + r"""
const d = describe(el);
const h = d.visible ? hitInfo(el) : { occluded: false, inViewport: false, by: null };
d.occluded = h.occluded; d.in_viewport = h.inViewport;
d.occluded_by = h.by ? cut(h.by.localName + (idOf(h.by) ? '#' + idOf(h.by) : '') + (h.by.classList && h.by.classList[0] ? '.' + h.by.classList[0] : ''), 60) : '';
d.css = cssPath(el);
return d;
}"""

# Where a frame sits on the page, and whether visitors can see it.
FRAME_SCRIPT = "(el) => {\n" + PROBE_LIB + r"""
const r = rectOf(el);
return { selector: cssPath(el), visible: isRendered(el) && r.width >= 120 && r.height >= 40 };
}"""

# Resolve when the page stops changing. Event driven (MutationObserver), bounded, and tolerant of
# perpetual style animation because only structural and semantic mutations are observed.
SETTLE_SCRIPT = "(opts) => new Promise((resolve) => {\n" + PROBE_LIB + r"""
const quiet = opts.quietMs, max = opts.maxMs, start = performance.now();
let last = start, mutations = 0;
const obs = new MutationObserver((m) => { last = performance.now(); mutations += m.length; });
obs.observe(document, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['disabled', 'hidden', 'aria-busy', 'aria-hidden', 'aria-expanded', 'aria-selected', 'aria-invalid', 'open', 'src', 'href'] });
const finish = (settled) => { obs.disconnect(); resolve({ settled, mutations, loading: isLoading(), ready: document.readyState, elapsed: Math.round(performance.now() - start) }); };
const tick = () => {
  const now = performance.now();
  if (now - last >= quiet && document.readyState !== 'loading' && !isLoading()) return finish(true);
  if (now - start >= max) return finish(false);
  setTimeout(tick, 40);
};
tick();
})"""

# Cheap fingerprint of everything a user could perceive as "something happened".
FINGERPRINT_SCRIPT = "(sel) => {\n" + PROBE_LIB + r"""
const root = sel ? document.querySelector(sel) : document.body;
if (!root) return { url: location.href, text: '', state: '', count: 0, value_state: '' };
const hash = (s) => { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0; return (h >>> 0).toString(16); };
const nodes = root.querySelectorAll('a[href],button,input,select,textarea,summary,[role],[aria-expanded],img,video');
let st = '', vals = '';
let vis = 0;
for (const n of [...nodes].slice(0, 1500)) {
  const r = isRendered(n);
  if (r) vis++;
  st += (r ? 1 : 0) + (getAttr(n, 'aria-expanded') || '') + (getAttr(n, 'aria-selected') || '') + (getAttr(n, 'aria-pressed') || '') + (getAttr(n, 'aria-sort') || '') + (getAttr(n, 'aria-invalid') || '') + (n.localName === 'img' ? n.currentSrc : '');
  if (n.localName === 'input' || n.localName === 'select' || n.localName === 'textarea') vals += (n.checked ? 1 : 0) + ':' + (n.value ? n.value.length : 0) + ';';
}
return { url: location.href, text: hash(clean(root.innerText)), state: hash(st), count: vis, value_state: hash(vals), scroll: Math.round(scrollY), dialogs: document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]').length };
}"""
